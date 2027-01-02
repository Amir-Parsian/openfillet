/* OpenFillet's sketch editor: draw and change a sketch by hand, over the 3D view.
 *
 * The server keeps the sketch being edited as a copy (openfillet/web/sketches.py) and FreeCAD's solver
 * works out every step; this file draws what it answers and turns clicks and keys into steps. The model
 * changes once, on Finish. sketchmath.js has the geometry (snapping, which constraints suit a selection).
 *
 * app.js calls CopilotSketch.init(host) once and project(id) when a project is shown; the ribbon asks
 * commands(selection) for its "New sketch", "Sketch on face" and "Edit sketch" buttons.
 */
"use strict";

(() => {
  const M = window.CopilotSketchMath;
  const SVG_NS = "http://www.w3.org/2000/svg";
  const STORE_KEY = "openfillet.sketch";  // sessionStorage: {project id: session id}, to go on after a reload
  const SNAP_PX = 9;
  const MAC = /Mac|iP/.test(navigator.platform || "");
  const NOBODY = -2000;

  // 16 x 16 stroke icons; constant markup
  const ICONS = {
    sketch: '<path d="M2 12.2 5.6 5l3.6 4.3 4.7-6.8"/><path d="M2 14.3h12"/>',
    "sk-select": '<path d="M3 2.2l9.6 5.2-4.1 1.1 2.6 4.6-1.6.9-2.6-4.6L3.6 12.4z"/>',
    "sk-line": '<path d="M3.2 12.8 12.8 3.2"/><circle cx="2.6" cy="13.4" r="1.2"/><circle cx="13.4" cy="2.6" r="1.2"/>',
    "sk-chain": '<path d="M2.4 12.4 5.6 4.2l4.6 7 3.4-8"/>',
    "sk-rect": '<path d="M2.2 4h11.6v8H2.2z"/>',
    "sk-crect": '<path d="M2.2 4h11.6v8H2.2z"/><path d="M8 6.6v2.8M6.6 8h2.8"/>',
    "sk-circle": '<circle cx="8" cy="8" r="5.8"/><path d="M8 7.2v1.6M7.2 8h1.6"/>',
    "sk-arc": '<path d="M2.4 12.2a5.8 5.8 0 1 1 11.2 0"/><circle cx="8" cy="4.4" r=".8"/>',
    "sk-carc": '<path d="M13.6 11a6.2 6.2 0 0 0-8-7.6"/><path d="M13.6 11 7 10.4 5.6 3.4" opacity=".45"/>',
    "sk-slot": '<path d="M5 4.6h6a3.4 3.4 0 0 1 0 6.8H5a3.4 3.4 0 0 1 0-6.8z"/>',
    "sk-point": '<circle cx="8" cy="8" r="1.6"/><path d="M8 2.4v2M8 11.6v2M2.4 8h2M11.6 8h2"/>',
    "sk-trim": '<path d="M2 8h3.4M10.6 8H14"/><path d="M6.4 3v10M9.6 3v10" opacity=".45"/>',
    "sk-dim": '<path d="M2.4 3v10M13.6 3v10M2.4 8h11.2M4.6 6 2.4 8l2.2 2M11.4 6l2.2 2-2.2 2"/>',
    "sk-ref": '<path d="M2 11.5 8 14l6-2.5L8 9z" opacity=".45"/><path d="M8 1.8v5.4M5.9 5.2 8 7.2l2.1-2"/><path d="M2 11.5 8 9"/>',
    "sk-constr": '<path d="M2.4 13.6 13.6 2.4" stroke-dasharray="3 2.2"/>',
    "sk-delete": '<path d="M2.6 4.2h10.8M6.2 4.2V2.4h3.6v1.8M3.9 4.2l.7 9.6h6.8l.7-9.6"/>',
    "sk-undo": '<path d="M5.4 3 2.4 6l3 3"/><path d="M2.4 6h6.8a4 4 0 0 1 0 8H6"/>',
    "sk-redo": '<path d="M10.6 3l3 3-3 3"/><path d="M13.6 6H6.8a4 4 0 0 0 0 8H10"/>',
    Coincident: '<path d="M2.4 2.8 8 8M13.6 2.8 8 8"/><circle class="fill" cx="8" cy="8" r="2"/>',
    PointOnObject: '<path d="M2 12.5C5 6.5 10 5 14 5.5"/><circle class="fill" cx="7.4" cy="7.2" r="1.8"/>',
    Horizontal: '<path d="M2.4 8h11.2M2.4 6v4M13.6 6v4"/>',
    Vertical: '<path d="M8 2.4v11.2M6 2.4h4M6 13.6h4"/>',
    Parallel: '<path d="M4 13 8.4 3M8.2 13l4.4-10"/>',
    Perpendicular: '<path d="M2.6 13h10.8M8 13V3"/>',
    Tangent: '<circle cx="8" cy="9.2" r="4.4"/><path d="M2.2 4.8h11.6"/>',
    Equal: '<path d="M3.4 6.2h9.2M3.4 9.8h9.2"/>',
    Symmetric: '<path d="M8 2v12" stroke-dasharray="2 1.6"/><path d="M5.6 5 2.4 8l3.2 3M10.4 5l3.2 3-3.2 3"/>',
    Block: '<path d="M4 7.2h8v6H4zM5.6 7.2V5.4a2.4 2.4 0 0 1 4.8 0v1.8"/>',
    Distance: '<path d="M3 13 13 3M3 13l.6-3.2M3 13l3.2-.6M13 3l-.6 3.2M13 3l-3.2.6"/>',
    DistanceX: '<path d="M2.4 4v8M13.6 4v8M2.4 8h11.2"/>',
    DistanceY: '<path d="M4 2.4h8M4 13.6h8M8 2.4v11.2"/>',
    Angle: '<path d="M13.4 13H2.8L11 3.4"/><path d="M9.6 13a6.6 6.6 0 0 0-2.2-5.2" opacity=".6"/>',
    Radius: '<circle cx="8" cy="8" r="5.8"/><path d="M8 8l4.1-4.1"/>',
    Diameter: '<circle cx="8" cy="8" r="5.8"/><path d="M3.9 12.1 12.1 3.9"/>',
  };

  // the tools: what to do at each click, and what a typed value means then
  const TOOLS = {
    select: { label: "Select", key: "Esc", title: "Select and drag", hints: ["Click to select (Shift adds), drag to move, double-click a dimension to change it"] },
    line: { label: "Line", key: "L", title: "One line: two clicks", hints: ["Click where the line starts", "Click where it ends, or type its length"], typed: [null, "Length"] },
    chain: { label: "Lines", key: "P", title: "Connected lines, until you click the first point, press Enter or right-click",
      hints: ["Click where the lines start", "Click the next corner or type the length. A: switch to a tangent arc. Enter: end"], typed: [null, "Length"] },
    rect: { label: "Rectangle", key: "R", title: "Rectangle from corner to corner", hints: ["Click one corner", "Click the opposite corner, or type its size: 40 x 20"], typed: [null, "Width x height"] },
    crect: { label: "Centre rect.", key: "⇧R", title: "Rectangle around its centre", hints: ["Click the centre", "Click a corner, or type its size: 40 x 20"], typed: [null, "Width x height"] },
    circle: { label: "Circle", key: "C", title: "Circle: centre, then size", hints: ["Click the centre", "Click a point on the circle, or type its diameter"], typed: [null, "Diameter"] },
    arc: { label: "Arc", key: "A", title: "Arc through three points: start, end, then a point between", hints: ["Click where the arc starts", "Click where it ends", "Click a point the arc goes through, or type its radius"], typed: [null, null, "Radius"] },
    carc: { label: "Centre arc", key: "⇧A", title: "Arc around its centre: centre, start, end", hints: ["Click the arc's centre", "Click where the arc starts, or type its radius", "Click where it ends"], typed: [null, "Radius", null] },
    slot: { label: "Slot", key: "S", title: "Slot: the centres of its two ends, then its width", hints: ["Click the centre of one end", "Click the centre of the other end, or type the distance", "Click to set the width, or type it"], typed: [null, "Distance", "Width"] },
    point: { label: "Point", key: "O", title: "A point, for instance to measure from", hints: ["Click where the point goes"] },
    trim: { label: "Trim", key: "T", title: "Cut off the piece you click, up to the nearest crossings", hints: ["Click the piece to cut off. With nothing crossing it, the whole curve goes"] },
    dim: { label: "Dimension", key: "D", title: "Give a length, distance, angle, radius or diameter a value", hints: ["Click a line, circle, arc or point", "Click a second thing to measure to, or an empty spot for this one alone"] },
    ref: { label: "Use edge", key: "E", title: "Use an edge of the face in constraints and for snapping", hints: ["Click an edge of the face (grey). It turns purple and can be used in constraints"] },
  };
  const DRAWING = ["line", "chain", "rect", "crect", "circle", "arc", "carc", "slot", "point"];
  const CHANGING = ["trim", "dim", "ref"];
  const RULES = ["Coincident", "Horizontal", "Vertical", "Parallel", "Perpendicular", "Tangent", "Equal", "Symmetric", "Block"];
  const KEYS = { l: "line", p: "chain", r: "rect", R: "crect", c: "circle", a: "arc", A: "carc", s: "slot", o: "point",
    t: "trim", d: "dim", e: "ref" };

  let host = null;
  let S = null;  // the sketch being edited (null: none)
  const els = {};
  let frame = 0;
  const h = (...args) => host.h(...args);

  function svg(tag, attrs, ...children) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v);
    node.append(...children.filter((c) => c !== null && c !== undefined));
    return node;
  }
  function icon(name) {
    const node = svg("svg", { viewBox: "0 0 16 16", "aria-hidden": "true", class: "ricon" });
    node.innerHTML = ICONS[name] || "";  // constants above, never model data
    return node;
  }

  // ------------------------------------------------------------------ the server
  async function call(body) {
    return host.api("POST", `/api/projects/${S.pid}/sketch`, { session: S.id, ...body });
  }

  /** One step of the editor ({op, args}); true when it was done. Clicks made meanwhile wait for it. */
  async function step(op, args = {}) {
    const mine = S;
    S.busy = true;
    const slow = setTimeout(() => { if (S === mine) say("Waiting for the CAD engine…"); }, 700);
    let ok = false;
    try {
      const data = await call({ action: "do", rev: S.data.rev, op, args });
      if (S !== mine) return false;
      accept(data);
      say("");
      ok = true;
    } catch (err) {
      if (S !== mine) return false;
      await failed(err);
    } finally {
      clearTimeout(slow);
      mine.busy = false;
    }
    draw();
    while (S === mine && !S.busy && S.later.length) S.later.shift()();
    return ok;
  }
  /** Run now, or when the step under way is done (its answer may change what is under the pointer). */
  function soon(fn) {
    if (S.busy || S.drag) S.later.push(fn); else fn();
  }

  async function failed(err) {
    const mine = S;
    if (err.status === 404) {
      forget(S.pid);
      hide();
      host.toast(`${err.message} The model is as it was before.`, "error", 12000);
      return;
    }
    if (err.status === 412) {
      try {
        const data = await call({ action: "state" });
        if (S === mine) accept(data);
      } catch (_) { /* the message below says enough */ }
    }
    if (S === mine) say(err.message, "error");
  }

  function accept(data) {
    S.data = Object.assign({}, S.data, data);
    const exists = (g) => (g >= 0 ? g < data.geometry.length : g > -3 || -g - 3 < data.external.length);
    S.sel = S.sel.filter((x) => exists(x.g));
    S.picked = new Set([...S.picked].filter((i) => i < data.constraints.length));
    S.hover = null;
    renderBar();
    renderPanel();
  }

  // ------------------------------------------------------------------ open and close
  async function start(target) {
    const pid = host.projectId();
    if (S) throw new Error(`Finish or cancel ${S.data.label} first`);
    const data = await host.api("POST", `/api/projects/${pid}/sketch`, { action: "start", target });
    if (host.projectId() !== pid) return;
    show(pid, data);
  }

  async function open(target) {
    try {
      await start(target);
    } catch (err) {
      host.toast(err.message, "error", 9000);
    }
  }

  const stored = () => { try { return JSON.parse(sessionStorage.getItem(STORE_KEY) || "{}") || {}; } catch (_) { return {}; } };
  function remember(pid, sid) {
    const all = stored();
    if (sid) all[pid] = sid; else delete all[pid];
    try { sessionStorage.setItem(STORE_KEY, JSON.stringify(all)); } catch (_) { /* private mode */ }
  }
  const forget = (pid) => remember(pid, null);

  /** A project is shown: leave the sketch of another one (it is kept), or go on with this one's. */
  async function project(pid) {
    if (S && S.pid === pid) return;
    if (S) hide();
    const sid = stored()[pid];
    if (!sid) return;
    try {
      const data = await host.api("POST", `/api/projects/${pid}/sketch`, { action: "state", session: sid });
      if (host.projectId() === pid && !S) show(pid, data);
    } catch (_) {
      forget(pid);  // it ended meanwhile
    }
  }

  function show(pid, data) {
    build();
    S = { pid, id: data.session, data, view: { x: 0, y: 0, s: 4 }, size: [0, 0], tool: "select", draft: null, sel: [], picked: new Set(),
      hover: null, pointer: null, aim: null, construction: false, free: false, busy: false, later: [], drag: null, press: null,
      value: null, boxes: [], glyphs: true, mark: null, seen: false };
    remember(pid, data.session);
    host.showView();
    document.getElementById("project").classList.add("sketching");
    for (const el of els.under) el.inert = true;
    els.bar.hidden = els.root.hidden = false;
    renderBar();
    renderPanel();
    say("");
    measureSize();
    fit();
    els.canvas.focus({ preventScroll: true });
    if (!data.geometry.length) pick("chain");
  }

  function hide() {
    if (!S) return;
    closeValue();
    S = null;
    document.getElementById("project").classList.remove("sketching");
    for (const el of els.under) el.inert = false;
    els.bar.hidden = els.root.hidden = true;
  }

  async function finish(next, replace = false) {
    closeValue(true);
    if (S.busy || S.drag) { S.later.push(() => finish(next, replace)); return; }
    endDraft();
    const mine = S;
    const st = S.data.status;
    if (next && !st.closed) { say(st.open ? "The outline is open at the marked points; close it to make a solid from it" : "Draw a closed outline to make a solid from it", "error"); return; }
    if (next && st.open) { say("One of the outlines is open at the marked points; close it, or make it construction geometry", "error"); return; }
    S.busy = true;
    say("Writing the sketch to the model…");
    renderBar();
    let made = null;
    try {
      made = await call({ action: "finish", rev: S.data.rev, replace });
    } catch (err) {
      if (S !== mine) return;
      S.busy = false;
      renderBar();
      if (err.status === 409 && /Finish again to replace/.test(err.message)) {
        say(err.message, "error");
        if (confirm(`${err.message}.\n\nReplace it now?`)) finish(next, true);
      } else await failed(err);
      return;
    }
    forget(mine.pid);
    if (S === mine) hide();
    if (host.projectId() !== mine.pid) return;
    host.changed();
    if (!next) host.toast(`${made.label} ${made.new ? "added" : "changed"}.`, "ok");
    await chooseSketch(made, next);
  }

  /** Select the finished sketch and open the ribbon's own Extrude or Pocket form for it. */
  async function chooseSketch(made, next) {
    const pid = host.projectId();
    for (let k = 0; k < 100 && !host.treeNode(made.sketch); k += 1) {
      await new Promise((done) => { setTimeout(done, 100); });
      if (host.projectId() !== pid || S) return;
    }
    const v = host.viewer();
    if (!v || !host.treeNode(made.sketch)) return;
    const sel = v.selection();
    if (!(sel.length === 1 && sel[0].object === made.sketch && !(sel[0].elements || []).length)) v.selectObject(made.sketch, made.label, false);
    if (!next) return;
    const button = document.querySelector(`#ribbon [data-command="${next}"]`);
    if (button && button.getAttribute("aria-disabled") !== "true") button.click();
    else if (button) host.toast(button.title, "info", 9000);
  }

  async function cancel() {
    closeValue();
    if (S.data.can_undo && !confirm(`Leave ${S.data.label} without keeping what you drew? The model stays as it was.`)) return;
    const mine = S;
    forget(S.pid);
    call({ action: "cancel" }).catch(() => { /* an engine that is gone has nothing open */ });
    if (S === mine) hide();
  }

  // ------------------------------------------------------------------ the ribbon's commands
  /** The sketch commands that suit what is selected (`a`: ribbon.js analyse), or null. */
  function commands(a) {
    if (!host || !host.projectId()) return null;
    const list = [];
    const obj = a.one ? a.objects[0] : null;
    const why = S ? "Finish the sketch that is open first" : null;
    const start_ = (args) => start(args);
    if (obj && a.whole && obj.sketch) {
      list.push({ id: "editsketch", label: "Edit sketch", icon: "sketch", why, title: `Draw and change ${obj.label} by hand`,
        run: () => open({ sketch: obj.name }) });
    } else if (a.onlyFaces) {
      const face = a.faces.length === 1 && host.viewer() && host.viewer().faceInfo(obj.name, a.faces[0].element);
      list.push({ id: "facesketch", label: "Sketch on face", icon: "sketch",
        why: why || (obj.mesh ? "Meshes have no flat faces; convert the mesh to a solid first" : a.faces.length > 1 ? "Select one flat face"
          : !face ? "Show the part in the 3D view and pick the face there" : face.planar ? null : "A sketch needs a flat face"),
        title: "Start a sketch on the selected face", run: () => open({ object: obj.name, face: a.faces[0].element }) });
    } else if (!a.items.length || (obj && a.whole && obj.type === "PartDesign::Body")) {
      const bodies = [];
      const walk = (nodes) => { for (const n of nodes) { if (n.type === "PartDesign::Body") bodies.push([n.name, n.label]); walk(n.children || []); } };
      walk(host.tree());
      list.push({ id: "newsketch", label: "New sketch", icon: "sketch", why, title: "Draw a sketch on the XY, XZ or YZ plane",
        exec: start_,
        form: { title: "New sketch", submit: "Start drawing", fields: [
          { name: "plane", label: "Plane", type: "select", value: "XY", remember: false, options: [
            ["XY", "XY (seen from the top)"], ["XZ", "XZ (seen from the front)"], ["YZ", "YZ (seen from the right)"]] },
          { name: "offset", label: "Offset", type: "number", unit: "mm", value: 0, remember: false },
          { name: "body", label: "In", type: "select", remember: false, value: obj ? obj.name : bodies.length === 1 ? bodies[0][0] : "new",
            options: [...bodies, ["new", "A new Body"], ["none", "No Body"]] }],
        note: "For a sketch on a part, click one of its flat faces first.",
        args: (v) => ({ plane: v.plane, offset: v.offset, body: v.body }), done: () => {} } });
    }
    return list.length ? { name: "Sketching", commands: list } : null;
  }

  // ------------------------------------------------------------------ building the page's part
  const withKey = (title, key) => (key ? `${title} (${key})` : title);

  function build() {
    if (els.root) return;
    const button = (id, label, title, run, iconName) => h("button", { type: "button", class: "rbtn", "data-sk": id, title,
      onclick: () => { run(); if (S) els.canvas.focus({ preventScroll: true }); } }, icon(iconName || `sk-${id}`), h("span", { class: "rlabel", text: label }));
    const tool = (id) => button(id, TOOLS[id].label, withKey(TOOLS[id].title, TOOLS[id].key), () => soon(() => pick(id)));
    const group = (name, ...kids) => h("div", { class: "rgroup", role: "group", "aria-label": name }, ...kids);
    els.name = h("span", { class: "rc-what" });
    els.where = h("span", { class: "rc-caption sk-where" });
    els.finish = h("button", { type: "button", class: "btn primary", title: "Write the sketch to the model", text: "Finish", onclick: () => finish() });
    els.cancel = h("button", { type: "button", class: "btn", title: "Leave; the model stays as it was", text: "Cancel", onclick: () => cancel() });
    els.extrude = h("button", { type: "button", class: "btn rp-small", title: "Finish the sketch and extrude it", text: "Finish, extrude…", onclick: () => finish("extrude") });
    els.pocket = h("button", { type: "button", class: "btn rp-small", title: "Finish the sketch and cut its shape into the Body", text: "Finish, pocket…", onclick: () => finish("pocket") });
    els.bar = h("section", { id: "sketch-bar", class: "ribbon sk-bar", "aria-label": "Sketch editor", hidden: true },
      h("div", { class: "ribbon-context" }, icon("sketch"), h("span", { class: "rc-text" }, els.where, els.name)),
      h("div", { class: "ribbon-groups", role: "toolbar", "aria-label": "Sketch tools" },
        group("Draw", tool("select"), ...DRAWING.map(tool)),
        group("Change", ...CHANGING.map(tool),
          button("constr", "Construction", "Draw construction geometry: only to build on, not part of the outline. With curves selected: switch them (X)", () => soon(toggleConstruction)),
          button("delete", "Delete", "Delete what is selected (Delete)", () => soon(remove))),
        group("Undo", button("undo", "Undo", `Undo the last step in the sketch (${MAC ? "⌘Z" : "Ctrl+Z"})`, () => soon(() => travel("undo"))),
          button("redo", "Redo", `Redo (${MAC ? "⇧⌘Z" : "Ctrl+Y"})`, () => soon(() => travel("redo"))))),
      h("div", { class: "sk-end" }, h("div", {}, els.cancel, els.finish), h("div", {}, els.extrude, els.pocket)));
    document.getElementById("ribbon").after(els.bar);

    els.canvas = svg("svg", { class: "sk-canvas", tabindex: "0", role: "application",
      "aria-label": "Sketch. Arrow keys move the cursor, Space clicks, Enter ends, Escape goes back to Select." });
    els.layers = {};
    for (const name of ["grid", "model", "shapes", "marks", "dims", "draft"]) els.canvas.append(els.layers[name] = svg("g", { class: `sk-${name}` }));
    els.message = h("p", { class: "sk-message", role: "status" });
    els.place = h("span", { class: "sk-place muted small" });
    const small = (text, title, run) => h("button", { type: "button", class: "vbtn", text, title, "aria-label": title, onclick: () => { run(); els.canvas.focus({ preventScroll: true }); } });
    els.glyphs = small("Symbols", "Show or hide the constraints' symbols on the drawing", () => { S.glyphs = !S.glyphs; renderBar(); draw(); });
    const foot = h("div", { class: "sk-foot" }, els.message, els.place, els.glyphs, small("−", "Zoom out", () => zoom(1 / 1.4)), small("+", "Zoom in", () => zoom(1.4)), small("Fit", "Fit the sketch in the view (F)", fit));
    els.panel = h("aside", { class: "sk-panel", "aria-label": "Constraints" });
    els.field = h("div", { class: "sk-field" }, els.canvas);
    els.root = h("div", { id: "sketch-editor", class: "sk-root", hidden: true }, h("div", { class: "sk-main" }, els.field, els.panel), foot);
    const pane = document.getElementById("viewer-pane");
    els.under = [...pane.children];
    pane.append(els.root);

    const c = els.canvas;
    c.addEventListener("pointerdown", down);
    c.addEventListener("pointermove", move);
    c.addEventListener("pointerup", up);
    c.addEventListener("pointercancel", () => { if (S) { S.press = null; if (S.drag) dropDrag(true); draw(); } });
    c.addEventListener("pointerleave", () => { if (S && !S.press && !S.drag) { S.pointer = S.aim = S.hover = null; draw(); } });
    c.addEventListener("dblclick", doubleClick);
    c.addEventListener("contextmenu", (e) => e.preventDefault());
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      zoom(Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0015)), local(e));
    }, { passive: false });
    new ResizeObserver(() => { if (S) { const first = !S.size[0]; measureSize(); if (first) fit(); else draw(); } }).observe(els.field);
  }

  function renderBar() {
    const d = S.data;
    els.where.textContent = d.where ? `Sketch · ${d.where}` : "Sketch";
    els.where.title = els.where.textContent;
    els.name.textContent = els.name.title = d.label;
    for (const b of els.bar.querySelectorAll("[data-sk]")) {
      const id = b.dataset.sk;
      if (TOOLS[id]) b.setAttribute("aria-pressed", String(S.tool === id));
      if (id === "constr") b.setAttribute("aria-pressed", String(S.construction));
      const off = (id === "undo" && !d.can_undo) || (id === "redo" && !d.can_redo) || (id === "ref" && !(d.scene && d.scene.refs.length))
        || (id === "delete" && !S.sel.length && !S.picked.size);
      b.setAttribute("aria-disabled", String(!!off));
    }
    els.glyphs.setAttribute("aria-pressed", String(S.glyphs));
    for (const b of [els.finish, els.extrude, els.pocket]) b.disabled = S.busy && !S.drag && /^Writing/.test(els.message.textContent);
  }

  /** The line under the drawing: what happened, or (empty) what the tool wants next. */
  function say(text, kind = "") {
    const t = TOOLS[S.tool];
    const at = S.draft ? S.draft.pts.length : 0;
    els.message.textContent = text || t.hints[Math.min(at, t.hints.length - 1)];
    els.message.className = `sk-message${kind ? ` ${kind}` : ""}`;
  }

  // ------------------------------------------------------------------ the panel: state, constraints
  function renderPanel() {
    const st = S.data.status;
    const top = els.panel.scrollTop;
    const focused = els.panel.contains(document.activeElement) && document.activeElement.dataset.key;
    els.panel.textContent = "";
    const bad = new Set([...st.conflicting, ...st.redundant, ...st.malformed]);
    const state = h("div", { class: `sk-state ${!st.ok ? "bad" : st.fully ? "full" : "free"}`, role: "status" });
    if (!S.data.geometry.length) state.append(h("strong", { text: "Empty sketch" }), h("p", { class: "small", text: "Pick a tool and draw." }));
    else if (!st.ok) {
      state.append(h("strong", { text: bad.size ? "These constraints do not go together" : "The sketch cannot be solved" }),
        h("p", { class: "small", text: `${st.problem.charAt(0).toUpperCase()}${st.problem.slice(1)}.${bad.size ? " Remove one:" : " Undo the last step."}` }));
      const list = h("ul", { class: "sk-list" });
      for (const i of bad) if (S.data.constraints[i]) list.append(row(S.data.constraints[i], true));
      state.append(list);
    } else if (st.fully) state.append(h("strong", { text: "Fully constrained" }), h("p", { class: "small", text: "Every size and position is decided." }));
    else {
      state.append(h("strong", { text: "Not fully constrained" }));
      const list = h("ul", { class: "sk-free" });
      st.words.forEach((text, k) => {
        const li = h("li", { text });
        li.addEventListener("mouseenter", () => { S.mark = st.free[k]; draw(); });
        li.addEventListener("mouseleave", () => { S.mark = null; draw(); });
        list.append(li);
      });
      if (st.more) list.append(h("li", { class: "muted", text: `and ${st.more} more` }));
      if (!st.looked) list.append(h("li", { class: "muted", text: "The sketch is large: not everything was checked" }));
      state.append(list);
    }
    if (st.open_ends.length) {
      const n = st.open_ends.length;
      state.append(h("p", { class: "small sk-open", text: `The outline is open at ${n} ${n === 1 ? "point" : "points"} (marked). Extrude and Pocket need closed outlines.` }));
    }
    els.panel.append(state);

    const buttons = (types) => h("div", { class: "sk-rules" }, ...types.map((type) => {
      const made = M.choice(type, S.sel, find);
      const key = { Horizontal: "H", Vertical: "V" }[type];
      return h("button", { type: "button", class: "sk-rule", "data-rule": type, "data-key": `rule-${type}`, "aria-disabled": made.items ? null : "true",
        title: made.items ? withKey(M.LABELS[type], key) : `${withKey(M.LABELS[type], key)}. ${made.why}.`,
        onclick: () => soon(() => constrain(type)) }, icon(type), h("span", { text: type === "Distance" ? "Length" : M.LABELS[type].replace(" distance", "") }));
    }));
    els.panel.append(h("h3", { text: "Constrain the selection" }), buttons(RULES), h("h3", { text: "Dimensions" }), buttons(M.DIMENSIONS));

    const shown = S.data.constraints.filter((c) => !c.hidden);
    els.panel.append(h("h3", { text: `Constraints (${shown.length})` }));
    const list = h("ul", { class: "sk-list" });
    for (const c of [...shown.filter((x) => x.value !== undefined), ...shown.filter((x) => x.value === undefined)]) list.append(row(c, bad.has(c.i)));
    els.panel.append(shown.length ? list : h("p", { class: "muted small", text: "None yet. They are added as you draw, or with the buttons above." }));
    els.panel.scrollTop = top;
    if (focused) { const el = els.panel.querySelector(`[data-key="${focused}"]`); if (el) el.focus({ preventScroll: true }); }
  }

  /** A constraint in the list: what it says, its value, and how to change or remove it. */
  function row(c, bad) {
    const angle = c.type === "Angle";
    const li = h("li", { class: `sk-row${bad ? " bad" : ""}${S.picked.has(c.i) ? " on" : ""}`, "data-constraint": String(c.i) },
      icon(c.type), h("button", { type: "button", class: "sk-words", text: c.value === undefined ? c.text : c.text.replace(/ = .*$/, ""), title: c.expression ? `${c.text}. From the expression ${c.expression}` : c.text, "data-key": `words-${c.i}`,
        onclick: (e) => { pickConstraint(c.i, e.shiftKey || e.ctrlKey || e.metaKey); changedSelection(); } }));
    if (c.value !== undefined) {
      const fixed = c.expression || c.driving === false;
      const input = h("input", { type: "text", class: "sk-size", value: `${M.fmt(c.value, 3)}${angle ? "°" : ""}`, "aria-label": c.text, "data-key": `value-${c.i}`,
        readonly: fixed ? true : null, autocomplete: "off", spellcheck: "false", maxlength: "40",
        title: c.expression ? `From the expression ${c.expression}` : c.driving === false ? "Measured: it follows the drawing" : "Enter a new value (also 1/4 in)" });
      const was = input.value;
      let sent = was;  // (Enter is followed by a change event)
      const apply = () => {
        if (input.value.trim() === sent) return;
        const v = M.parseValue(input.value, angle);
        if (!Number.isFinite(v)) { input.value = was; say(angle ? "Enter an angle, such as 30" : "Enter a length, such as 12 or 1/4 in", "error"); return; }
        sent = input.value.trim();
        soon(() => step("value", { constraint: c.i, value: v }).then((ok) => { if (!ok) renderPanel(); }));
      };
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); apply(); } else if (e.key === "Escape") { input.value = was; els.canvas.focus(); }
      });
      input.addEventListener("focus", () => input.select());
      input.addEventListener("change", apply);
      li.append(input);
      if (!c.expression) {
        li.append(h("button", { type: "button", class: "icon-btn sk-drive", "data-key": `drive-${c.i}`, "aria-pressed": String(c.driving === false), text: "ref",
          title: c.driving === false ? "A reference: it only measures. Click to make it decide the size" : "Make it a reference that only measures",
          onclick: () => soon(() => step("driving", { constraint: c.i, driving: c.driving === false })) }));
      }
    }
    li.append(h("button", { type: "button", class: "icon-btn", text: "✕", title: "Remove this constraint", "aria-label": `Remove: ${c.text}`, "data-key": `remove-${c.i}`,
      onclick: () => soon(() => step("delete", { constraints: [c.i] })) }));
    li.addEventListener("mouseenter", () => { S.mark = { c: c.i }; draw(); });
    li.addEventListener("mouseleave", () => { S.mark = null; draw(); });
    return li;
  }

  // ------------------------------------------------------------------ the view
  const px = () => 1 / S.view.s;  // how many mm a pixel is
  const toScreen = (p) => [(p[0] - S.view.x) * S.view.s + S.size[0] / 2, S.size[1] / 2 - (p[1] - S.view.y) * S.view.s];
  const toSketch = (p) => [(p[0] - S.size[0] / 2) / S.view.s + S.view.x, (S.size[1] / 2 - p[1]) / S.view.s + S.view.y];
  const grid = () => M.gridStep(S.view.s);
  function local(e) {
    const r = els.canvas.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  }
  function measureSize() {
    const r = els.field.getBoundingClientRect();
    S.size = [r.width, r.height];
  }
  function zoom(factor, at = [S.size[0] / 2, S.size[1] / 2]) {
    const before = toSketch(at);
    S.view.s = Math.max(1e-3, Math.min(5000, S.view.s * factor));
    const after = toSketch(at);
    S.view.x += before[0] - after[0];
    S.view.y += before[1] - after[1];
    if (S.value) closeValue();
    draw();
  }
  function fit() {
    const scene = S.data.scene || { refs: [], lines: [] };
    const box = M.bounds(S.data.geometry, [...scene.refs.map((r) => r.p), ...scene.lines]) || [-50, -35, 50, 35];
    const [w, hh] = [Math.max(box[2] - box[0], 1e-3), Math.max(box[3] - box[1], 1e-3)];
    const s = Math.min(S.size[0] / w, S.size[1] / hh) * 0.72;
    S.view = { x: (box[0] + box[2]) / 2, y: (box[1] + box[3]) / 2, s: Math.max(1e-3, Math.min(200, s || 4)) };
    draw();
  }

  /** Geometry by its index: of the sketch, the model's edges in it, or an axis. */
  function find(i) {
    if (i >= 0) return S.data.geometry[i];
    if (i > -3) return M.AXES[-i - 1];
    return S.data.external[-i - 3];
  }
  const everything = () => S.data.geometry.concat(S.data.external);

  // ------------------------------------------------------------------ drawing
  function draw() {
    if (!frame) frame = requestAnimationFrame(() => { frame = 0; if (S && S.size[0]) paint(); });
  }
  const f1 = (x) => x.toFixed(2);
  const at = (p) => { const q = toScreen(p); return `${f1(q[0])} ${f1(q[1])}`; };
  const poly = (pts) => pts.map((p, k) => `${k ? "L" : "M"}${at(p)}`).join("");

  function pathOf(g) {
    const p = g.p;
    if (g.kind === "line") return poly([[p[0], p[1]], [p[2], p[3]]]);
    if (g.kind === "curve") return poly(p);
    if (g.kind === "axis") {
      const a = toSketch([-10, S.size[1] + 10]), b = toSketch([S.size[0] + 10, -10]);
      return g.i === -1 ? poly([[a[0], 0], [b[0], 0]]) : poly([[0, a[1]], [0, b[1]]]);
    }
    const r = f1(p[2] * S.view.s);
    if (g.kind === "circle") {
      return `M${at([p[0] - p[2], p[1]])}A${r} ${r} 0 1 0 ${at([p[0] + p[2], p[1]])}A${r} ${r} 0 1 0 ${at([p[0] - p[2], p[1]])}`;
    }
    if (g.kind === "arc") {
      const [s, e] = M.points(g);
      return `M${at(s.at)}A${r} ${r} 0 ${M.mod(p[4] - p[3], M.TAU) > Math.PI ? 1 : 0} 0 ${at(e.at)}`;
    }
    return "";
  }

  function paint() {
    const { grid: G, model, shapes, marks, dims, draft } = els.layers;
    for (const layer of Object.values(els.layers)) layer.textContent = "";
    S.boxes = [];
    paintGrid(G);
    const d = S.data;
    const scene = d.scene || { refs: [], lines: [], axes: ["", ""] };
    if (scene.lines.length) model.append(svg("path", { class: "behind", d: scene.lines.map(poly).join("") }));
    for (const r of scene.refs) model.append(svg("path", { class: `ref${S.hover && S.hover.ref === r ? " hover" : ""}`, d: poly(r.p) }));
    for (const g of d.external) model.append(svg("path", { class: cls(g, "external"), d: pathOf(g) }));

    const free = freePlaces();
    const bad = new Set();
    for (const i of [...d.status.conflicting, ...d.status.redundant, ...d.status.malformed]) for (const g of partsOf(d.constraints[i])) bad.add(g);
    const marked = new Set(S.mark && S.mark.c !== undefined ? partsOf(d.constraints[S.mark.c]) : S.mark ? [S.mark.g] : []);
    for (const i of S.picked) for (const g of partsOf(d.constraints[i])) marked.add(g);
    const dots = svg("g", { class: "dots" });
    for (const g of d.geometry) {
      const loose = !d.status.ok || !d.status.looked || isFree(g, free);
      if (g.kind !== "point") {
        shapes.append(svg("path", { d: pathOf(g), class: cls(g, `${g.x ? "constr " : ""}${loose ? "loose" : "fixed"}${bad.has(g.i) ? " bad" : ""}${marked.has(g.i) ? " marked" : ""}`) }));
      }
      for (const x of M.points(g)) {
        const q = toScreen(x.at);
        const chosen = S.sel.some((s) => s.g === g.i && s.pos === x.pos);
        const over = S.hover && S.hover.g === g.i && S.hover.pos === x.pos;
        dots.append(svg("circle", { cx: f1(q[0]), cy: f1(q[1]), r: chosen || over ? 4.5 : x.pos === 3 ? 2 : 3,
          class: `${x.pos === 3 ? "centre " : ""}${loose ? "loose" : "fixed"}${chosen ? " sel" : over ? " hover" : ""}` }));
      }
    }
    for (const i of [-1, -2]) {
      const g = find(i);
      const state = cls(g, "axis");
      if (state !== "axis") shapes.append(svg("path", { class: state, d: pathOf(g) }));
    }
    shapes.append(dots);
    const o = toScreen([0, 0]);
    shapes.append(svg("circle", { class: `origin${S.sel.some((s) => s.g === -1 && s.pos) ? " sel" : S.hover && S.hover.g === -1 && S.hover.pos ? " hover" : ""}`, cx: f1(o[0]), cy: f1(o[1]), r: 4 }));
    for (const p of d.status.open_ends) {
      const q = toScreen(p);
      marks.append(svg("circle", { class: "open", cx: f1(q[0]), cy: f1(q[1]), r: 7.5 }));
    }
    if (S.mark && S.mark.pos) {
      const p = M.pointOf(find(S.mark.g), S.mark.pos);
      if (p) { const q = toScreen(p); marks.append(svg("circle", { class: "free", cx: f1(q[0]), cy: f1(q[1]), r: 9 })); }
    }
    if (S.glyphs) paintGlyphs(marks);
    paintDimensions(dims);
    paintDraft(draft);
    els.canvas.setAttribute("data-tool", S.tool);
    els.canvas.classList.toggle("grab", !!(S.tool === "select" && S.hover && S.hover.g >= 0));
    const p = S.aim ? S.aim.at : S.pointer;
    els.place.textContent = `${p ? `${M.fmt(p[0])}, ${M.fmt(p[1])} mm · ` : ""}grid ${M.fmt(grid(), 4)} mm`;
  }

  function cls(g, more) {
    const chosen = S.sel.some((s) => s.g === g.i && !s.pos);
    const over = S.hover && S.hover.g === g.i && !S.hover.pos;
    return `${more}${chosen ? " sel" : ""}${over ? " hover" : ""}`;
  }
  const partsOf = (c) => (c ? [c.g[0], c.g[2], c.g[4]].filter((g) => g !== NOBODY) : []);

  /** Where the solver says something can still move; joined ends are told once, so places are compared. */
  function freePlaces() {
    const st = S.data.status;
    return { places: st.free.filter((x) => x.pos).map((x) => M.pointOf(find(x.g), x.pos)).filter(Boolean), sizes: new Set(st.free.filter((x) => !x.pos).map((x) => x.g)) };
  }
  function isFree(g, free) {
    return free.sizes.has(g.i) || M.points(g).some((x) => free.places.some((p) => M.dist(p, x.at) < 1e-3));
  }

  function paintGrid(layer) {
    const g = grid();
    const a = toSketch([0, S.size[1]]), b = toSketch([S.size[0], 0]);
    const lines = { minor: "", major: "" };
    for (const k of [0, 1]) {
      for (let n = Math.ceil(a[k] / g); n <= Math.floor(b[k] / g); n += 1) {
        const v = n * g;
        lines[n % 10 ? "minor" : "major"] += k ? poly([[a[0], v], [b[0], v]]) : poly([[v, a[1]], [v, b[1]]]);
      }
    }
    layer.append(svg("path", { class: "minor", d: lines.minor }), svg("path", { class: "major", d: lines.major }));
    const names = (S.data.scene && S.data.scene.axes) || ["", ""];
    for (const axis of M.AXES) layer.append(svg("path", { class: `axis${axis.i}`, d: pathOf(axis) }));
    const o = toScreen([0, 0]);
    const inside = (v, max) => Math.max(14, Math.min(max - 14, v));
    layer.append(svg("text", { class: "axis-name", x: S.size[0] - 16, y: inside(o[1], S.size[1]) - 6 }, names[0]),
      svg("text", { class: "axis-name", x: inside(o[0], S.size[0]) + 8, y: 16 }, names[1]));
  }

  /** A small symbol beside each curve or point that a constraint without a value is about. */
  function paintGlyphs(layer) {
    const count = new Map();
    for (const c of S.data.constraints) {
      if (c.value !== undefined || c.type === "Coincident" || c.hidden || !ICONS[c.type]) continue;
      const spots = [];
      const both = c.type === "Parallel" || c.type === "Equal" || ((c.type === "Perpendicular" || c.type === "Tangent") && !c.g[1]);
      for (const k of both ? [0, 2] : c.type === "Symmetric" ? [4] : [0]) {
        const g = find(c.g[k]);
        if (!g || g.kind === "axis" || c.g[k] === NOBODY) continue;
        const long = g.kind === "line" ? M.dist([g.p[0], g.p[1]], [g.p[2], g.p[3]]) : g.kind === "point" || g.kind === "curve" ? Infinity : 3 * g.p[2];
        if (long * S.view.s < 48) continue;  // too small for a symbol beside it: zoom in to see it
        if (c.g[k + 1]) spots.push([`p${c.g[k]}.${c.g[k + 1]}`, M.pointOf(g, c.g[k + 1]), [0.7, 0.7]]);
        else if (g.kind === "line") {
          const l = M.dist([g.p[0], g.p[1]], [g.p[2], g.p[3]]) || 1;
          spots.push([`c${c.g[k]}`, M.mid([g.p[0], g.p[1]], [g.p[2], g.p[3]]), [-(g.p[3] - g.p[1]) / l, (g.p[2] - g.p[0]) / l], [(g.p[2] - g.p[0]) / l, (g.p[3] - g.p[1]) / l]]);
        } else if (g.p.length === 5 || g.kind === "circle") {
          const a = g.kind === "arc" ? g.p[3] + M.mod(g.p[4] - g.p[3], M.TAU) * 0.6 : 2.4;
          spots.push([`c${c.g[k]}`, M.polar(g.p, g.p[2], a), [Math.cos(a), Math.sin(a)]]);
        }
      }
      for (const [key, p, n, along] of spots) {
        if (!p) continue;
        const k = count.get(key) || 0;
        count.set(key, k + 1);
        const q = toScreen(p);
        const u = along || [1, 0];
        const x = q[0] + n[0] * 13 + u[0] * 16 * k, y = q[1] - n[1] * 13 - u[1] * 16 * k;
        const on = S.picked.has(c.i) || (S.mark && S.mark.c === c.i);
        const mark = svg("g", { class: `glyph${on ? " sel" : ""}${isBad(c.i) ? " bad" : ""}`, transform: `translate(${f1(x - 7)} ${f1(y - 7)})`, "data-constraint": c.i },
          svg("rect", { width: 14, height: 14, rx: 3 }));
        const sign = svg("g", { transform: "translate(1.5 1.5) scale(0.69)" });
        sign.innerHTML = ICONS[c.type];  // constants above
        mark.append(sign);
        layer.append(mark);
        S.boxes.push({ c: c.i, x: x - 8, y: y - 8, w: 16, h: 16 });
      }
    }
  }
  const isBad = (i) => { const st = S.data.status; return st.conflicting.includes(i) || st.redundant.includes(i) || st.malformed.includes(i); };

  function paintDimensions(layer) {
    const taken = (d, text) => {  // further out while another dimension's value is there
      const [x, y] = toScreen(d.at);
      const w = text.length * 7 + 8;
      return S.boxes.some((b) => b.value && Math.abs(b.x + b.w / 2 - x) < (b.w + w) / 2 && Math.abs(b.y + 9 - y) < 18);
    };
    for (const c of S.data.constraints) {
      if (c.value === undefined || c.hidden) continue;
      const on = S.picked.has(c.i) || (S.mark && S.mark.c === c.i);
      const text = `${{ Radius: "R ", Diameter: "⌀ " }[c.type] || ""}${M.fmt(Math.abs(c.value))}${c.type === "Angle" ? "°" : ""}`;
      let d = M.dimension(c, find, px());
      for (let n = 1; d && n < 6 && taken(d, text); n += 1) d = M.dimension(c, find, px(), n);
      if (d) layer.append(dimension(d, c.driving === false ? `(${text})` : text, `dim${on ? " sel" : ""}${isBad(c.i) ? " bad" : ""}${c.driving === false || c.expression ? " ref" : ""}`, c.i));
    }
  }
  function dimension(d, text, klass, i) {
    const g = svg("g", { class: klass, "data-constraint": i });
    let path = d.lines.map((l) => poly(l)).join("");
    if (d.arc) path += pathOf({ kind: "arc", p: [d.arc.c[0], d.arc.c[1], d.arc.r, d.arc.from, d.arc.to] });
    for (const [p, u] of d.arrows) {
      const q = toScreen(p);
      const [ux, uy] = [u[0], -u[1]];
      path += `M${f1(q[0] - 8 * ux - 3 * uy)} ${f1(q[1] - 8 * uy + 3 * ux)}L${f1(q[0])} ${f1(q[1])}L${f1(q[0] - 8 * ux + 3 * uy)} ${f1(q[1] - 8 * uy - 3 * ux)}`;
    }
    const q = toScreen(d.at);
    const w = text.length * 7 + 8;
    g.append(svg("path", { d: path }), svg("rect", { x: f1(q[0] - w / 2), y: f1(q[1] - 9), width: w, height: 18, rx: 3 }), svg("text", { x: f1(q[0]), y: f1(q[1] + 4) }, text));
    if (i !== undefined) S.boxes.push({ c: i, x: q[0] - w / 2, y: q[1] - 9, w, h: 18, value: true });
    return g;
  }

  function paintDraft(layer) {
    const s = S.aim;
    if (S.press && S.press.box) {
      const [a, b] = [toScreen(S.press.box[0]), toScreen(S.press.box[1])];
      layer.append(svg("rect", { class: `box${b[0] < a[0] ? " touch" : ""}`, x: f1(Math.min(a[0], b[0])), y: f1(Math.min(a[1], b[1])), width: f1(Math.abs(b[0] - a[0])), height: f1(Math.abs(b[1] - a[1])) }));
    }
    if (S.draft && s) {
      const made = plan(s);
      if (made) {
        for (const g of made.shapes) layer.append(svg("path", { class: `new${S.construction ? " constr" : ""}`, d: pathOf(g) }));
        if (made.text && !S.value) {
          const q = toScreen(s.at);
          layer.append(svg("text", { class: "size", x: f1(q[0] + 14), y: f1(q[1] + 24) }, made.text));
        }
      }
    }
    if (S.draft) for (const p of S.draft.pts) { const q = toScreen(p.at); layer.append(svg("circle", { class: "put", cx: f1(q[0]), cy: f1(q[1]), r: 3.5 })); }
    if (s && (isDrawing() || (S.drag && S.drag.pos))) {
      const q = toScreen(s.at);
      layer.append(s.kind === "mid" ? svg("path", { class: "snap", d: `M${f1(q[0] - 6)} ${f1(q[1] + 5)}h12l-6 -11z` })
        : s.kind === "curve" ? svg("path", { class: "snap", d: `M${f1(q[0] - 5)} ${f1(q[1] - 5)}l10 10m0 -10l-10 10` })
          : s.kind && s.kind !== "grid" ? svg("rect", { class: "snap", x: f1(q[0] - 6), y: f1(q[1] - 6), width: 12, height: 12 })
            : svg("path", { class: "cross", d: `M${f1(q[0] - 7)} ${f1(q[1])}h14M${f1(q[0])} ${f1(q[1] - 7)}v14` }));
      const note = s.rule ? M.LABELS[s.rule] : { mid: "Midpoint", "edge-point": "Corner of the part" }[s.kind] || "";
      if (note) layer.append(svg("text", { class: "note", x: f1(q[0] + 14), y: f1(q[1] - 10) }, note));
    } else if (S.keyboard && S.pointer) {
      const q = toScreen(S.pointer);
      layer.append(svg("path", { class: "cross", d: `M${f1(q[0] - 7)} ${f1(q[1])}h14M${f1(q[0])} ${f1(q[1] - 7)}v14` }));
    }
  }

  // ------------------------------------------------------------------ drawing tools
  const isDrawing = () => DRAWING.includes(S.tool);

  function pick(tool) {
    if (tool === "ref" && !S.data.scene.refs.length) { say("Only a sketch on a face has edges to use", "error"); return; }
    closeValue();
    S.tool = tool;
    S.draft = S.hover = null;
    if (tool !== "select" && tool !== "dim") { S.sel = []; S.picked.clear(); renderPanel(); }
    if (tool === "dim") {  // a selection that can be measured is measured right away
      const type = S.sel.length && M.smartDimension(S.sel, find);
      if (type) { S.tool = "select"; constrain(type); } else S.sel = [];
    }
    aimAt();
    renderBar();
    say("");
    draw();
  }

  /** Where the next click goes: the pointer, snapped. */
  function aimAt() {
    S.aim = null;
    if (!S.pointer || !isDrawing()) return;
    const q = S.pointer;
    const g = grid();
    const refs = (S.data.scene && S.data.scene.refs) || [];
    const passive = refs.flatMap((r) => [r.p[0], r.p[r.p.length - 1]]);
    let s = M.snap(everything(), q, { tol: SNAP_PX * px(), grid: g, passive, off: S.free });
    const d = S.draft;
    const from = d && d.pts[0];
    if (from && !S.free && d.pts.length === 1 && (S.tool === "line" || S.tool === "slot" || (S.tool === "chain" && !d.arc))) {
      const start_ = from.bind && from.bind.on === "point" && from.bind.g !== -1 && S.tool !== "slot" ? { g: find(from.bind.g), pos: from.bind.pos } : null;
      const len = M.dist(q, from.at);
      const tol = Math.min(12, Math.max(3, (Math.atan2(6 * px(), len) * 180) / Math.PI));
      let r = M.straighten(from.at, s.kind === "grid" ? { ...s, at: q } : s, { start: start_, list: everything(), tol });
      if (s.kind === "grid") {
        const [dx, dy] = [r.at[0] - from.at[0], r.at[1] - from.at[1]];
        if (r.rule && Math.abs(dy) < 1e-6) r.at = [Math.round(r.at[0] / g) * g, from.at[1]];
        else if (r.rule && Math.abs(dx) < 1e-6) r.at = [from.at[0], Math.round(r.at[1] / g) * g];
        else if (r.rule) {
          const k = round(Math.hypot(dx, dy)) / Math.hypot(dx, dy);
          r.at = [from.at[0] + dx * k, from.at[1] + dy * k];
        } else r = M.straighten(from.at, { ...s, kind: "point" }, { start: start_, list: everything() });
      }
      if (M.dist(r.at, from.at) > 1e-9) s = { ...s, at: r.at, rule: r.rule };
    }
    S.aim = s;
  }

  const line = (a, b) => ({ kind: "line", p: [a[0], a[1], b[0], b[1]] });
  const size = (x) => `${M.fmt(x)} mm`;

  /** What the draft makes when the next click is at `s` (and `typed` was entered):
   *  {shapes: to preview, text, items, auto, constraints, done: this click finishes it}; null: nothing. */
  function plan(s, typed) {
    const d = S.draft;
    const [a, b] = d.pts;
    const n = S.data.geometry.length;
    const x = S.construction || undefined;
    const auto = (bind, g, pos) => [M.constraint(bind, g, pos)].filter(Boolean);
    let to = s.at;
    let bind = s.bind;
    const out = { shapes: [], items: [], auto: [], constraints: [], text: "", done: true };
    const len = M.dist(a.at, to);
    const along = len > 1e-9 ? [(to[0] - a.at[0]) / len, (to[1] - a.at[1]) / len] : [1, 0];
    switch (S.tool) {
      case "line": case "chain": {
        if (len < 1e-6) return null;
        const prev = a.bind && a.bind.on === "point" && a.bind.g !== -1 ? find(a.bind.g) : null;
        if (S.tool === "chain" && d.arc && prev) {
          const via = M.tangentVia(a.at, to, M.leaving(prev, a.bind.pos) || [1, 0]);
          const arc = via && M.arcThrough(a.at, to, via);
          if (arc) {
            out.end = arc.swapped ? 1 : 2;
            out.items = [{ type: "arc", center: arc.center, radius: arc.radius, start_angle: arc.start_angle, end_angle: arc.end_angle, construction: x }];
            out.shapes = [arcShape(arc)];
            out.auto = [...auto(a.bind, n, 3 - out.end), ...auto(bind, n, out.end), { type: "Tangent", args: [a.bind.g, a.bind.pos, n, 3 - out.end] }];
            if (typed) out.constraints = [{ type: "Radius", args: [n, typed[0]] }];
            out.text = `R ${size(arc.radius)}`;
            return out;
          }
        }
        if (typed) { to = [a.at[0] + along[0] * typed[0], a.at[1] + along[1] * typed[0]]; bind = null; out.constraints = [{ type: "Distance", args: [n, typed[0]] }]; }
        out.end = 2;
        out.items = [{ type: "line", start: a.at, end: to, construction: x }];
        out.shapes = [line(a.at, to)];
        out.auto = [...auto(a.bind, n, 1), ...auto(bind, n, 2)];
        if (s.rule === "Horizontal" || s.rule === "Vertical") out.auto.push({ type: s.rule, args: [n] });
        else if (s.rule) out.auto.push({ type: s.rule, args: [a.bind.g, a.bind.pos, n, 1] });
        out.text = `${size(M.dist(a.at, to))} · ${M.fmt(M.mod((Math.atan2(along[1], along[0]) * 180) / Math.PI, 360), 1)}°`;
        return out;
      }
      case "rect": case "crect": {
        const centre = S.tool === "crect";
        const sign = [to[0] < a.at[0] ? -1 : 1, to[1] < a.at[1] ? -1 : 1];
        if (typed) { to = [a.at[0] + (sign[0] * typed[0]) / (centre ? 2 : 1), a.at[1] + (sign[1] * typed[1]) / (centre ? 2 : 1)]; bind = null; }
        const r = M.rectangle(centre ? [2 * a.at[0] - to[0], 2 * a.at[1] - to[1]] : a.at, to);
        if (r.width < 1e-6 || r.height < 1e-6) { out.shapes = [line(a.at, to)]; out.items = null; return out; }
        out.items = [{ ...r, construction: x }];
        const [x0, y0, x1, y1] = [r.corner[0], r.corner[1], r.corner[0] + r.width, r.corner[1] + r.height];
        out.shapes = [[x0, y0, x1, y0], [x1, y0, x1, y1], [x1, y1, x0, y1], [x0, y1, x0, y0]].map((p) => ({ kind: "line", p }));
        if (centre) {
          const on = a.bind && a.bind.on === "point" ? [a.bind.g, a.bind.pos] : [n + 4, 1];
          if (on[0] === n + 4) out.items.push({ type: "point", center: a.at, construction: true });
          out.auto = [{ type: "Symmetric", args: [n, 1, n + 2, 1, ...on] }, ...(on[0] === n + 4 ? auto(a.bind, n + 4, 1) : [])];
        } else out.auto = auto(a.bind, n + M.cornerLine(r, a.at), 1);
        out.auto.push(...auto(bind, n + M.cornerLine(r, to), 1));
        if (typed) out.constraints = [{ type: "Distance", args: [n, typed[0]] }, { type: "Distance", args: [n + 1, typed[1]] }];
        out.text = `${M.fmt(r.width)} × ${size(r.height)}`;
        return out;
      }
      case "circle": {
        const r = typed ? typed[0] / 2 : s.kind === "grid" ? round(M.dist(a.at, S.pointer || to)) : len;
        if (r < 1e-6) return null;
        out.items = [{ type: "circle", center: a.at, radius: r, construction: x }];
        out.shapes = [{ kind: "circle", p: [a.at[0], a.at[1], r] }];
        out.auto = auto(a.bind, n, 3);
        if (!typed && bind && bind.on === "point") out.auto.push({ type: "PointOnObject", args: [bind.g, bind.pos, n] });
        if (typed) out.constraints = [{ type: "Diameter", args: [n, typed[0]] }];
        out.text = `⌀ ${size(2 * r)}`;
        return out;
      }
      case "arc": {
        if (!b) { out.done = false; out.shapes = [line(a.at, to)]; out.text = size(len); return len < 1e-6 ? null : out; }
        const arc = M.arcThrough(a.at, b.at, S.pointer || to);
        if (!arc) { out.items = null; out.shapes = [line(a.at, b.at)]; return out; }
        out.items = [{ type: "arc", center: arc.center, radius: arc.radius, start_angle: arc.start_angle, end_angle: arc.end_angle, construction: x }];
        out.shapes = [arcShape(arc)];
        out.auto = [...auto(a.bind, n, arc.swapped ? 2 : 1), ...auto(b.bind, n, arc.swapped ? 1 : 2)];
        if (typed) out.constraints = [{ type: "Radius", args: [n, typed[0]] }];
        out.text = `R ${size(arc.radius)}`;
        return out;
      }
      case "carc": {
        if (!b) {
          if (typed) { to = [a.at[0] + along[0] * typed[0], a.at[1] + along[1] * typed[0]]; bind = null; }
          out.done = false;
          out.point = { at: to, bind, typed };
          out.shapes = [line(a.at, to)];
          out.text = `R ${size(M.dist(a.at, to))}`;
          return len < 1e-6 ? null : out;
        }
        const r = M.dist(a.at, b.at);
        const t0 = Math.atan2(b.at[1] - a.at[1], b.at[0] - a.at[0]);
        const t1 = Math.atan2(to[1] - a.at[1], to[0] - a.at[0]);
        if (len < 1e-6 || Math.abs(Math.sin((t1 - t0) / 2)) < 1e-4) return null;
        const back = (d.turn || 0) < 0;
        const arc = { center: a.at, radius: r, start_angle: ((back ? t1 : t0) * 180) / Math.PI, end_angle: ((back ? t0 : t1) * 180) / Math.PI };
        out.items = [{ type: "arc", ...arc, construction: x }];
        out.shapes = [arcShape(arc), line(a.at, b.at)];
        out.auto = [...auto(a.bind, n, 3), ...auto(b.bind, n, back ? 2 : 1)];
        if (b.typed) out.constraints = [{ type: "Radius", args: [n, b.typed[0]] }];
        out.text = `R ${size(r)} · ${M.fmt(M.mod(arc.end_angle - arc.start_angle, 360), 1)}°`;
        return out;
      }
      case "slot": {
        if (!b) {
          if (typed) { to = [a.at[0] + along[0] * typed[0], a.at[1] + along[1] * typed[0]]; bind = null; }
          out.done = false;
          out.point = { at: to, bind, rule: s.rule, typed };
          out.shapes = [line(a.at, to)];
          out.text = size(M.dist(a.at, to));
          return len < 1e-6 ? null : out;
        }
        const q = S.pointer || to;
        const r = typed ? typed[0] / 2 : S.free ? M.dist(M.closest(line(a.at, b.at), q), q) : round(M.dist(M.closest(line(a.at, b.at), q), q));
        if (r < 1e-6) return null;
        out.items = [{ type: "slot", center: a.at, center2: b.at, radius: r, construction: x }];
        const t = Math.atan2(b.at[1] - a.at[1], b.at[0] - a.at[0]);
        const o = [-Math.sin(t) * r, Math.cos(t) * r];
        const side = (k) => line([a.at[0] + k * o[0], a.at[1] + k * o[1]], [b.at[0] + k * o[0], b.at[1] + k * o[1]]);
        out.shapes = [side(1), side(-1), { kind: "arc", p: [...a.at, r, t + Math.PI / 2, t - Math.PI / 2] }, { kind: "arc", p: [...b.at, r, t - Math.PI / 2, t + Math.PI / 2] }];
        out.auto = [...auto(a.bind, n, 3), ...auto(b.bind, n + 1, 3)];
        if (b.rule === "Horizontal" || b.rule === "Vertical") out.auto.push({ type: b.rule, args: [n + 2] });
        if (b.typed) out.constraints.push({ type: "Distance", args: [n, 3, n + 1, 3, b.typed[0]] });
        if (typed) out.constraints.push({ type: "Distance", args: [n + 2, 1, n + 3, typed[0]] });
        out.text = `${size(2 * r)} wide`;
        return out;
      }
      default: return null;
    }
  }
  const round = (x) => Math.max(1, Math.round(x / grid())) * grid();
  const arcShape = (arc) => ({ kind: "arc", p: [...arc.center, arc.radius, (arc.start_angle * Math.PI) / 180, (arc.end_angle * Math.PI) / 180] });

  /** A click with a drawing tool at the snapped place `s`. */
  async function put(s, typed) {
    if (!s) return false;
    if (S.tool === "point") {
      return step("add", { geometry: [{ type: "point", center: s.at, construction: S.construction || undefined }], auto: [M.constraint(s.bind, S.data.geometry.length, 1)].filter(Boolean) });
    }
    const d = S.draft;
    if (!d) {
      S.draft = { pts: [s], turn: 0 };
      say("");
      draw();
      return true;
    }
    const made = plan(s, typed);
    if (!made || (made.done && !made.items)) return false;
    if (!made.done) {
      d.pts.push(made.point || s);
      d.turn = 0;
      say("");
      draw();
      return true;
    }
    const n = S.data.geometry.length;
    const closes = S.tool === "chain" && d.first && s.bind && s.bind.on === "point" && s.bind.g === d.first[0] && s.bind.pos === d.first[1] && !typed;
    if (!(await step("add", { geometry: made.items, auto: made.auto, constraints: made.constraints }))) { if (S) { aimAt(); draw(); } return false; }
    if (S.tool === "chain" && !closes) {
      const g = find(n);
      S.draft = { pts: [{ at: M.pointOf(g, made.end), kind: "point", bind: { on: "point", g: n, pos: made.end } }], first: d.first || [n, 3 - made.end], turn: 0 };
    } else S.draft = null;
    aimAt();
    say("");
    draw();
    return true;
  }

  function endDraft() {
    if (!S.draft) return false;
    S.draft = null;
    say("");
    draw();
    return true;
  }

  // ------------------------------------------------------------------ pointer
  function under(q) {
    const near = (px_) => M.hit(everything(), q, px_ * px());
    const first = near(7);
    if (first && first.pos && S.tool !== "trim") return first;
    const [x, y] = toScreen(q);
    const on = near(4);  // (a symbol sits close to its line)
    if (on && S.tool === "select") return on;
    if (S.tool === "select") {
      const box = [...S.boxes].reverse().find((b) => x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h);
      if (box) return { c: box.c, value: box.value };
    }
    if (S.tool === "trim") {
      const on = M.hit(S.data.geometry.filter((g) => g.kind !== "point").map((g) => ({ ...g, p: g.p })), q, 7 * px(), false);
      if (on && on.pos) {  // near an end: the curve itself
        const d = S.data.geometry.filter((g) => g.kind !== "point").map((g) => [M.dist(M.closest(g, q), q), g.i]).sort((m, n) => m[0] - n[0])[0];
        return d && d[0] <= 7 * px() ? { g: d[1], pos: 0 } : null;
      }
      return on;
    }
    if (S.tool === "ref") {
      const at_ = S.data.scene.refs.map((r) => [M.dist(M.closest({ kind: "curve", p: r.p }, q), q), r]).sort((m, n) => m[0] - n[0])[0];
      return at_ && at_[0] <= 8 * px() ? { ref: at_[1] } : null;
    }
    return first;
  }

  function down(e) {
    if (!S) return;
    els.canvas.focus({ preventScroll: true });
    S.keyboard = false;
    if (S.value) closeValue(true);
    const at_ = local(e);
    S.press = { at: at_, button: e.button, view: { ...S.view }, moved: false, hit: null, shift: e.shiftKey || e.ctrlKey || e.metaKey };
    els.canvas.setPointerCapture(e.pointerId);
    if (e.button !== 0) return;
    follow(e);
    const press = S.press;
    press.start = S.pointer;
    if (isDrawing()) {
      press.placed = true;
      soon(() => { S.pointer = press.start; aimAt(); put(S.aim); });
    } else if (S.tool === "select" && !S.busy) press.hit = under(S.pointer);
  }

  function follow(e) {
    S.pointer = toSketch(local(e));
    S.free = e.shiftKey && (isDrawing() || !!S.drag);
  }

  function move(e) {
    if (!S) return;
    const p = S.press;
    const at_ = local(e);
    const before = S.pointer;
    S.keyboard = false;
    if (p && !p.moved && Math.hypot(at_[0] - p.at[0], at_[1] - p.at[1]) > 4) p.moved = true;
    if (p && p.button !== 0) {  // pan with the right or middle button
      if (p.moved) { S.view.x = p.view.x - (at_[0] - p.at[0]) / S.view.s; S.view.y = p.view.y + (at_[1] - p.at[1]) / S.view.s; draw(); }
      return;
    }
    follow(e);
    if (S.drag) { pull(); draw(); return; }
    if (p && p.moved && S.tool === "select") {
      if (p.hit && p.hit.g >= 0) { startDrag(p.hit, p.start); pull(); return; }
      if (!p.hit || p.hit.g !== undefined) p.box = [p.start, S.pointer];
      draw();
      return;
    }
    if (S.draft && S.tool === "carc" && S.draft.pts.length === 2 && before) {  // which way round the pointer went
      const c = S.draft.pts[0].at;
      const angle = (q) => Math.atan2(q[1] - c[1], q[0] - c[0]);
      S.draft.turn += M.mod(angle(S.pointer) - angle(before) + Math.PI, M.TAU) - Math.PI;
    }
    aimAt();
    if (!isDrawing() && !S.busy) S.hover = under(S.pointer);
    draw();
  }

  function up(e) {
    if (!S) return;
    const p = S.press;
    S.press = null;
    if (!p) return;
    if (p.button === 2 && !p.moved) { soon(() => { if (!endDraft()) pick("select"); }); return; }
    if (p.button !== 0) return;
    follow(e);
    if (S.drag) { S.drag.over = true; pump(); return; }
    if (p.placed) {  // press, drag and let go draws too: the second point is where it is let go
      const two = { line: 1, rect: 1, crect: 1, circle: 1, slot: 1, chain: 1 }[S.tool];
      const q = S.pointer;
      if (p.moved && two && Math.hypot(...local(e).map((v, k) => v - p.at[k])) > 12) {
        soon(() => { if (S.draft && S.draft.pts.length === 1) { S.pointer = q; aimAt(); put(S.aim); } });
      }
      return;
    }
    if (p.box) {
      const ids = M.inBox(S.data.geometry, p.box[0], p.box[1], toScreen(p.box[1])[0] < toScreen(p.box[0])[0]);
      const add = ids.map((g) => ({ g, pos: 0 }));
      S.sel = p.shift ? S.sel.filter((x) => !(x.pos === 0 && ids.includes(x.g))).concat(add) : add;
      if (!p.shift) S.picked.clear();
      changedSelection();
      return;
    }
    const q = S.pointer;
    soon(() => { S.pointer = q; click(p.shift); });
  }

  /** A click with Select, Trim, Dimension or Use edge. */
  function click(more) {
    const it = under(S.pointer);
    if (S.tool === "trim") {
      if (it) step("trim", { geometry: it.g, point: S.pointer }).then(() => { if (S) { S.sel = []; S.picked.clear(); changedSelection(true); } });
      return;
    }
    if (S.tool === "ref") {
      if (it) step("reference", { object: it.ref.object, edge: it.ref.edge });
      else say("Click one of the face's grey edges", "error");
      return;
    }
    if (S.tool === "dim") { measure(it); return; }
    if (it && it.c !== undefined) pickConstraint(it.c, more);
    else if (!it) { if (!more) { S.sel = []; S.picked.clear(); } } else {
      const k = S.sel.findIndex((x) => x.g === it.g && x.pos === it.pos);
      if (more) { if (k >= 0) S.sel.splice(k, 1); else S.sel.push(it); } else { S.sel = [it]; S.picked.clear(); }
    }
    changedSelection();
  }

  function pickConstraint(i, more) {
    if (more) { if (!S.picked.delete(i)) S.picked.add(i); } else { S.sel = []; S.picked = new Set([i]); }
  }

  function changedSelection(quiet) {
    renderBar();
    renderPanel();
    if (!quiet) say("");
    draw();
  }

  /** The Dimension tool: one thing, then a second one or an empty spot. */
  function measure(it) {
    if (it && it.c !== undefined) return;
    const same = it && S.sel.some((x) => x.g === it.g && x.pos === it.pos);
    if (it && !same) {
      const both = S.sel.concat([it]);
      const type = M.smartDimension(both, find);
      if (both.length === 1 && !(type && /Radius|Diameter/.test(type))) { S.sel = both; S.draft = null; draw(); els.message.textContent = TOOLS.dim.hints[1]; renderPanel(); return; }
      if (type) { S.sel = both; constrain(type); return; }
      S.sel = [it];
      changedSelection(true);
      say("There is no distance or angle between these two", "error");
      return;
    }
    const type = S.sel.length && M.smartDimension(S.sel, find);
    if (type) constrain(type);
    else { S.sel = []; changedSelection(); }
  }

  function doubleClick(e) {
    if (!S || S.tool !== "select") { if (S && S.tool === "chain") soon(() => endDraft()); return; }
    S.pointer = toSketch(local(e));
    const it = under(S.pointer);
    if (it && it.c !== undefined && it.value) editValue(it.c);
  }

  // ------------------------------------------------------------------ dragging
  // One request at a time, always for the newest position: a slow answer never leaves a queue behind.
  function startDrag(it, from) {
    const g = find(it.g);
    const spot = it.pos ? M.pointOf(g, it.pos) : null;
    const joined = spot ? everything().filter((o) => M.points(o).some((x) => M.dist(x.at, spot) < 1e-6)).map((o) => o.i) : [];
    S.drag = { g: it.g, pos: it.pos, from, joined, want: false, flying: false, over: false, begin: JSON.stringify(S.data.geometry), snap: null };
    S.press.hit = null;
    if (!S.sel.some((x) => x.g === it.g && x.pos === it.pos)) { S.sel = [it]; S.picked.clear(); changedSelection(); }
    S.hover = null;
  }

  function pull() {
    const d = S.drag;
    d.want = true;
    let to = S.pointer;
    d.snap = null;
    if (d.pos) {
      d.snap = M.snap(everything(), to, { tol: SNAP_PX * px(), grid: grid(), off: S.free, skip: (g, pos) => d.joined.includes(g) && (!pos || g === d.g || M.dist(M.pointOf(find(g), pos), M.pointOf(find(d.g), d.pos)) < 1e-6) });
      to = d.snap.at;
      S.aim = d.snap;
    }
    d.to = to;
    pump();
  }

  async function pump() {
    const mine = S;
    const d = S.drag;
    if (d.flying) return;
    if (!d.want) { if (d.over) dropDrag(false); return; }
    d.want = false;
    d.flying = true;
    try {
      const data = await call({ action: "drag", rev: S.data.rev, geometry: d.g, pos: d.pos, from: d.from, to: d.to });
      if (S !== mine || S.drag !== d) return;
      S.data.geometry = data.geometry;
      draw();
    } catch (err) {
      if (S !== mine || S.drag !== d) return;
      S.drag = null;
      S.aim = null;
      await failed(err);
      return;
    } finally {
      d.flying = false;
    }
    if (S.drag === d && (d.want || d.over)) pump();
  }

  async function dropDrag(undone) {
    const d = S.drag;
    S.drag = null;
    S.aim = null;
    const same = JSON.stringify(S.data.geometry) === d.begin;
    const auto = d.snap && d.snap.bind && !same ? [M.constraint(d.snap.bind, d.g, d.pos)] : [];
    const ok = await step("drop", undone || same ? { cancel: true } : { auto });
    if (ok && S && same && !undone) say("The constraints hold this in place: change a dimension or remove a constraint to move it");
  }

  // ------------------------------------------------------------------ constraints and values
  async function constrain(type) {
    const made = M.choice(type, S.sel, find);
    if (!made.items) { say(`${M.LABELS[type]}: ${made.why.charAt(0).toLowerCase()}${made.why.slice(1)}`, "error"); return; }
    const items = made.items.map((x) => ({ type: x.type, args: x.args }));
    const after = (ok) => { if (ok && S) { S.sel = []; if (S.tool === "dim") S.draft = null; changedSelection(true); } return ok; };
    if (M.DIMENSIONS.includes(type) && items.length === 1) {
      const it = items[0];
      const value = it.args[it.args.length - 1];
      const ids = it.args.slice(0, -1);
      const shape = M.dimension({ type, g: asParts(type, ids), value }, find, px());
      askValue({ label: M.LABELS[type], value, angle: type === "Angle", at: shape ? toScreen(shape.at) : toScreen(S.pointer || [0, 0]),
        apply: (v) => step("constrain", { constraints: [{ type, args: [...ids, v] }] }).then(after) });
      return;
    }
    after(await step("constrain", { constraints: items }));
  }
  /** Constraint arguments as the server lists them: first, its point, second, its point. */
  function asParts(type, ids) {
    const full = ids.length === 1 ? [ids[0], 0, NOBODY, 0] : ids.length === 2 && type === "Angle" ? [ids[0], 0, ids[1], 0] : ids.length === 3 ? [ids[0], ids[1], ids[2], 0] : ids.slice(0, 4);
    return [...full, NOBODY, 0];
  }

  function editValue(i) {
    const c = S.data.constraints[i];
    if (c.expression) { say(`This value comes from the expression ${c.expression}; change it in the Properties panel`, "error"); return; }
    if (c.driving === false) { say("This is a reference: it only measures. Make it decide the size in the list first", "error"); return; }
    const box = S.boxes.find((b) => b.c === i && b.value);
    askValue({ label: M.LABELS[c.type], value: c.value, angle: c.type === "Angle", at: box ? [box.x + box.w / 2, box.y + 9] : [S.size[0] / 2, S.size[1] / 2],
      apply: (v) => step("value", { constraint: i, value: v }) });
  }

  /** A small box over the drawing for a value. Enter (or a click elsewhere) applies it, Esc closes it. */
  function askValue({ label, value, angle, at: place, apply, text, parse }) {
    closeValue();
    const input = h("input", { type: "text", value: text !== undefined ? text : M.fmt(value, 3), "aria-label": label, autocomplete: "off", spellcheck: "false", maxlength: "40" });
    const error = h("p", { class: "error small", role: "alert", hidden: true });
    const el = h("div", { class: "sk-value" }, h("label", {}, h("span", { class: "muted small", text: label }), input, h("span", { class: "muted small", text: angle ? "°" : "mm" })), error);
    el.style.left = `${Math.max(4, Math.min(S.size[0] - 190, place[0] - 90))}px`;
    el.style.top = `${Math.max(4, Math.min(S.size[1] - 44, place[1] - 18))}px`;
    const mine = S.value = { el, go: null };
    mine.go = async () => {
      const v = parse ? parse(input.value) : M.parseValue(input.value, angle);
      if (v === null || (typeof v === "number" && !Number.isFinite(v))) {
        error.textContent = parse ? "Enter it like 40 x 20" : angle ? "Enter an angle, such as 30" : "Enter a length, such as 12 or 1/4 in";
        error.hidden = false;
        return;
      }
      if (S.value === mine) { S.value = null; el.remove(); }
      els.canvas.focus({ preventScroll: true });
      await apply(v);
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); soon(mine.go); } else if (e.key === "Escape") { e.preventDefault(); closeValue(); els.canvas.focus({ preventScroll: true }); }
    });
    els.field.append(el);
    input.focus({ preventScroll: true });
    if (text === undefined) input.select(); else input.setSelectionRange(text.length, text.length);
  }
  function closeValue(apply) {
    const v = S && S.value;
    if (!v) return;
    if (apply) v.go();
    if (S.value === v) { S.value = null; v.el.remove(); }
  }

  /** Typing a number while drawing gives the size of what is being drawn. */
  function typeSize(first) {
    const label = S.draft && (TOOLS[S.tool].typed || [])[S.draft.pts.length];
    if (!label || !S.aim) return false;
    const two = label === "Width x height";
    const aim = S.aim;
    askValue({ label: S.tool === "chain" && S.draft.arc ? "Radius" : label, text: first, at: toScreen(aim.at).map((v, k) => v + (k ? 40 : 0)),
      parse: two ? (t) => { const v = t.split(/[x×*;]/).map((p) => M.parseValue(p)); return v.length === 2 && v.every((n) => n > 0) ? v : null; } : (t) => { const v = M.parseValue(t); return v > 0 ? [v] : NaN; },
      apply: (v) => put(aim, v) });
    return true;
  }

  // ------------------------------------------------------------------ other steps
  function toggleConstruction() {
    const ids = S.sel.filter((x) => !x.pos && x.g >= 0).map((x) => x.g);
    if (!ids.length) { S.construction = !S.construction; renderBar(); draw(); return; }
    step("construction", { geometry: ids, on: !ids.every((g) => find(g).x) });
  }

  async function remove() {
    const geometry = S.sel.filter((x) => (!x.pos || find(x.g).kind === "point") && (x.g >= 0 || x.g < -2)).map((x) => x.g);
    const constraints = [...S.picked];
    if (!geometry.length && !constraints.length) {
      say(S.sel.length ? "A point goes with its curve: select the curve to delete it" : "Select what to delete first", "error");
      return;
    }
    if (await step("delete", { geometry, constraints })) { S.sel = []; S.picked.clear(); changedSelection(); }
  }

  async function travel(op) {
    if (op === "undo" && endDraft()) return;  // first the line that is being drawn
    if (!(op === "undo" ? S.data.can_undo : S.data.can_redo)) { say(`Nothing to ${op}`); return; }
    S.draft = null;
    if (await step(op)) { S.sel = []; S.picked.clear(); changedSelection(); }
  }

  // ------------------------------------------------------------------ keyboard
  /** While a sketch is open its keys come first: the page's Undo would change the model instead. */
  function key(e) {
    if (!S || e.isComposing || els.root.offsetParent === null || document.querySelector("dialog[open]")) return;
    const t = e.target;
    const field = t.closest && t.closest("input, textarea, select, [contenteditable=true]");
    const mod = MAC ? e.metaKey : e.ctrlKey;
    const own = t === document.body || els.root.contains(t) || els.bar.contains(t);
    const done = () => { e.preventDefault(); e.stopImmediatePropagation(); };
    const k = e.key;
    // the boxes have their own keys; but a value that was not touched has nothing of its own to undo
    if (field && !(mod && /^[zy]$/i.test(k) && field.matches(".sk-size") && field.value === field.defaultValue)) return;
    if (mod && !e.altKey && /^[zy]$/i.test(k)) {
      done();
      const redo = k.toLowerCase() === "y" || e.shiftKey;
      soon(() => travel(redo ? "redo" : "undo"));
      return;
    }
    if (!own || mod || e.altKey) return;
    if (t.tagName === "BUTTON" && (k === "Enter" || k === " ")) return;
    if (k === "Escape") { done(); escape(); return; }
    if (k === "Enter") {
      done();
      soon(() => {
        if (S.tool === "dim") measure(null);
        else if (S.draft) endDraft();
        else if (S.picked.size === 1 && S.data.constraints[[...S.picked][0]].value !== undefined) editValue([...S.picked][0]);
      });
      return;
    }
    if (k === "Delete" || k === "Backspace") { done(); soon(remove); return; }
    if (k.startsWith("Arrow")) { done(); nudge(k, e.shiftKey); return; }
    if (k === " ") {
      done();
      if (S.pointer) soon(() => { if (isDrawing()) { aimAt(); put(S.aim); } else click(true); });
      return;
    }
    if (/^[\d.]$/.test(k)) { if (!S.busy && typeSize(k)) done(); return; }
    if (k === "a" && S.tool === "chain" && S.draft) {
      done();
      if (S.draft.first || (S.draft.pts[0].bind && S.draft.pts[0].bind.on === "point" && S.draft.pts[0].bind.g >= 0)) { S.draft.arc = !S.draft.arc; aimAt(); draw(); } else say("A tangent arc goes on from a line or an arc", "error");
      return;
    }
    if (KEYS[k]) { done(); soon(() => pick(KEYS[k])); return; }
    const other = { h: () => constrain("Horizontal"), v: () => constrain("Vertical"), x: toggleConstruction, f: fit, "+": () => zoom(1.4), "-": () => zoom(1 / 1.4) }[k];
    if (other) { done(); soon(other); }
  }

  function escape() {
    if (S.drag) { dropDrag(true); return; }
    if (S.value) { closeValue(); return; }
    if (endDraft()) return;
    if (S.tool !== "select") { pick("select"); return; }
    if (S.sel.length || S.picked.size) { S.sel = []; S.picked.clear(); changedSelection(); }
  }

  /** The arrow keys move a cursor by a grid step (with Shift a tenth), for drawing without a pointer. */
  function nudge(k, fine) {
    const g = grid();
    const unit = fine ? g / 10 : g;
    const p = S.pointer || [S.view.x, S.view.y].map((v) => Math.round(v / g) * g);
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[k];
    S.pointer = p.map((v, i) => Math.round(v / unit + d[i]) * unit);
    S.keyboard = true;
    S.free = fine;
    const q = toScreen(S.pointer);
    if (q[0] < 0 || q[1] < 0 || q[0] > S.size[0] || q[1] > S.size[1]) { S.view.x = S.pointer[0]; S.view.y = S.pointer[1]; }
    aimAt();
    if (!isDrawing()) S.hover = under(S.pointer);
    say(`${M.fmt((S.aim || { at: S.pointer }).at[0])}, ${M.fmt((S.aim || { at: S.pointer }).at[1])}`);
    draw();
  }

  // ------------------------------------------------------------------ starting
  /** host: {h, api, toast, projectId(), viewer(), tree(), treeNode(name), treeRoot, changed(), showView()} */
  function init(h_) {
    host = h_;
    if (window.CopilotRibbon) window.CopilotRibbon.ICONS.sketch = ICONS.sketch;
    window.addEventListener("keydown", key, true);
    // a double-click on a sketch in the design tree opens it. Its first click may open the Properties panel,
    // which moves the tree from under the pointer: what that click was on counts
    let first = { name: null, time: 0 };
    host.treeRoot.addEventListener("click", (e) => {
      const item = e.target.closest("[role=treeitem]");
      if (e.detail === 1) first = { name: item && !e.target.closest("button, input, .twisty") ? item.dataset.name : null, time: e.timeStamp };
    }, true);
    document.addEventListener("dblclick", (e) => {
      const node = first.name && e.timeStamp - first.time < 1000 && host.treeNode(first.name);
      first = { name: null, time: 0 };
      if (!node || node.icon !== "sketch" || !/^Sketcher::/.test(node.type)) return;
      e.preventDefault();
      e.stopPropagation();
      if (S) host.toast(`Finish or cancel ${S.data.label} first.`, "info");
      else open({ sketch: node.name });
    }, true);
  }

  window.CopilotSketch = { init, project, commands, open, active: () => !!S };
})();
