/* OpenFillet: move and turn a part with handles in the 3D view, or with typed values.
 *
 * Arrows move along X, Y and Z, squares in a plane, rings turn about the part's middle; a panel has the
 * same as numbers. While a handle is dragged the part follows the pointer; on release the server shows
 * what the move really does (parts joined to it follow, a cut made with it changes; see preview.js).
 * Apply runs transform_object, one version that Undo takes back; Esc leaves the model as it was.
 *
 * Whether a part can be moved comes from GET /placement (openfillet/scene/direct.py). When a joint, an
 * attachment or a formula places it, the panel says so and offers what to do instead.
 *
 * build.js makes one: new CopilotMoveTool(ui) with {h, api, toast, exec, projectId(), viewer(), preview,
 * parseLength, toggleHandsOn(), editJoint(joint), changed()}.
 */
"use strict";

(() => {
  const M = window.CopilotMoveMath;
  const SVG_NS = "http://www.w3.org/2000/svg";
  const SIZE = 92; // px: the arrows' length
  const TURN_STEP = 5; // degrees
  const NAMES = ["x", "y", "z"];

  function svg(tag, attrs) {
    const n = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
    return n;
  }
  const path = (pts) => pts.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join("");
  const text = (x) => String(Number(x.toFixed(4)) + 0);

  class MoveTool {
    constructor(ui) {
      this.ui = ui;
      this.moveTool = true; // for viewer.tools(): this is not hands-on mode
      this.on = false;
      this.seq = 0;
      this.reset();
    }

    reset() {
      this.info = null;
      this.t = [0, 0, 0];
      this.turns = [0, 0, 0];
      this.list = [];
      this.hot = null;
      this.drag = null;
    }

    /** Start with an object, or go on with another one. */
    async start(name, label) {
      const v = this.ui.viewer();
      if (!v) return;
      const seq = ++this.seq;
      if (!this.on) {
        this.on = true;
        this.v = v;
        this.projectId = this.ui.projectId();
        this.build();
        v.setInteraction(this);
        this.ui.changed();
      }
      this.ui.preview.clear();
      this.reset();
      this.say("");
      this.title.textContent = `Move ${label || name}`;
      this.form.hidden = true;
      this.blocked.hidden = true;
      v.render();
      let info;
      try {
        info = await this.ui.api("GET", `/api/projects/${this.projectId}/placement?object=${encodeURIComponent(name)}`);
      } catch (err) {
        if (seq !== this.seq) return;
        this.ui.toast(err.message, "error");
        this.stop();
        return;
      }
      if (seq !== this.seq || !this.on) return;
      this.info = info;
      this.title.textContent = `Move ${info.label}`;
      if (info.movable) {
        this.form.hidden = false;
        this.note.textContent = info.note || "";
        this.note.hidden = !info.note;
        this.fill();
        const first = this.fields.move[0];
        first.focus({ preventScroll: true });
        first.select();
      } else this.showBlocked(info);
      v.render();
    }

    /** Leave the tool; the model is as it was unless the move was applied. */
    stop(applied) {
      if (!this.on) return;
      this.on = false;
      this.seq += 1;
      this.ui.preview.clear(applied === true);
      this.reset();
      if (this.panel) { this.panel.remove(); this.panel = null; }
      const v = this.v;
      v.canvas.style.cursor = "";
      if (v.interaction === this) v.setInteraction(null);
      this.ui.changed();
    }

    // -------------------------------------------------------------- the panel
    build() {
      const h = this.ui.h;
      const row = (name, label, unit) => {
        const inputs = NAMES.map((axis, k) => {
          const x = h("input", { type: "text", class: `vp-number mt-${axis}`, inputmode: "decimal", autocomplete: "off",
            spellcheck: "false", maxlength: "40", "aria-label": `${label} ${axis.toUpperCase()} (${unit})`,
            title: unit === "mm" ? "A number, or a length with its unit such as 1/4 in" : "Degrees" });
          x.addEventListener("input", () => this.typed(name, k));
          x.addEventListener("focus", () => x.select());
          return x;
        });
        this.fields[name] = inputs;
        return h("div", { class: "mt-row" }, h("span", { class: "vp-axis", text: label }), ...inputs,
          h("span", { class: "vp-unit", text: unit }));
      };
      this.fields = {};
      this.title = h("span", { class: "vp-title" });
      this.note = h("p", { class: "vp-hint", hidden: true });
      this.status = h("p", { class: "vp-hint mt-status", "aria-live": "polite" });
      this.applyBtn = h("button", { type: "submit", class: "btn primary rp-small", text: "Apply" });
      this.form = h("form", { class: "mt-form", novalidate: true, hidden: true },
        h("div", { class: "mt-row mt-head", "aria-hidden": "true" }, h("span", { class: "vp-axis" }),
          ...NAMES.map((n) => h("span", { class: `mt-name mt-${n}`, text: n.toUpperCase() })), h("span", { class: "vp-unit" })),
        row("move", "Move", "mm"), row("turn", "Turn", "°"), row("center", "Centre", "mm"), this.note,
        h("p", { class: "vp-hint", text: "Drag an arrow, a square or a ring. Hold Shift for no steps. Turns are about the "
          + "part's middle: X, then Y, then Z." }),
        this.status,
        h("div", { class: "rp-buttons" },
          h("button", { type: "button", class: "btn rp-small", text: "Reset", onclick: () => this.set([0, 0, 0], [0, 0, 0]) }),
          h("button", { type: "button", class: "btn rp-small", text: "Cancel", onclick: () => this.stop() }), this.applyBtn));
      this.form.addEventListener("submit", (e) => { e.preventDefault(); this.apply(); });
      this.blocked = h("div", { class: "mt-blocked", hidden: true });
      this.panel = h("div", { class: "viewer-panel move-panel", role: "dialog", "aria-label": "Move a part" },
        h("div", { class: "vp-head" }, this.title,
          h("button", { type: "button", class: "vp-icon", "aria-label": "Close", text: "✕", onclick: () => this.stop() })),
        this.form, this.blocked);
      this.panel.addEventListener("keydown", (e) => {
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); this.stop(); }
      });
      this.v.hud.append(this.panel);
    }

    showBlocked(info) {
      const h = this.ui.h;
      this.blocked.textContent = "";
      this.blocked.append(h("p", { class: "mt-why", text: `${info.why}.` }), h("p", { class: "vp-hint", text: info.todo }));
      if (info.joints) {
        const buttons = info.joints.slice(0, 3).map((j) => h("button", { type: "button", class: "btn rp-small",
          text: `Edit ${j.label}`, onclick: () => { this.stop(); this.ui.editJoint(j); } }));
        buttons.push(h("button", { type: "button", class: "btn rp-small", text: "Hands-on",
          onclick: () => { this.stop(); this.ui.toggleHandsOn(); } }));
        this.blocked.append(h("div", { class: "mt-buttons" }, ...buttons));
      }
      this.blocked.hidden = false;
      const first = this.blocked.querySelector("button") || this.panel.querySelector("button");
      first.focus({ preventScroll: true });
    }

    say(message, isError) {
      if (!this.status) return;
      this.status.textContent = message;
      this.status.classList.toggle("error", !!isError);
    }

    fill(except) {
      const center = M.add(this.info.center, this.t);
      for (const [name, values] of [["move", this.t], ["turn", this.turns], ["center", center]]) {
        this.fields[name].forEach((x, k) => {
          if (x === except) return;
          x.value = text(values[k]);
          x.removeAttribute("aria-invalid");
        });
      }
      this.applyBtn.disabled = this.still();
    }

    typed(name, k) {
      const x = this.fields[name][k];
      const value = name === "turn" ? Number(x.value.trim() || NaN) : this.ui.parseLength(x.value, "mm");
      const ok = Number.isFinite(value);
      if (ok) x.removeAttribute("aria-invalid"); else x.setAttribute("aria-invalid", "true");
      this.applyBtn.disabled = !ok;
      if (!ok) { this.say("Enter numbers, or lengths with a unit such as 1/4 in."); return; }
      if (name === "move") this.t[k] = value;
      else if (name === "turn") this.turns[k] = value;
      else this.t[k] = value - this.info.center[k];
      this.fill(x);
      this.local();
      this.look();
    }

    set(t, turns) {
      if (!this.info || !this.info.movable) return;
      this.t = t;
      this.turns = turns;
      this.fill();
      this.local();
      this.look();
    }

    still() { return [...this.t, ...this.turns].every((x) => Math.abs(x) < 1e-9); }

    // -------------------------------------------------------------- showing and doing it
    args() {
      const a = { object: this.info.object };
      if (this.t.some((x) => Math.abs(x) > 1e-9)) a.translate = this.t.slice();
      const r = M.axisAngle(M.fromTurns(this.turns));
      if (r.angle > 1e-9) { // (the tool moves first, then turns: about where the middle is by then)
        Object.assign(a, { rotation_axis: r.axis, rotation_angle: r.angle, rotation_center: M.add(this.info.center, this.t) });
      }
      return a;
    }

    /** Draw the part itself where it would be, at once. */
    local() {
      const v = this.v;
      const m = M.matrix(this.t, M.fromTurns(this.turns), this.info.center);
      v.setPreview(this.still() ? null : { moved: this.info.shown.map((name) => ({ name, matrix: m })) });
      v.render();
    }

    /** Ask what the move does to everything else. */
    look() {
      if (this.still()) { this.ui.preview.clear(); this.say(""); return; }
      this.ui.preview.ask("transform_object", this.args(), (err, answer) => {
        if (!this.on) return;
        if (err) { this.local(); this.say(err.message, true); return; }
        const own = new Set(this.info.shown);
        const others = new Set([...answer.moved.map((m) => m.name), ...answer.scene.objects.map((o) => o.name)]
          .filter((n) => !own.has(n)));
        const gone = [...own].filter((n) => !answer.moved.some((m) => m.name === n) && !answer.scene.objects.some((o) => o.name === n));
        this.say(gone.length && !others.size ? "Nothing moves: something else holds this part in place."
          : others.size ? `${others.size} other ${others.size === 1 ? "object follows" : "objects follow"}.` : "");
      });
    }

    async apply() {
      if (!this.info || !this.info.movable || this.still() || this.applyBtn.disabled) return;
      const label = this.info.label;
      this.applyBtn.disabled = true;
      this.say("Working…");
      try {
        await this.ui.exec("transform_object", this.args());
      } catch (err) {
        if (this.on) { this.say(err.message, true); this.applyBtn.disabled = false; }
        return;
      }
      this.ui.toast(`${label} moved.`, "ok");
      this.stop(true);
    }

    // -------------------------------------------------------------- what the viewer asks (setInteraction)
    modelChanged() { // by the copilot, or an undo
      if (!this.on || !this.info) return;
      const { object, label } = this.info;
      this.start(object, label);
    }

    modelGone() { this.stop(); }

    escape() { this.stop(); }

    replaced() { this.stop(); } // hands-on mode starts

    wheel() {}

    click(x, y) { // another part
      const hit = this.v.pickTable[this.v.pickAt(x, y)];
      if (hit && !(this.info && this.info.shown && this.info.shown.includes(hit.obj.name))) this.start(hit.obj.name, hit.obj.label);
    }

    place(m) {
      if (!this.info || !this.info.movable) { this.list = []; return; }
      const v = this.v;
      const center = M.add(this.info.center, this.t);
      const depth = m.persp ? M.dot(M.sub(center, m.eye), m.f) / m.dist : 1;
      this.mm = v.camera.height / (v.canvas.clientHeight || 1) * Math.max(depth, 1e-3);
      this.list = M.handles(center, SIZE * this.mm);
      for (const h of this.list) h.screen = h.points.map((p) => v.project(p, m));
      // an arrow that points at the eye, and a square seen from its edge, cannot be dragged
      this.list = this.list.filter((h) => {
        const look = Math.abs(M.dot(M.AXES[h.axis], m.f));
        return h.kind === "move" ? look < 0.97 : h.kind === "plane" ? look > 0.2 : true;
      });
    }

    overlay(m, root) {
      this.place(m);
      for (const h of this.list) {
        if (h.screen.some((p) => !p)) continue;
        if (this.drag && !this.same(h, this.drag.h)) continue;
        const hot = this.same(h, this.drag ? this.drag.h : this.hot);
        const cls = `mh mh-${NAMES[h.axis]} mh-${h.kind}${hot ? " hot" : ""}`;
        const d = path(h.screen);
        if (h.kind === "plane") root.append(svg("path", { d: `${d}Z`, class: cls }));
        else {
          root.append(svg("path", { d, class: "mh-halo" }), svg("path", { d, class: cls }));
          if (h.kind === "move") {
            const [a, b] = h.screen;
            const l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
            const [ux, uy] = [(b[0] - a[0]) / l, (b[1] - a[1]) / l];
            root.append(svg("path", { class: `${cls} mh-tip`,
              d: `${path([[b[0] + ux * 11, b[1] + uy * 11], [b[0] - uy * 5.5, b[1] + ux * 5.5], [b[0] + uy * 5.5, b[1] - ux * 5.5]])}Z` }));
          }
        }
      }
      if (this.drag && this.drag.text) {
        const p = this.v.project(M.add(this.info.center, this.t), m);
        if (p) {
          const label = svg("text", { x: p[0] + 16, y: p[1] - 14, class: "mh-text" });
          label.textContent = this.drag.text;
          root.append(label);
        }
      }
    }

    same(a, b) { return !!a && !!b && a.kind === b.kind && a.axis === b.axis; }

    hover(x, y) {
      const h = x === undefined ? null : M.handleAt(this.list, [x, y]);
      if (this.same(h, this.hot) || h === this.hot) return;
      this.hot = h;
      this.v.canvas.style.cursor = h ? "grab" : "";
      this.v.render();
    }

    pointerDown(x, y, e) {
      if (!this.info || !this.info.movable) return false;
      const h = M.handleAt(this.list, [x, y], e && e.pointerType === "touch" ? 16 : 7);
      if (!h) return false;
      const m = this.v.matrices();
      const origin = M.add(this.info.center, this.t);
      this.drag = { h, origin, m, start: [x, y], t: this.t.slice(), r: M.fromTurns(this.turns), total: 0, text: "" };
      const ray = this.v.ray(x, y, m);
      const d = this.drag;
      if (h.kind === "move") d.from = M.alongAxis(ray, origin, M.AXES[h.axis]);
      else {
        d.from = M.onPlane(ray, origin, M.AXES[h.axis]);
        // a ring seen from its edge: the pointer pulls it along its tangent instead
        if (h.kind === "turn" && (!d.from || Math.abs(M.dot(ray.dir, M.AXES[h.axis])) < 0.2)) {
          const pts = h.screen;
          let i = 0;
          pts.forEach((p, k) => { if (Math.hypot(p[0] - x, p[1] - y) < Math.hypot(pts[i][0] - x, pts[i][1] - y)) i = k; });
          const eye = m.f; // of the two points there, the one in front
          const j = (pts.length - 1 - i + pts.length) % pts.length;
          const front = [i, j].sort((a, b) => M.dot(M.sub(h.points[a], h.points[b]), eye))[0];
          const k = Math.hypot(pts[front][0] - x, pts[front][1] - y) < 9 ? front : i;
          const a = pts[Math.max(0, k - 1)];
          const b = pts[Math.min(pts.length - 1, k + 1)];
          const l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
          d.tangent = [(b[0] - a[0]) / l, (b[1] - a[1]) / l];
        }
        if (!d.from && !d.tangent) { this.drag = null; return false; }
      }
      this.v.canvas.style.cursor = "grabbing";
      this.v.render();
      return true;
    }

    pointerMove(x, y, e) {
      const d = this.drag;
      if (!d) return;
      const free = !!(e && e.shiftKey);
      const k = d.h.axis;
      const ray = this.v.ray(x, y, d.m);
      const step = M.moveStep(this.mm);
      const go = (value) => (free ? Number(value.toFixed(4)) : M.snap(value, step));
      if (d.h.kind === "move") {
        const s = M.alongAxis(ray, d.origin, M.AXES[k]);
        if (s === null || d.from === null) return;
        this.t = d.t.slice();
        this.t[k] = go(d.t[k] + s - d.from);
        d.text = `${NAMES[k].toUpperCase()} ${text(this.t[k])} mm`;
      } else if (d.h.kind === "plane") {
        const p = M.onPlane(ray, d.origin, M.AXES[k]);
        if (!p) return;
        const [i, j] = [(k + 1) % 3, (k + 2) % 3].sort();
        this.t = d.t.slice();
        for (const a of [i, j]) this.t[a] = go(d.t[a] + p[a] - d.from[a]);
        d.text = `${NAMES[i].toUpperCase()} ${text(this.t[i])}, ${NAMES[j].toUpperCase()} ${text(this.t[j])} mm`;
      } else {
        let angle;
        if (d.tangent) {
          angle = ((x - d.start[0]) * d.tangent[0] + (y - d.start[1]) * d.tangent[1]) / (SIZE * 0.74) * 180 / Math.PI;
        } else {
          const p = M.onPlane(ray, d.origin, M.AXES[k]);
          if (!p) return;
          const now = M.angleAbout(k, d.origin, p) - M.angleAbout(k, d.origin, d.from);
          d.total += M.wrap(now - d.total); // more than half a turn goes on counting
          angle = d.total;
        }
        angle = free ? Number(angle.toFixed(2)) : M.snap(angle, TURN_STEP);
        this.turns = M.toTurns(M.compose(M.about(k, angle), d.r)).map((a) => Number(a.toFixed(6)));
        d.text = `${NAMES[k].toUpperCase()} ${text(angle)}°`;
      }
      this.fill();
      this.local();
    }

    pointerUp() {
      this.drag = null;
      this.v.canvas.style.cursor = "";
      this.v.render();
      this.look();
    }
  }

  window.CopilotMoveTool = MoveTool;
})();
