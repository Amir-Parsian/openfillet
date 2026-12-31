/* OpenFillet hands-on mode: pick the parts up in the 3D view and feel what the product is like.
 *
 * While the mode is on, the parts have their weight and lie on a floor. Drag one to lift it, push it or
 * put it somewhere else; let go and it falls. A part on a joint moves the way the joint lets it (a handle
 * turns on its hinge as far as its stops), and a joint can be free, spring back, or stay where it is put.
 * A panel says what is in the hand, what it weighs and how hard the hand pulls.
 *
 * Nothing of this reaches the document: the page asks GET /api/projects/<id>/physics for the parts'
 * masses, outlines and joints (openfillet/dynamics/handson.py), runs physics.js on them in the browser, and
 * tells the viewer where to draw each part (viewer.setPoses). Leaving the mode puts everything back.
 *
 * It is for feeling, not for numbers: outlines are convex, a hand is a spring, and the steps are sized
 * for a smooth picture. The copilot's simulate_dynamics tool is the one that measures.
 */
"use strict";

(() => {
  const P = window.CopilotPhysics;
  const MM = 1e-3;
  const G = 9.80665;
  const FRAME_BUDGET = 10; // ms of physics per frame; more to do than that: slow motion
  const READOUT_MS = 120; // how often the numbers in the panel change
  // What a hand can pull with before a part is too heavy for it (N), and how far such a load stretches it.
  const HANDS = [
    ["gentle", "Two fingers (up to 2 kg)", 2 * G],
    ["one", "One hand (up to 15 kg)", 15 * G],
    ["two", "Both hands (up to 40 kg)", 40 * G],
    ["any", "A crane (any weight)", Infinity],
  ];
  const HAND_REACH = 0.06; // m: how far a hand gives under all it can pull
  const ROOM = 1.5; // how far the view steps back when the mode starts: room to lift things
  const MODES = [["free", "Moves freely"], ["spring", "Springs back"], ["hold", "Stays where it is put"]];
  const SVG_NS = "http://www.w3.org/2000/svg";

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "text") node.textContent = v;
      else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v === true ? "" : String(v));
    }
    node.append(...children);
    return node;
  }

  function svg(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    return node;
  }

  const digits = (x, n = 3) => String(Number(x.toPrecision(n)));

  /** The height (m) of a body's lowest point, as it lies now. */
  function lowest(body) {
    let z = Infinity;
    for (const s of body.shapes) {
      if (s.kind === "rim") continue;
      if (s.points) for (const p of s.points) z = Math.min(z, body.world(p)[2]);
      else z = Math.min(z, body.world(s.center)[2] - s.radius);
    }
    return z;
  }

  /** A mass for reading: "850 g", "2.4 kg", "1.2 t". */
  function massText(kg) {
    if (!(kg > 0)) return "0 g";
    if (kg >= 1000) return `${digits(kg / 1000)} t`;
    if (kg >= 1) return `${digits(kg)} kg`;
    if (kg >= 1e-3) return `${digits(kg * 1000)} g`;
    return `${digits(kg * 1e6, 2)} mg`;
  }

  /** A force for reading, with the weight that pulls as hard: "19.6 N (like 2 kg)". */
  function forceText(n) {
    if (!(n > 5e-4)) return "0 N";
    const text = n >= 1000 ? `${digits(n / 1000)} kN` : n >= 1 ? `${digits(n)} N` : `${digits(n * 1000)} mN`;
    return `${text} (like ${massText(n / G)})`;
  }

  class HandsOn {
    /** ``options``: {load() -> Promise of what GET .../physics answers, onChange(on), notify(text, kind)}. */
    constructor(viewer, options = {}) {
      this.viewer = viewer;
      this.options = options;
      this.on = false;
      this.world = null;
      this.seq = 0; // a newer start() or stop() overtakes an answer that is still on its way
      this.raf = 0;
      this.byObject = new Map(); // object name -> body
      this.poses = new Map();
      this.hold = null; // the drag that has a part: {depth, cursor}
      this.over = null; // the body under the pointer
      this.strength = "one";
      this.speed = 1; // of the picture against real time (below 1: slow motion)
      this.readAt = 0;
      this.buildPanel();
    }

    // -------------------------------------------------------------- on and off
    toggle() { if (this.on) this.stop(); else this.start(); }

    /** Turn the mode on: read the model's physics from the server and let go of everything. */
    async start() {
      const v = this.viewer;
      if (this.on) return;
      if (!v.gl || !v.objects.length) {
        this.notify("There is nothing to pick up yet: the 3D view shows no model.");
        return;
      }
      this.on = true;
      this.projection = v.projection;
      this.viewBefore = v.cameraState();
      v.setInteraction(this); // turns measuring and the section off
      this.ui.panel.hidden = false;
      // as the eye sees things that are handled; and from a view of the whole model, a step back
      if (this.project("perspective")) this.stepBack();
      this.viewSet = v.cameraState();
      if (this.options.onChange) this.options.onChange(true);
      await this.reload();
    }

    /** Read the model again (it changed) and start over. */
    async reload() {
      const seq = ++this.seq;
      this.clearWorld();
      this.renderPanel("Weighing the parts…");
      let data = null;
      try {
        data = await this.options.load();
      } catch (err) {
        if (seq !== this.seq) return;
        this.notify(`Hands-on mode could not start: ${err.message}`, "error");
        this.stop();
        return;
      }
      if (seq !== this.seq || !this.on) return;
      const world = new P.World(data, { holdBase: true });
      this.byObject = new Map();
      const shown = new Set(this.viewer.objects.map((o) => o.name));
      for (const b of world.bodies) {
        b.objects = (b.objects || []).filter((name) => shown.has(name));
        for (const name of b.objects) this.byObject.set(name, b);
      }
      if (!world.bodies.some((b) => !b.fixed && b.objects.length)) {
        const why = (data.notes || []).join(" ");
        this.notify(`There is nothing to pick up here: no solid part with a weight is shown. ${why}`.trim());
        this.stop();
        return;
      }
      // a model that is all one held piece: let go of it, or nothing could be moved
      if (!world.moving().length) world.setHoldBase(false);
      this.world = world;
      this.data = data;
      this.applyStrength();
      this.viewer.setFloor(data.floor || 0);
      this.renderPanel();
      this.wake();
    }

    /** Turn the mode off: every part is drawn where the document has it again. */
    stop() {
      if (!this.on) return;
      this.on = false;
      this.seq += 1;
      this.clearWorld();
      const v = this.viewer;
      v.setFloor(null);
      v.label.hidden = true;
      const cam = v.cameraState();
      const untouched = !!cam && !!this.viewSet && ["direction", "up", "center"].every((k) => P.len(P.sub(cam[k], this.viewSet[k]))
        < 1e-6 * (k === "center" ? cam.height : 1)) && Math.abs(cam.height / this.viewSet.height - 1) < 1e-6;
      if (this.projection) this.project(this.projection); // before the mode ends: the page does not keep this change
      if (untouched && this.viewBefore) { // the view was left alone: it is the one from before again
        v.camera = { ...v.camera, ...this.viewBefore };
        v.pickDirty = true;
        v.render();
      }
      v.setInteraction(null);
      this.ui.panel.hidden = true;
      this.ui.pull.hidden = true;
      if (this.options.onChange) this.options.onChange(false);
    }

    /** Change the projection. A view that had the model fitted has it fitted afterwards too (the same
     *  camera shows nearer things larger in perspective); returns whether it had. */
    project(mode) {
      const v = this.viewer;
      const cam = v.cameraState();
      if (!cam) return false;
      const fit = v.fitted(cam.direction, cam.up);
      const fitted = Math.abs(fit.height / cam.height - 1) < 0.03 && P.len(P.sub(fit.center, cam.center)) < 0.03 * cam.height;
      if (mode === v.projection) return fitted;
      v.setProjection(mode);
      if (fitted) {
        v.camera = v.fitted(cam.direction, cam.up);
        v.pickDirty = true;
        v.render();
      }
      return fitted;
    }

    /** Step back from the model, and look a little to the side of it: room to lift things, beside the panel. */
    stepBack() {
      const v = this.viewer;
      const cam = v.cameraState();
      const height = cam.height * ROOM;
      const wide = v.canvas.clientWidth;
      const panel = this.ui.panel.offsetWidth + 16;
      const aside = wide > 3 * panel ? (panel / 2) * (height / Math.max(1, v.canvas.clientHeight)) : 0; // mm in the view
      const right = P.cross(P.scale(cam.direction, -1), cam.up); // towards the right of the picture
      v.camera = { ...v.camera, height, center: P.sub(cam.center, P.scale(P.unit(right), aside)) };
      v.pickDirty = true;
      v.render();
    }

    clearWorld() {
      if (this.raf) { cancelAnimationFrame(this.raf); this.raf = 0; }
      this.world = null;
      this.hold = null;
      this.over = null;
      this.byObject = new Map();
      this.poses = new Map();
      this.viewer.setHoverObjects(null);
      this.viewer.setPoses(null);
      this.viewer.render();
    }

    notify(text, kind = "info") {
      if (this.options.notify) this.options.notify(text, kind);
    }

    // -------------------------------------------------------------- what the viewer asks (setInteraction)
    modelChanged() { if (this.on) this.reload(); }

    modelGone() { this.stop(); }

    escape() { this.stop(); }

    /** The body under a canvas point that a hand could move, or null. */
    bodyAt(x, y) {
      const hit = this.viewer.pickTable[this.viewer.pickAt(x, y)];
      return (hit && this.byObject.get(hit.obj.name)) || null;
    }

    hover(x, y) {
      const v = this.viewer;
      const body = x === undefined || !this.world || this.hold ? null : this.bodyAt(x, y);
      if (body === this.over) return;
      this.over = body;
      const movable = !!body && body.im > 0;
      v.setHoverObjects(movable ? body.objects : null);
      v.canvas.style.cursor = movable ? "grab" : "";
      v.label.hidden = !body;
      if (body) {
        v.label.textContent = movable ? `${body.label} · ${massText(body.mass)} · drag to move it`
          : `${body.label} · ${body.mass ? `${massText(body.mass)} · held in place` : "no weight"}`;
      }
      this.renderStatus();
    }

    /** A press on a part that can move takes hold of it, where it was pressed. */
    pointerDown(x, y) {
      const w = this.world;
      if (!w) return false;
      const v = this.viewer;
      const hit = v.pointAt(x, y);
      const body = hit && this.byObject.get(hit.object);
      if (!body || body.im === 0) return false;
      const m = v.matrices();
      // The hand moves in the plane through that point that faces the eye, and no lower than that point
      // is while the part lies on the floor: dragging a part down slides it over the floor, towards the eye.
      const low = lowest(body);
      const rise = Number.isFinite(low) ? Math.max(0, hit.point[2] * MM - low) : 0;
      this.hold = { depth: P.dot(P.sub(hit.point, m.eye), m.f), cursor: [x, y], least: (w.floor + rise) / MM, strained: 0 };
      w.handStiffness = this.handStiffness();
      w.grab(body, P.scale(hit.point, MM));
      this.over = null;
      v.setHoverObjects(body.objects);
      v.label.hidden = true;
      v.canvas.style.cursor = "grabbing";
      this.renderStatus();
      this.wake();
      return true;
    }

    pointerMove(x, y) {
      if (!this.hold || !this.world) return;
      this.hold.cursor = [x, y];
      this.aim();
    }

    /** Scrolling with a part in the hand brings it nearer (towards the eye) or pushes it away. */
    wheel(delta) {
      if (!this.hold || !this.world) return;
      this.hold.depth -= Math.max(-300, Math.min(300, delta)) * this.viewer.camera.height * 0.0012;
      this.aim();
    }

    pointerUp() {
      if (!this.hold) return;
      this.hold = null;
      if (this.world) this.world.release();
      this.viewer.setHoverObjects(null);
      this.viewer.canvas.style.cursor = "";
      this.ui.pull.hidden = true;
      this.renderStatus();
      this.wake();
    }

    /** Where the hand is: on the line of sight through the pointer, as deep as the part was taken (or as
     *  it was scrolled to), and not lower than the floor lets the part go: there it goes along the floor. */
    aim() {
      const v = this.viewer;
      const m = v.matrices();
      const ray = v.ray(this.hold.cursor[0], this.hold.cursor[1], m);
      const along = P.dot(ray.dir, m.f);
      const near = m.persp ? v.camera.height * 0.02 : -Infinity;
      const depth = Math.max(this.hold.depth, near);
      let t = (depth - P.dot(P.sub(ray.origin, m.eye), m.f)) / (along || 1);
      const least = this.hold.least;
      if (ray.dir[2] < -1e-6 && ray.origin[2] > least) t = Math.min(t, (least - ray.origin[2]) / ray.dir[2]);
      const target = P.add(ray.origin, P.scale(ray.dir, t));
      if (target[2] < least) target[2] = least;
      this.world.moveHand(P.scale(target, MM), ray.dir);
      this.wake();
    }

    /** Over the view: the hand's pull as a line from where the part is held to where the hand is. */
    overlay(m, root) {
      const w = this.world;
      const hand = w && w.hand;
      this.ui.pull.hidden = !hand;
      if (!hand) return;
      const v = this.viewer;
      const grip = v.project(P.scale(hand.body.world(hand.local), 1 / MM), m);
      const at = v.project(P.scale(hand.target, 1 / MM), m);
      if (!grip || !at) { this.ui.pull.hidden = true; return; }
      const strained = this.hold && this.hold.strained > 0.4 ? " strained" : "";
      const xy = (p) => ({ x: p[0].toFixed(1), y: p[1].toFixed(1) });
      root.append(svg("line", { x1: xy(grip).x, y1: xy(grip).y, x2: xy(at).x, y2: xy(at).y, class: "ho-line-halo" }));
      root.append(svg("line", { x1: xy(grip).x, y1: xy(grip).y, x2: xy(at).x, y2: xy(at).y, class: `ho-line${strained}` }));
      root.append(svg("circle", { cx: xy(grip).x, cy: xy(grip).y, r: 4, class: "ho-grip" }));
      root.append(svg("circle", { cx: xy(at).x, cy: xy(at).y, r: 6, class: `ho-hand${strained}` }));
      // the number stays in sight when the hand is beyond the edge of the view
      const wide = v.canvas.clientWidth;
      const high = v.canvas.clientHeight;
      let x = Math.max(6, Math.min(wide - 6, at[0]));
      const panel = this.ui.panel; // not over the panel either
      if (at[1] < v.hud.offsetTop + panel.offsetTop + panel.offsetHeight + 28) x = Math.max(x, v.hud.offsetLeft + panel.offsetWidth - 8);
      this.ui.pull.classList.toggle("left", x > wide - 190);
      this.ui.pull.classList.toggle("strained", !!strained);
      this.ui.pull.style.left = `${x}px`;
      this.ui.pull.style.top = `${Math.max(34, Math.min(high - 6, at[1]))}px`;
    }

    // -------------------------------------------------------------- the simulation's frames
    /** Something may move again: compute and draw until everything is at rest. */
    wake() {
      const w = this.world;
      if (!w) return;
      w.wake();
      if (!this.raf) {
        this.last = performance.now();
        this.raf = requestAnimationFrame((now) => this.frame(now));
      }
    }

    frame(now) {
      this.raf = 0;
      const w = this.world;
      if (!this.on || !w) return;
      // real time as far as this computer manages it; a long pause (another tab) is not caught up on
      const dt = Math.min(Math.max(now - this.last, 0) / 1000, 0.05);
      this.last = now;
      const began = performance.now();
      let left = dt;
      while (left > 1e-9 && !w.asleep) {
        const piece = Math.min(left, 4 * w.h);
        w.step(piece);
        left -= piece;
        if (performance.now() - began > FRAME_BUDGET) break;
      }
      if (dt > 0) this.speed += ((dt - left) / dt - this.speed) * 0.1;
      // a hand that pulls all it can for a while: what it holds is too heavy for it, or will not give
      if (this.hold) this.hold.strained = w.hand && w.hand.limited ? this.hold.strained + dt : 0;
      this.show();
      this.viewer.renderNow(now);
      if (now - this.readAt > READOUT_MS || w.asleep) { this.readAt = now; this.renderReadout(); }
      if (!w.asleep) this.raf = requestAnimationFrame((t) => this.frame(t));
    }

    /** Tell the viewer where every part is now. */
    show() {
      const w = this.world;
      const base = this.viewer.modelBounds;
      const min = base ? base.min.slice() : [0, 0, 0];
      const max = base ? base.max.slice() : [0, 0, 0];
      for (const b of w.bodies) {
        if (!b.objects.length) continue;
        const pose = P.bodyMatrix(b);
        for (const name of b.objects) this.poses.set(name, pose);
        if (b.im === 0) continue;
        const r = (b.radius * 1.05) / MM;
        for (let k = 0; k < 3; k++) {
          const c = b.x[k] / MM;
          if (c - r < min[k]) min[k] = c - r;
          if (c + r > max[k]) max[k] = c + r;
        }
      }
      // the shadows lie a little to the side of what is high up
      const high = max[2] - min[2];
      max[0] += 0.3 * high;
      max[1] += 0.3 * high;
      this.viewer.setPoses(this.poses, { min, max });
    }

    // -------------------------------------------------------------- the hand
    /** How firmly the hand holds (N/m): it gives HAND_REACH under all it can pull; a crane gives a
     *  fiftieth of that under everything there is to lift. */
    handStiffness() {
      const limit = HANDS.find((h) => h[0] === this.strength)[2];
      if (Number.isFinite(limit)) return Math.max(limit / HAND_REACH, P.HAND_STIFFNESS / 20);
      const all = this.world.bodies.reduce((sum, b) => sum + (b.fixed ? 0 : b.mass), 0);
      return Math.max(P.HAND_STIFFNESS, (all * G) / 0.02);
    }

    applyStrength() {
      const w = this.world;
      if (!w) return;
      w.handStrength = HANDS.find((h) => h[0] === this.strength)[2];
      w.handStiffness = this.handStiffness();
    }

    // -------------------------------------------------------------- the panel
    buildPanel() {
      const ui = {};
      ui.panel = el("div", { class: "viewer-panel handson-panel", role: "region", "aria-label": "Hands-on mode" });
      ui.panel.hidden = true;
      ui.reset = el("button", { type: "button", class: "vp-btn", title: "Put every part back where the model has it", text: "Put back" });
      ui.reset.addEventListener("click", () => this.reset());
      const close = el("button", { type: "button", class: "vp-icon", "aria-label": "Leave hands-on mode",
        title: "Leave hands-on mode (Esc): the parts go back where the model has them", text: "✕" });
      close.addEventListener("click", () => this.stop());
      ui.panel.append(el("div", { class: "vp-head" }, el("span", { class: "vp-title", text: "Hands-on" }), ui.reset, close));
      ui.status = el("div", { class: "ho-status", "aria-live": "polite" });
      ui.meter = el("div", { class: "ho-meter", role: "presentation" }, el("span"));
      ui.slow = el("div", { class: "ho-slow", text: "Slow motion: this model is a lot to compute." });
      ui.slow.hidden = true;
      ui.joints = el("div", { class: "ho-joints" });
      ui.options = el("div", { class: "ho-options" });
      ui.notes = el("details", { class: "ho-notes" });
      ui.panel.append(el("div", { class: "vp-body" }, ui.status, ui.meter, ui.slow, ui.joints, ui.options, ui.notes));
      // next to the hand: how hard it pulls
      ui.pull = el("div", { class: "viewer-pull" });
      ui.pull.hidden = true;
      this.viewer.hud.append(ui.panel);
      this.viewer.container.append(ui.pull);
      this.ui = ui;
    }

    /** Build the panel for the model that was read (or show ``message`` while there is none). */
    renderPanel(message) {
      const ui = this.ui;
      const w = this.world;
      ui.joints.textContent = "";
      ui.options.textContent = "";
      ui.notes.textContent = "";
      ui.notes.hidden = true;
      ui.meter.hidden = true;
      ui.slow.hidden = true;
      ui.reset.disabled = !w;
      this.rows = [];
      if (!w) { ui.status.textContent = message || ""; return; }

      for (const joint of w.joints) {
        for (const ax of joint.list) {
          const name = joint.list.length > 1 ? `${joint.label} (${ax.kind === "angle" ? "turn" : "slide"})` : joint.label;
          const value = el("span", { class: "ho-value" });
          const mode = el("select", { class: "ho-mode", "aria-label": `How ${name} behaves`,
            title: "Moves freely, springs back to where it started, or stays where it is put" });
          for (const [key, text] of MODES) mode.append(el("option", { value: key, text }));
          mode.value = ax.mode;
          const firm = el("input", { type: "range", class: "ho-firm", min: -100, max: 100, step: 5, value: 0,
            "aria-label": `How firm ${name} is` });
          const firmRow = el("label", { class: "ho-firm-row" }, el("span", { text: "Soft" }), firm, el("span", { text: "Firm" }));
          const apply = () => {
            ax.mode = mode.value;
            ax.rest = ax.start;
            ax.setFirmness(4 ** (Number(firm.value) / 100)); // a quarter to four times what suits its load
            firmRow.hidden = ax.mode === "free";
            firm.title = ax.mode === "spring" ? "The return spring: weaker or stronger" : "The friction that holds it: less or more";
            this.wake();
          };
          mode.addEventListener("change", apply);
          firm.addEventListener("input", apply);
          firmRow.hidden = ax.mode === "free";
          ui.joints.append(el("div", { class: "ho-joint" },
            el("div", { class: "ho-joint-head" }, el("span", { class: "ho-name", text: name, title: name }), value), mode, firmRow));
          this.rows.push({ ax, value });
        }
      }
      if (w.joints.length) ui.joints.prepend(el("div", { class: "ho-heading", text: w.joints.length > 1 ? "Joints" : "Joint" }));

      const held = w.bodies.filter((b) => b.held && !b.fixed);
      if (held.length) {
        const box = el("input", { type: "checkbox" });
        box.checked = w.holdBase;
        box.addEventListener("change", () => { w.setHoldBase(box.checked); this.over = null; this.renderStatus(); this.wake(); });
        const names = held.map((b) => b.label).join(", ");
        ui.options.append(el("label", { class: "ho-check", title: `The grounded part stays where it is: ${names}. Clear this to handle the whole model.` },
          box, el("span", { text: `Hold the base in place (${names})` })));
      }
      const strength = el("select", { class: "ho-strength", "aria-label": "How strong the hand is",
        title: "What the hand can lift. A part that is too heavy for it stays down, as it would." });
      for (const [key, text] of HANDS) strength.append(el("option", { value: key, text }));
      strength.value = this.strength;
      strength.addEventListener("change", () => { this.strength = strength.value; this.applyStrength(); this.wake(); });
      ui.options.append(el("label", { class: "ho-row" }, el("span", { text: "Hand" }), strength));
      ui.strength = strength;

      const notes = [...w.notes];
      if (w.apart.length) {
        const pairs = w.apart.slice(0, 6).map(([a, b]) => `${a} and ${b}`).join("; ");
        notes.push(`These outlines overlap as modelled, so they pass through each other: ${pairs}${w.apart.length > 6 ? "; …" : ""}.`);
      }
      notes.push("Outlines are convex: a part cannot go into another's hole or pocket unless a joint holds it there.");
      notes.push("The model itself does not change. Leave the mode and every part is where it was.");
      ui.notes.hidden = false;
      ui.notes.append(el("summary", { text: "About what you feel" }), el("ul", {}, ...notes.map((n) => el("li", { text: n }))));
      this.renderStatus();
      this.renderReadout();
    }

    /** The line that says what is in the hand, or under the pointer, or what there is. */
    renderStatus() {
      const ui = this.ui;
      const w = this.world;
      if (!w) return;
      const hand = w.hand;
      ui.meter.hidden = !hand;
      if (hand) {
        ui.status.textContent = `In your hand: ${hand.body.label} · ${massText(hand.body.mass)}`;
      } else if (this.over) {
        const b = this.over;
        ui.status.textContent = b.im > 0 ? `${b.label} · ${massText(b.mass)}`
          : `${b.label} · ${b.mass ? `${massText(b.mass)} · held in place` : "no weight"}`;
      } else {
        const all = w.bodies.filter((b) => b.objects.length && !b.fixed);
        const still = all.filter((b) => b.im === 0).length;
        const total = all.reduce((sum, b) => sum + b.mass, 0);
        ui.status.textContent = "Drag a part to pick it up or push it. Scroll while you hold it: nearer or farther. "
          + `${all.length} ${all.length === 1 ? "part" : "parts"}, ${massText(total)} in all`
          + `${still ? `; ${still} ${still === 1 ? "is" : "are"} held in place` : ""}.`;
      }
    }

    /** The numbers that change while things move. */
    renderReadout() {
      const ui = this.ui;
      const w = this.world;
      if (!w) return;
      const hand = w.hand;
      if (hand) {
        const limit = w.handStrength;
        const text = forceText(hand.pull);
        const strained = !!this.hold && this.hold.strained > 0.4;
        const what = `${hand.body.label} · ${massText(hand.body.mass)}`;
        ui.pull.textContent = strained ? `${text}: all this hand can` : text;
        const full = Number.isFinite(limit) ? limit : Math.max(hand.pull, hand.body.mass * G * 2, 1e-9);
        ui.meter.firstChild.style.width = `${Math.round(Math.max(0, Math.min(1, hand.pull / full)) * 100)}%`;
        ui.meter.classList.toggle("strained", strained);
        ui.meter.title = `The hand pulls with ${text}`;
        if (!strained) ui.status.textContent = `In your hand: ${what} · pulling ${text}`;
        else if (hand.body.mass * G > limit) ui.status.textContent = `Too heavy for this hand: ${what}. Choose a stronger hand below.`;
        else ui.status.textContent = `${what} does not give: the hand pulls as hard as it can.`;
      }
      for (const { ax, value } of this.rows || []) {
        const stop = ax.atStop ? (ax.atStop > 0 ? " (at its upper stop)" : " (at its lower stop)") : "";
        value.textContent = ax.kind === "angle" ? `${(ax.value / P.DEG).toFixed(1)}°` : `${(ax.value / MM).toFixed(1)} mm`;
        value.title = `${ax.kind === "angle" ? "Angle" : "Travel"} of the joint${stop}`;
        value.classList.toggle("stopped", !!ax.atStop);
      }
      ui.slow.hidden = !(this.speed < 0.7 && !w.asleep);
    }

    /** Everything back where the model has it, at rest. */
    reset() {
      const w = this.world;
      if (!w) return;
      this.hold = null;
      w.reset();
      for (const j of w.joints) for (const ax of j.list) ax.rest = ax.start;
      this.viewer.setHoverObjects(null);
      this.renderStatus();
      this.wake();
    }
  }

  HandsOn.massText = massText;
  HandsOn.forceText = forceText;
  window.CopilotHandsOn = HandsOn;
})();
