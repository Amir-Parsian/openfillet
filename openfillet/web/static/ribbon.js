/* OpenFillet: the command ribbon under the project's title.
 *
 * It shows the commands that suit what is selected in the 3D view or the design tree: fillet and
 * chamfer for edges, hole and shell for faces, extrude and pocket for sketches, material, colour, mass
 * and delete for the parts they belong to, explode, board and assemble for an assembly (these also
 * with nothing selected), measuring, and view commands. Commands that change or
 * measure the model run directly through POST /api/projects/<id>/command (no model or API key needed;
 * each change is one step that Undo reverts); "Ask the copilot" puts a request about the
 * selection into the message box instead.
 *
 * app.js calls CopilotRibbon.init(host) once and render(items) whenever the selection, the busy state
 * or what is shown changes.
 */
"use strict";

(() => {
  const SVG_NS = "http://www.w3.org/2000/svg";
  // 16 x 16 stroke icons; constant markup
  const ICONS = {
    fillet: '<path d="M2.5 14V9a6.5 6.5 0 0 1 6.5-6.5h5"/><path d="M6.2 14v-3.7a4 4 0 0 1 4-4H14" opacity=".45"/>',
    chamfer: '<path d="M2.5 14V7.5l5-5H14"/><path d="M6.2 14v-4.6l3.2-3.2H14" opacity=".45"/>',
    hole: '<circle cx="8" cy="8" r="5.8"/><circle cx="8" cy="8" r="2.4"/><path d="M8 .8v2.4M8 12.8v2.4M.8 8h2.4M12.8 8h2.4"/>',
    shell: '<path d="M2 3.5v10h12v-10"/><path d="M4.8 3.5v7.2h6.4V3.5"/>',
    extrude: '<path d="M2.5 9.6h11v4.6h-11zM8 7.4V1.8M5.6 4.2 8 1.8l2.4 2.4"/>',
    pocket: '<path d="M1.8 4h4.1v4.8h4.2V4h4.1v10.1H1.8z"/><path d="M8 1.6v4.6M6.3 4.5 8 6.2l1.7-1.7"/>',
    material: '<path d="M2.5 2.5h11v11h-11z"/><path d="M2.5 7.6 7.6 2.5M2.5 12.7 12.7 2.5M7.4 13.5l6.1-6.1"/>',
    colour: '<path d="M8 1.8s4.6 5.1 4.6 8.2a4.6 4.6 0 0 1-9.2 0C3.4 6.9 8 1.8 8 1.8z"/>',
    appearance: '<circle cx="8" cy="8" r="6"/><path d="M4.2 6.2a4.2 4.2 0 0 1 3-2.4" opacity=".45"/><path d="M3.2 11.6c2.4-1.5 7.2-1.5 9.6 0M2.3 9c3.2-1.6 8.2-1.6 11.4 0" opacity=".45"/>',
    mass: '<path d="M4.3 6h7.4l1.8 8h-11z"/><circle cx="8" cy="3.7" r="1.7"/>',
    remove: '<path d="M2.6 4.2h10.8M6.2 4.2V2.4h3.6v1.8M3.9 4.2l.7 9.6h6.8l.7-9.6M6.6 6.8v4.6M9.4 6.8v4.6"/>',
    measure: '<path d="M1.6 11.4 11.4 1.6l3 3-9.8 9.8z"/><path d="M4.4 8.6l1.5 1.5M6.6 6.4l1.5 1.5M8.8 4.2l1.5 1.5"/>',
    zoom: '<circle cx="7" cy="7" r="4.6"/><path d="M10.4 10.4 14.2 14.2M5 7h4M7 5v4"/>',
    hide: '<path d="M1.5 8S3.9 3.6 8 3.6 14.5 8 14.5 8 12.1 12.4 8 12.4 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/><path d="M2.6 13.4 13.4 2.6"/>',
    isolate: '<path d="M8 4.8 11 6.4v3.4L8 11.4 5 9.8V6.4z"/><path d="M1.8 5V1.8H5M11 1.8h3.2V5M14.2 11v3.2H11M5 14.2H1.8V11"/>',
    showall: '<path d="M1.5 8S3.9 3.6 8 3.6 14.5 8 14.5 8 12.1 12.4 8 12.4 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/>',
    ask: '<path d="M2 3.6c0-.9.7-1.6 1.6-1.6h8.8c.9 0 1.6.7 1.6 1.6v5.8c0 .9-.7 1.6-1.6 1.6H7.2L4.2 14v-3h-.6c-.9 0-1.6-.7-1.6-1.6z"/><path d="M5.4 6.5h5.2"/>',
    selection: '<path d="M3 2.2l9.6 5.2-4.1 1.1 2.6 4.6-1.6.9-2.6-4.6L3.6 12.4z"/>',
    suppress: '<circle cx="8" cy="8" r="5.8"/><path d="M3.9 12.1 12.1 3.9"/>',
    unsuppress: '<circle cx="8" cy="8" r="5.8"/><path d="M5.4 8.2 7.2 10l3.5-3.8"/>',
    reorder: '<path d="M5 13.5V2.5M2.6 4.9 5 2.5l2.4 2.4M11 2.5v11M8.6 11.1l2.4 2.4 2.4-2.4"/>',
    tip: '<path d="M2.5 4h7M2.5 8h7M2.5 12h4"/><path d="M11.5 9.5v4M9.5 11.5l2 2 2-2" /><circle cx="11.5" cy="5" r="1.6"/>',
    attach: '<path d="M1.8 11.5 8 14.4l6.2-2.9L8 8.6z"/><path d="M5 2.2h6v4.2H5z"/><path d="M8 6.4v2.2"/>',
    print: '<path d="M2.5 14h11M3.5 11.5h9M5 9h6"/><path d="M6.3 1.8h3.4v2.8L8 6.4 6.3 4.6z"/>',
    mill: '<path d="M5.8 1.6h4.4v3.6H5.8z"/><path d="M6.4 5.2v6.6L8 14.4l1.6-2.6V5.2"/><path d="M6.4 7.4l3.2 1.6M6.4 10l3.2 1.6"/>',
    tosolid: '<path d="M1.6 13.8 5.2 4.6l3.6 9.2z"/><path d="M5.2 4.6 1.6 13.8M3.4 9.2h3.6"/><path d="M10.4 6.2h4v7.6h-4z"/>',
    repair: '<path d="M10.6 1.8a3.4 3.4 0 0 0-3.2 4.5L2 11.7a1.6 1.6 0 0 0 2.3 2.3l5.4-5.4a3.4 3.4 0 0 0 4.5-3.2l-2 2-2-.4-.4-2z"/>',
    explode: '<path d="M6.2 6.2h3.6v3.6H6.2z"/><path d="M4.6 4.6 2 2M2 4.2V2h2.2M11.4 4.6 14 2M11.8 2H14v2.2M11.4 11.4 14 14M14 11.8V14h-2.2M4.6 11.4 2 14M4.2 14H2v-2.2"/>',
    board: '<path d="M1.6 2.8h12.8v10.4H1.6z"/><path d="M3.8 5h3.6v3.6H3.8z"/><circle cx="10.9" cy="6.8" r="1.8"/><path d="M3.8 11h8.4"/>',
    assemble: '<path d="M6.2 6.2h3.6v3.6H6.2z"/><path d="M2 2l2.6 2.6M4.6 2.4v2.2H2.4M14 2l-2.6 2.6M11.4 2.4v2.2h2.2M14 14l-2.6-2.6M11.4 13.6v-2.2h2.2M2 14l2.6-2.6M4.6 13.6v-2.2H2.4"/>',
  };
  const COLOURS = [
    ["Red", [0.84, 0.24, 0.22]], ["Orange", [0.93, 0.55, 0.18]], ["Yellow", [0.95, 0.8, 0.25]],
    ["Green", [0.3, 0.66, 0.35]], ["Teal", [0.18, 0.62, 0.66]], ["Blue", [0.25, 0.48, 0.85]],
    ["Purple", [0.55, 0.38, 0.78]], ["Grey", [0.62, 0.64, 0.68]], ["Dark grey", [0.27, 0.29, 0.32]],
    ["White", [0.94, 0.94, 0.94]],
  ];
  const STORE_KEY = "openfillet.ribbon";
  // suggestions for the Slice form's printer field; any printer the slicer has a profile for works
  const SLICE_PRINTERS = ["Prusa MK4", "Prusa Core One", "Prusa MINI", "Prusa XL", "Bambu Lab X1 Carbon",
    "Bambu Lab P1S", "Bambu Lab A1", "Bambu Lab A1 mini", "Elegoo Neptune 4", "Elegoo Neptune 4 Plus",
    "Elegoo Neptune 4 Max", "Creality Ender-3 V3", "Creality K1", "Creality K1 Max", "Voron 2.4 300"];

  let host = null;
  const els = {};
  const st = {
    items: [],
    key: "",
    open: null, // {id, kind: "form" | "result" | "menu", el, button}
    running: null, // id of the command that is running
    remembered: {},
  };

  function icon(name) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "ricon");
    svg.innerHTML = ICONS[name] || ""; // constants above, never model data
    return svg;
  }

  const h = (...args) => host.h(...args);

  // ------------------------------------------------------------------ what is selected
  function objectInfo(name, label) {
    const v = host.viewer();
    const shown = v ? v.list().find((o) => o.name === name) : null;
    const node = host.treeNode(name);
    const type = (shown && shown.type) || (node && node.type) || "";
    const mesh = (shown && shown.kind === "mesh") || type.startsWith("Mesh::");
    const sketch = type.startsWith("Sketcher::") || !!(node && node.icon === "sketch");
    return {
      name, label: label || (node && node.label) || name, type, mesh, sketch,
      shown: !!shown, visible: !!(shown && shown.visible),
      inBody: host.treePath(name).some((n) => n.type === "PartDesign::Body"),
      solid: !mesh && !sketch && !/^(TechDraw|Spreadsheet|App::Origin|App::Plane|App::Line)/.test(type),
    };
  }

  /** The assembly the Assembly commands are about: the one the selection belongs to (the assembly
   *  itself, something inside it, or its exploded view, its board layout, a part of those or the
   *  board's plate), else the model's only assembly; and how it is shown now. Null without one. */
  function assemblyOf(items) {
    const byName = new Map();
    const top = [];  // assemblies that are not inside another one
    const walk = (list, inside) => {
      for (const n of list) {
        byName.set(n.name, n);
        if (n.assembly && !inside) top.push(n);
        walk(n.children || [], inside || !!n.assembly);
      }
    };
    walk(host.tree ? host.tree() : [], false);
    // an exploded view, a board layout and the plate under it stand for their assembly
    const standsFor = (n) => {
      if (n && n.board_for) n = byName.get(n.board_for) || n;
      return n && n.shows ? byName.get(n.shows) : n;
    };
    let found = null;
    for (const it of items) {
      const chain = [...host.treePath(it.object), byName.get(it.object)].map(standsFor);
      found = chain.find((n) => n && n.assembly) || null;  // the outermost
      if (found) break;
    }
    if (!found && top.length === 1) found = top[0];
    if (!found) return null;
    const copy = [...byName.values()].find((n) => n.shows === found.name && n.visible);
    return { name: found.name, label: found.label, layout: copy ? copy.layout || "exploded" : "assembled" };
  }

  function analyse(items) {
    const faces = [];
    const edges = [];
    for (const it of items) {
      for (const e of it.elements) {
        const ref = { object: it.object, element: e, point: (it.points || {})[e] || null };
        if (e.startsWith("Face")) faces.push(ref);
        else if (e.startsWith("Edge")) edges.push(ref);
      }
    }
    const objects = items.map((it) => objectInfo(it.object, it.label));
    const one = items.length === 1 ? items[0] : null;
    return {
      items, faces, edges, objects, one,
      whole: items.length > 0 && items.every((it) => !it.elements.length),
      onlyEdges: !!one && edges.length > 0 && !faces.length,
      onlyFaces: !!one && faces.length > 0 && !edges.length,
      refs: items.flatMap((it) => (it.elements.length ? it.elements.map((e) => `${it.object}:${e}`) : [it.object])),
    };
  }

  function countText(elements) {
    if (elements.length === 1) return elements[0];
    const n = (p) => elements.filter((e) => e.startsWith(p)).length;
    const parts = [];
    for (const [p, one, many] of [["Face", "face", "faces"], ["Edge", "edge", "edges"], ["Vertex", "vertex", "vertices"]]) {
      const c = n(p);
      if (c) parts.push(`${c} ${c === 1 ? one : many}`);
    }
    return parts.join(", ");
  }

  function summary(a) {
    if (!a.items.length) return "Nothing";
    if (a.one) {
      const label = a.objects[0].label;
      return a.one.elements.length ? `${label} · ${countText(a.one.elements)}` : label;
    }
    const all = a.items.flatMap((it) => it.elements);
    return all.length ? `${countText(all)} on ${a.items.length} objects` : `${a.items.length} objects`;
  }

  /** "Box", "Box and Cut", "Box, Cut and 2 more" */
  function names(list) {
    const shown = list.slice(0, 2);
    if (list.length > 3) return `${shown.join(", ")} and ${list.length - 2} more`;
    if (list.length === 3) return `${list[0]}, ${list[1]} and ${list[2]}`;
    return list.join(" and ");
  }

  // ------------------------------------------------------------------ number formatting
  function num(x, digits = 3) {
    if (typeof x !== "number" || !Number.isFinite(x)) return String(x);
    return x.toLocaleString(undefined, { maximumFractionDigits: digits });
  }
  const vec = (v) => (Array.isArray(v) ? `(${v.map((x) => num(x)).join(", ")})` : String(v));
  const round3 = (x) => Math.round(x * 1000) / 1000;
  const round2 = (x) => Math.round(x * 100) / 100;  // a clicked point is no finer than this

  // ------------------------------------------------------------------ lengths with units
  const LENGTH_UNITS = { mm: 1, cm: 10, m: 1000, in: 25.4, inch: 25.4, inches: 25.4, '"': 25.4, ft: 304.8 };

  /** A length typed into a field whose unit is `unit` (mm or in): "6", "6.35 mm", "1/4 in", '1 1/2"', or in an
   *  inch field "1/4". Returns the value in the field's unit, or NaN. */
  function parseLength(text, unit) {
    const m = String(text).trim().toLowerCase().match(/^([-+]?(?:\d+(?:[ -]+\d+\/\d+|\/\d+|\.\d*)?|\.\d+))\s*(mm|cm|m|inches|inch|in|"|ft)?$/);
    if (!m) return NaN;
    let value;
    const frac = m[1].match(/^([-+]?)(?:(\d+)[ -]+)?(\d+)\/(\d+)$/);
    if (frac) {
      if (!m[2] && unit !== "in") return NaN; // "1/4" in a mm field is ambiguous: write "1/4 in"
      value = (+(frac[2] || 0) + +frac[3] / +frac[4]) * (frac[1] === "-" ? -1 : 1);
    } else value = parseFloat(m[1]);
    if (!Number.isFinite(value)) return NaN;
    const to = LENGTH_UNITS[unit] || 1;
    const from = m[2] ? LENGTH_UNITS[m[2]] : to;
    return from === to ? value : (value * from) / to;
  }
  const isLength = (f) => f.type === "number" && (f.unit === "mm" || typeof f.unit === "function");
  const unitOf = (f, v) => (typeof f.unit === "function" ? f.unit(v || {}) : f.unit);

  // ------------------------------------------------------------------ the commands
  /** The command groups for a selection. A command: {id, label, icon, title, why (why it cannot run
   *  now, or null), active (drawn pressed: it shows what is shown now), and one of:
   *  form {title, fields, args(values), done(result)} | run() | result()}. */
  function groups(a) {
    const out = [];
    // three ways to show an assembly; they change what is shown, never the assembly or its joints
    const asm = assemblyOf(a.items);
    const assembly = !asm ? null : { name: "Assembly", commands: [
      { id: "explode", tool: "explode_assembly", label: "Explode", icon: "explode", why: null,
        active: asm.layout === "exploded",
        title: `Show ${asm.label} exploded: its parts moved apart along their joints`,
        run: () => showAssembly("explode", { assembly: asm.name, layout: "exploded" },
          () => "Exploded view shown. Assemble puts the parts back.") },
      { id: "board", tool: "explode_assembly", label: "Board", icon: "board", why: null,
        active: asm.layout === "board",
        title: `Show the parts of ${asm.label} separated, lying side by side on a board`,
        run: () => showAssembly("board", { assembly: asm.name, layout: "board" },
          (r) => `${num(r.count || 0, 0)} parts laid out on a board. Assemble puts them back.`) },
      { id: "assemble", tool: "explode_assembly", label: "Assemble", icon: "assemble",
        why: asm.layout === "assembled" ? "It is shown assembled" : null,
        title: `Show ${asm.label} assembled again`,
        run: () => showAssembly("assemble", { assembly: asm.name, collapse: true }, () => "Shown assembled again.") },
    ] };
    const sketching = window.CopilotSketch && window.CopilotSketch.commands(a);  // the sketch editor (sketch.js)
    if (sketching) out.push(sketching);
    if (!a.items.length) return assembly ? [...out, assembly] : out;
    const objs = a.objects;
    const first = objs[0];
    const obj = a.one ? first : null;
    const r = st.remembered;

    if (a.edges.length) {
      const why = !a.onlyEdges ? "Select only edges, all on one part"
        : obj.mesh ? "Meshes have no edges to round; convert the mesh to a solid first" : null;
      const target = a.onlyEdges ? `${countText(a.one.elements)} of ${obj.label}` : "";
      out.push({ name: "Edges", commands: [
        { id: "fillet", tool: "fillet", label: "Fillet", icon: "fillet", why, title: "Round the selected edges",
          form: { title: "Fillet", subtitle: target, fields: [
            { name: "radius", label: "Radius", type: "number", unit: "mm", value: (r.fillet || {}).radius ?? 1, positive: true }],
          args: (v) => ({ object: a.one.object, edges: a.one.elements, radius: v.radius }) } },
        { id: "chamfer", tool: "chamfer", label: "Chamfer", icon: "chamfer", why, title: "Bevel the selected edges",
          form: { title: "Chamfer", subtitle: target, fields: [
            { name: "size", label: "Size", type: "number", unit: "mm", value: (r.chamfer || {}).size ?? 1, positive: true }],
          args: (v) => ({ object: a.one.object, edges: a.one.elements, size: v.size }) } },
      ] });
    }

    if (a.faces.length) {
      const onePart = !a.onlyFaces ? "Select only faces, all on one part" : obj.mesh ? "Meshes have no faces to work on" : null;
      let holeWhy = onePart || (a.faces.length > 1 ? "Select one flat face for the hole" : null);
      let face = null;
      if (!holeWhy) {
        face = host.viewer() && host.viewer().faceInfo(a.one.object, a.faces[0].element);
        if (!face) holeWhy = "Show the part in the 3D view and pick the face there";
        else if (!face.planar) holeWhy = "Holes go into flat faces";
      }
      const hole = r.hole || {};
      const start = a.faces[0] && (a.faces[0].point || (face && face.center));
      const cmds = host.info().commands || {};
      const inchSizes = cmds.hole_sizes_inch || [];
      const sizeOptions = inchSizes.length
        ? [{ group: "Metric", options: cmds.hole_sizes || [] }, { group: "Inch, coarse (UNC)", options: inchSizes.filter((x) => / UNC$/.test(x)) },
          { group: "Inch, fine (UNF)", options: inchSizes.filter((x) => / UNF$/.test(x)) },
          { group: "Inch, extra fine (UNEF)", options: inchSizes.filter((x) => / UNEF$/.test(x)) }]
        : cmds.hole_sizes || ["M3", "M4", "M5", "M6", "M8", "M10"];
      const holeUnit = (v) => v.units || "mm";
      out.push({ name: "Faces", commands: [
        { id: "hole", tool: "hole", label: "Hole", icon: "hole", why: holeWhy, closeOnChange: true,
          title: "Drill a hole where you clicked the face: screw clearance, tapped or plain",
          form: { title: "Hole", subtitle: a.onlyFaces ? `${a.faces[0].element} of ${obj.label}` : "", fields: [
            { name: "kind", label: "Type", type: "select", value: hole.kind || "clearance", options: [
              ["clearance", "Clearance for a screw"], ["tapped", "Tapped (threaded)"], ["plain", "Plain, any diameter"]] },
            { name: "size", label: "Size", type: "select", value: hole.size || "M5", when: (v) => v.kind !== "plain",
              options: sizeOptions },
            { name: "fit", label: "Fit", type: "select", value: hole.fit || "normal", when: (v) => v.kind === "clearance",
              options: [["close", "Close"], ["normal", "Normal"], ["loose", "Loose"]] },
            { name: "units", label: "Units", type: "select", value: hole.units || "mm",
              options: [["mm", "Millimetres"], ["in", "Inches (the centre stays in mm)"]] },
            { name: "diameter", label: "Diameter", type: "number", unit: holeUnit, value: hole.diameter ?? 5, positive: true,
              when: (v) => v.kind === "plain" },
            { name: "head", label: "Head", type: "select", value: hole.head || "none", when: (v) => v.kind === "clearance",
              options: [["none", "None"], ["counterbore", "Counterbore"], ["countersink", "Countersink"]] },
            { name: "through", label: "Through all", type: "check", value: hole.through ?? true },
            { name: "depth", label: "Depth", type: "number", unit: holeUnit, value: hole.depth ?? 10, positive: true,
              when: (v) => !v.through },
            { name: "threadDepth", label: "Thread depth", type: "number", unit: holeUnit, value: hole.threadDepth ?? "",
              positive: true, optional: true, when: (v) => v.kind === "tapped" && !v.through,
              note: "Leave empty to thread the whole depth." },
            { name: "position", label: "Centre", type: "point", remember: false,
              value: start ? start.map(round2) : [0, 0, 0], reset: face ? face.center.map(round3) : null,
              note: "Where you clicked the face. Edit it, or use the face's centre." },
          ],
          args: (v) => {
            const x = { object: a.one.object, face: a.faces[0].element, positions: [v.position], kind: v.kind,
              through_all: v.through, units: v.units };
            if (v.kind === "plain") Object.assign(x, { size: "custom", diameter: v.diameter });
            else x.size = v.size;
            if (v.kind === "clearance") Object.assign(x, { fit: v.fit, head: v.head });
            if (!v.through) x.depth = v.depth;
            if (v.kind === "tapped" && !v.through && Number.isFinite(v.threadDepth)) x.thread_depth = v.threadDepth;
            return x;
          } } },
        { id: "shell", tool: "shell", label: "Shell", icon: "shell", why: onePart,
          title: "Hollow the part, leaving the selected faces open",
          form: { title: "Shell", subtitle: a.onlyFaces ? `open at ${countText(a.one.elements)} of ${obj.label}` : "",
            fields: [
              { name: "thickness", label: "Wall", type: "number", unit: "mm", value: (r.shell || {}).thickness ?? 2, positive: true },
              { name: "inward", label: "Keep the outside size", type: "check", value: (r.shell || {}).inward ?? true }],
            note: "The selected faces are removed to leave openings.",
            args: (v) => ({ object: a.one.object, faces: a.one.elements, thickness: v.thickness, inward: v.inward }) } },
      ] });
    }

    if (a.whole && obj && obj.sketch) {
      const ex = r.extrude || {};
      const pk = r.pocket || {};
      out.push({ name: "Sketch", commands: [
        { id: "extrude", tool: "extrude", label: "Extrude", icon: "extrude", why: null,
          title: "Turn the sketch into a solid (a Pad inside a Body)",
          form: { title: "Extrude", subtitle: obj.label, fields: [
            { name: "length", label: "Length", type: "number", unit: "mm", value: ex.length ?? 10, positive: true },
            { name: "direction", label: "Direction", type: "select", value: ex.direction || "normal",
              options: [["normal", "Along the sketch normal"], ["reversed", "Reversed"], ["symmetric", "Both sides"]] }],
          args: (v) => ({ profile: a.one.object, length: v.length, reversed: v.direction === "reversed",
            symmetric: v.direction === "symmetric" }) } },
        { id: "pocket", tool: "pocket", label: "Pocket", icon: "pocket",
          why: obj.inBody ? null : "Pocket cuts with sketches inside a Body; ask the copilot to cut this one from a part",
          title: "Cut the sketch's shape into the Body",
          form: { title: "Pocket", subtitle: obj.label, fields: [
            { name: "through", label: "Through all", type: "check", value: pk.through ?? false },
            { name: "depth", label: "Depth", type: "number", unit: "mm", value: pk.depth ?? 5, positive: true,
              when: (v) => !v.through },
            { name: "reversed", label: "Reversed", type: "check", value: pk.reversed ?? false }],
          args: (v) => Object.assign({ profile: a.one.object, through_all: v.through, reversed: v.reversed },
            v.through ? {} : { depth: v.depth }) } },
      ] });
    }

    const history = featureGroup(a);  // suppress, move, tip, re-attach (openfillet/tools/feature_tools.py)
    if (history) out.push(history);
    if (a.whole && obj && obj.mesh) {
      out.push({ name: "Mesh", commands: [
        { id: "tosolid", tool: "mesh_to_solid", label: "Convert to solid", icon: "tosolid", why: null,
          title: "Turn the mesh into a solid you can drill, fillet and export as STEP (it must be watertight)",
          form: { title: "Convert to solid", subtitle: obj.label, fields: [
            { name: "refine", label: "Merge flat triangles into faces", type: "check", value: (r.tosolid || {}).refine ?? true }],
          note: "The mesh is sewn into a closed solid and checked. Run Repair first if it has holes. The mesh is hidden, not deleted.",
          args: (v) => ({ object: a.one.object, refine: v.refine }),
          done: (res) => {
            const x = res.result;
            const c = x.created || {};
            host.toast(`${c.label || c.name || "Solid"}: a solid with ${x.faces} faces, ${num(x.volume, 1)} mm³`
              + `${x.note ? ` (curved areas stay faceted)` : ""}.`, "ok");
          } } },
        { id: "repair", tool: "repair_mesh", label: "Repair", icon: "repair", why: null,
          title: "Fix holes, flipped and duplicate triangles, and non-manifold parts of the mesh",
          form: { title: "Repair mesh", subtitle: obj.label, fields: [
            { name: "fill", label: "Fill holes", type: "check", value: (r.repair || {}).fill ?? true },
            { name: "intersections", label: "Fix self-intersections", type: "check", value: (r.repair || {}).intersections ?? true }],
          note: "Also merges duplicate points and triangles, removes degenerate and non-manifold triangles and turns the normals outwards.",
          args: (v) => ({ object: a.one.object, steps: ["remove_duplicates", "remove_degenerate", "remove_non_manifolds"]
            .concat(v.intersections ? ["fix_self_intersections"] : [], v.fill ? ["fill_holes"] : [], ["fix_normals"]) }),
          done: (res) => {
            const x = res.result;
            const left = x.remaining_problems || [];
            host.toast(left.length ? `Repaired as far as possible; still: ${left.join("; ")}.`
              : `Mesh repaired: ${x.after.triangles} triangles, ${x.after.watertight ? "watertight" : "open"}.`,
            left.length ? "info" : "ok", left.length ? 10000 : 5000);
          } } },
      ] });
    }

    // the parts the selection belongs to
    const labels = objs.map((o) => o.label);
    const partNames = objs.map((o) => o.name);
    // closed meshes have a volume too (the server says when one is open)
    const solids = objs.every((o) => o.solid || o.mesh);
    const solidWhy = solids ? null : "Only solids and meshes have a material and mass";
    const material = (host.info().commands || {}).materials || [];
    const appearances = (host.info().commands || {}).appearances || [];
    out.push({ name: "Part", commands: [
      { id: "material", tool: "set_material", label: "Material", icon: "material", why: solidWhy,
        title: `Assign a material to ${names(labels)} (for mass and drawings)`,
        form: { title: "Material", subtitle: names(labels), fields: [
          { name: "material", label: "Material", type: "text", value: (r.material || {}).material || "", list: material,
            placeholder: "for example Aluminium 6061-T6 or PLA", required: "Enter a material" }],
        args: (v) => ({ objects: partNames, material: v.material }),
        done: (res) => {
          const rows = (res.result.objects || []).filter((x) => x.mass_g !== undefined);
          const mass = rows.length === 1 ? `, ${num(rows[0].mass_g, 1)} g` : "";
          host.toast(`${res.result.material} (${num(res.result.density_kg_m3, 0)} kg/m³) assigned to ${names(labels)}${mass}.`, "ok");
        } } },
      { id: "colour", tool: "set_appearance", label: "Colour", icon: "colour", why: objs.some((o) => o.shown) ? null
        : "Show the part in the 3D view to colour it", title: `Change the colour of ${names(labels)}`,
      form: { title: "Colour", subtitle: names(labels), fields: [
        { name: "color", label: "Colour", type: "colour", value: (r.colour || {}).color || [0.25, 0.48, 0.85] }],
      args: (v) => ({ objects: partNames, color: v.color }), done: () => {} } },
      { id: "appearance", tool: "set_appearance", label: "Appearance", icon: "appearance", why: objs.some((o) => o.shown)
        ? null : "Show the part in the 3D view to change its appearance",
      title: `Give ${names(labels)} a look for show: wood, metal, plastic, glass`,
      form: { title: "Appearance", subtitle: names(labels), fields: [
        { name: "appearance", label: "Appearance", type: "text", value: (r.appearance || {}).appearance || "",
          list: appearances, placeholder: "for example Oak, Brushed aluminium or Glossy plastic",
          required: "Choose an appearance" }],
      note: "A look for the 3D view and rendered pictures. It does not change the material. Plastics, paints and glass keep the part's colour.",
      args: (v) => ({ objects: partNames, appearance: v.appearance }),
      done: (res) => {
        const looks = Array.from(new Set(Object.values(res.result.appearance || {}))).sort();
        host.toast(looks.length ? `${names(labels)}: ${names(looks)}.` : "Appearance changed.", "ok");
      } } },
      { id: "mass", tool: "mass_properties", label: "Mass", icon: "mass", why: solidWhy,
        title: `Mass, volume and centre of mass of ${names(labels)} (needs a material)`,
        result: () => ({ objects: partNames }) },
      { id: "delete", label: "Delete", icon: "remove", why: null, danger: true,
        title: `Delete ${names(labels)} from the model`, run: () => remove(objs) },
    ] });

    if (assembly) out.push(assembly);

    out.push({ name: "Inspect", commands: [
      { id: "measure", tool: "measure", label: "Measure", icon: "measure",
        why: a.refs.length > 2 ? "Measure one or two things at a time" : null,
        title: a.refs.length === 2 ? "Distance and angle between the two selected things"
          : "Size, length, area or volume of the selection",
        result: () => (a.refs.length === 2 ? { a: a.refs[0], b: a.refs[1] } : { a: a.refs[0] }) },
      ...checkCommands(a),
    ] });

    const v = host.viewer();
    const list = v ? v.list() : [];
    const shownSel = objs.filter((o) => o.shown);
    out.push({ name: "View", local: true, commands: [
      { id: "zoom", label: "Zoom to", icon: "zoom", why: shownSel.some((o) => o.visible) ? null : "Not shown in the 3D view",
        title: "Zoom the 3D view to the selection", run: () => v.fitSelection() },
      { id: "hide", label: "Hide", icon: "hide", why: shownSel.some((o) => o.visible) ? null : "Not shown in the 3D view",
        title: `Hide ${names(shownSel.map((o) => o.label)) || "the selection"} in the 3D view (the model does not change)`,
        run: () => { for (const o of shownSel) v.setVisible(o.name, false); host.viewChanged(); } },
      { id: "isolate", label: "Isolate", icon: "isolate",
        why: !shownSel.length ? "Not shown in the 3D view"
          : list.some((o) => o.visible && !shownSel.some((x) => x.name === o.name)) ? null : "Nothing else is shown",
        title: "Show only the selected parts in the 3D view",
        run: () => {
          const keep = new Set(shownSel.map((o) => o.name));
          for (const o of list) v.setVisible(o.name, keep.has(o.name));
          host.viewChanged();
        } },
      { id: "showall", label: "Show all", icon: "showall", why: list.some((o) => !o.visible) ? null : "Everything is shown",
        title: "Show every part in the 3D view again",
        run: () => { for (const o of list) if (!o.visible) v.setVisible(o.name, true); host.viewChanged(); } },
    ] });

    out.push({ name: "Copilot", local: true, commands: [
      { id: "ask", label: "Ask copilot", icon: "ask", why: null, menu: suggestions(a),
        title: "Ask the copilot to do something with the selection (it is sent with your message)" },
    ] });
    return out;
  }

  /** A feature of a Body or a sketch: suppress it, move it in the history, make it the tip, re-attach it. */
  function featureGroup(a) {
    const r = st.remembered;
    // a sketch with a face picked elsewhere: re-attach the sketch to that face
    let sketchItem = null;
    let faceRef = null;
    if (a.whole && a.one) sketchItem = a.objects[0].sketch ? a.objects[0] : null;
    else if (a.items.length === 2) {
      const i = a.items.findIndex((it, k) => !it.elements.length && a.objects[k].sketch);
      const other = a.items[1 - i];
      if (i >= 0 && other && other.elements.length === 1 && other.elements[0].startsWith("Face")) {
        sketchItem = a.objects[i];
        faceRef = { object: other.object, face: other.elements[0], label: a.objects[1 - i].label };
      }
    }
    const obj = a.whole && a.one ? a.objects[0] : null;
    const node = obj ? host.treeNode(obj.name) : null;
    const type = obj ? obj.type : "";
    const pdFeature = !!obj && type.startsWith("PartDesign::") && type !== "PartDesign::Body";
    const path = obj ? host.treePath(obj.name) : [];
    const body = [...path].reverse().find((n) => n.type === "PartDesign::Body") || null;
    if (!pdFeature && !(obj && obj.sketch && body) && !sketchItem) return null;
    const commands = [];
    if (pdFeature) {
      const suppressed = !!(node && node.suppressed);
      commands.push({ id: "suppress", tool: "suppress_feature", label: suppressed ? "Unsuppress" : "Suppress",
        icon: suppressed ? "unsuppress" : "suppress", why: null,
        title: suppressed ? `Bring ${obj.label} back into the model` : `Leave ${obj.label} out of the model without deleting it`,
        run: () => runSimple("suppress", "suppress_feature", { features: [obj.name], suppress: !suppressed },
          suppressed ? `${obj.label} is back in the model.` : `${obj.label} is suppressed.`) });
    }
    if (obj && body) {
      const siblings = (body.children || []).map((c) => c.name).filter((n) => n !== obj.name);
      const options = siblings.map((n) => [n, (host.treeNode(n) || { label: n }).label]);
      const mv = r.move || {};
      commands.push({ id: "move", tool: "reorder_feature", label: "Move", icon: "reorder",
        why: siblings.length ? null : `${obj.label} is the only feature of ${body.label}`,
        title: `Move ${obj.label} earlier or later in ${body.label}'s history (its sketch goes with it)`,
        form: { title: "Move in the history", subtitle: obj.label, fields: [
          { name: "where", label: "Place it", type: "select", value: mv.where || "before",
            options: [["before", "Before"], ["after", "After"]] },
          { name: "target", label: "Feature", type: "select", remember: false,
            value: options.length ? options[0][0] : "", options }],
        note: "Features cannot move before what they are built on.",
        args: (v) => ({ feature: obj.name, [v.where]: v.target }),
        done: () => host.toast(`${obj.label} moved.`, "ok") } });
      if (pdFeature) {
        const tip = body.tip === obj.name;
        commands.push({ id: "tip", tool: "set_tip", label: "Set tip", icon: "tip",
          why: tip ? `${obj.label} is already the tip` : null,
          title: `End ${body.label}'s model at ${obj.label} (later features are kept but not applied)`,
          run: () => runSimple("tip", "set_tip", { feature: obj.name }, `${obj.label} is the tip of ${body.label}.`) });
      }
    }
    if (sketchItem) {
      const ra = r.reattach || {};
      commands.push({ id: "reattach", tool: "reattach_sketch", label: "Re-attach", icon: "attach", why: null,
        closeOnChange: true,
        title: faceRef ? `Attach ${sketchItem.label} to ${faceRef.face} of ${faceRef.label}`
          : `Attach ${sketchItem.label} to another face or plane (pick a face with it to use that face)`,
        form: { title: "Re-attach sketch", subtitle: sketchItem.label, fields: [
          { name: "support", label: "Support", type: "text", remember: false,
            value: faceRef ? faceRef.object : "XY", list: ["XY", "XZ", "YZ"],
            placeholder: "an object, or XY, XZ, YZ", required: "Name the support (an object, or XY, XZ or YZ)" },
          { name: "face", label: "Face", type: "text", remember: false, value: faceRef ? faceRef.face : "",
            placeholder: "for example Face6 (empty for a plane)" },
          { name: "map_mode", label: "Mode", type: "select", value: ra.map_mode || "auto", options: [
            ["auto", "Automatic"], ["FlatFace", "On the face"], ["ObjectXY", "Object's XY"], ["ObjectXZ", "Object's XZ"],
            ["ObjectYZ", "Object's YZ"], ["Translate", "Translate only"], ["Deactivated", "Detach here"]] },
          { name: "offset", label: "Offset", type: "point", value: [0, 0, 0], remember: false,
            note: "Along the new plane's x and y, and its normal (mm)." },
          { name: "rotation", label: "Rotation", type: "number", unit: "°", value: 0, remember: false },
          { name: "reversed", label: "Flip to the other side", type: "check", value: false, remember: false }],
        args: (v) => {
          const x = { sketch: sketchItem.name, map_mode: v.map_mode, offset: v.offset, rotation_deg: v.rotation,
            reversed: v.reversed };
          if (v.map_mode !== "Deactivated") x.support = v.support;
          if (v.face) x.face = v.face;
          return x;
        },
        done: (res) => host.toast(res.result.support ? `${sketchItem.label} is attached to ${res.result.support}.`
          : `${sketchItem.label} is detached.`, "ok") } });
    }
    return commands.length ? { name: "Feature", commands } : null;
  }

  async function runSimple(id, tool, args, ok) {
    st.running = id;
    render();
    try {
      await exec(tool, args);
      host.toast(ok, "ok");
    } catch (err) {
      host.toast(err.message, "error", 9000);
    } finally {
      st.running = null;
      render();
    }
  }

  /** Show an assembly exploded, on a board or assembled again (explode_assembly), then fit the view to
   *  what is shown now; `ok(result)` is what to say. */
  async function showAssembly(id, args, ok) {
    st.running = id;
    render();
    try {
      const res = await exec("explode_assembly", args, { fit: true });
      host.toast(ok(res.result || {}), "ok");
    } catch (err) {
      host.toast(err.message, "error", 9000);
    } finally {
      st.running = null;
      render();
    }
  }

  /** Design-for-manufacturing checks of the selected part; the results open in dfm.js's panel. */
  function checkCommands(a) {
    const part = a.one ? a.objects[0] : null;
    const one = !part ? "Select one part to check" : null;
    const label = part ? part.label : "";
    const show = (res) => {
      if (window.CopilotDFM) {
        window.CopilotDFM.show(res.result, { viewer: host.viewer, h, ask: host.ask, toast: host.toast,
          projectId: host.projectId });
      }
      else host.toast(res.result.summary, res.result.verdict === "pass" ? "ok" : "info", 9000);
    };
    const pr = st.remembered.printability || {};
    const mc = st.remembered.machinability || {};
    const axes = ["-Z", "+X", "-X", "+Y", "-Y"];
    return [
      { id: "printability", tool: "check_printability", label: "Printability", icon: "print",
        why: one || (part.solid || part.mesh ? null : "Only solids and meshes can be printed"),
        title: `Check ${label || "the part"} for 3D printing: overhangs, thin walls, small holes, build volume, orientation`,
        form: { title: "Check printability", subtitle: label, submit: "Check", fields: [
          { name: "process", label: "Process", type: "select", value: pr.process || "FDM",
            options: [["FDM", "FDM (filament)"], ["SLA", "SLA (resin)"]] },
          { name: "direction", label: "Up", type: "select", value: pr.direction || "+Z",
            options: [["+Z", "+Z, as modelled"], ["auto", "Best orientation found"], ...axes] },
          { name: "nozzle", label: "Nozzle", type: "number", unit: "mm", value: pr.nozzle ?? 0.4, positive: true,
            when: (v) => v.process === "FDM" }],
        note: "Heuristic checks; your slicer has the final word.",
        args: (v) => Object.assign({ object: a.one.object, process: v.process, build_direction: v.direction },
          v.process === "FDM" ? { nozzle_diameter: v.nozzle } : {}),
        done: show } },
      { id: "machinability", tool: "check_manufacturability", label: "Machinability", icon: "mill",
        why: one || (part.solid ? null : "Only solids can be checked for machining"),
        title: `Check ${label || "the part"} for CNC milling, sheet metal or injection moulding`,
        form: { title: "Check machinability", subtitle: label, submit: "Check", fields: [
          { name: "process", label: "Process", type: "select", value: mc.process || "cnc_milling",
            options: [["cnc_milling", "CNC milling, 3-axis"], ["sheet_metal", "Sheet metal"],
              ["injection_molding", "Injection moulding"]] },
          { name: "tool", label: "Tool ⌀", type: "number", unit: "mm", value: mc.tool ?? 6, positive: true,
            when: (v) => v.process === "cnc_milling" },
          { name: "pull", label: "Pull", type: "select", value: mc.pull || "+Z", options: ["+Z", ...axes],
            when: (v) => v.process === "injection_molding" }],
        note: "Heuristic checks on the geometry, not a CAM simulation.",
        args: (v) => Object.assign({ object: a.one.object, process: v.process },
          v.process === "cnc_milling" ? { tool_diameter: v.tool } : {},
          v.process === "injection_molding" ? { pull_direction: v.pull } : {}),
        done: show } },
      sliceCommand(a),
    ];
  }

  /** Slice the selected parts (or every visible part) with the slicer installed on the engine's computer. */
  function sliceCommand(a) {
    const picked = a.objects.filter((o) => o.solid || o.mesh);
    const label = picked.length ? names(picked.map((o) => o.label)) : "every visible part";
    const sl = st.remembered.slice || {};
    return { id: "slice", tool: "slice_for_print", label: "Slice", icon: "print",
      why: a.objects.length && !picked.length ? "Only solids and meshes can be printed" : null,
      title: `Slice ${label} for printing: G-code, print time, filament and cost`,
      form: { title: "Slice for printing", subtitle: label, submit: "Slice", fields: [
        { name: "printer", label: "Printer", type: "text", value: sl.printer || "", required: "Enter your printer",
          placeholder: "e.g. Prusa MK4", list: SLICE_PRINTERS },
        { name: "material", label: "Filament", type: "select", value: sl.material || "PLA",
          options: ["PLA", "PETG", "ABS", "ASA", "TPU", "PA", "PC"] },
        { name: "layer", label: "Layer", type: "number", unit: "mm", value: sl.layer ?? 0.2, positive: true },
        { name: "infill", label: "Infill", type: "number", unit: "%", value: sl.infill ?? 15 },
        { name: "supports", label: "Supports", type: "select", value: sl.supports || "none",
          options: [["none", "None"], ["auto", "Where needed"], ["build_plate", "On the bed only"]] },
        { name: "orientation", label: "Up", type: "select", value: sl.orientation || "as_modelled",
          options: [["as_modelled", "As modelled"], ["auto", "Best orientation found"], "+Z", "-Z", "+X", "-X", "+Y", "-Y"] },
        { name: "copies", label: "Copies", type: "number", value: sl.copies ?? 1, positive: true }],
      note: "Uses PrusaSlicer, OrcaSlicer, Bambu Studio or ElegooSlicer if installed; otherwise a rough estimate.",
      args: (v) => Object.assign({ printer: v.printer, material: v.material, layer_height: v.layer,
        infill: Math.max(0, Math.min(100, v.infill)), supports: v.supports, orientation: v.orientation,
        copies: Math.max(1, Math.round(v.copies)), overwrite: true },
        picked.length ? { objects: picked.map((o) => o.name) } : {}),
      done: (res) => {
        const r = res.result || {};
        const e = r.estimate || {};
        const parts = [e.print_time, e.filament_g !== undefined ? `${num(e.filament_g, 1)} g ${e.filament || ""}`.trim() : "",
          e.cost !== undefined ? `cost ${num(e.cost, 2)}` : ""].filter(Boolean).join(", ");
        const files = (r.files || []).join(", ");
        if (r.slicer) host.toast(`Sliced with ${r.slicer.slicer}: ${parts}. Saved ${files}.`, "ok", 9000);
        else host.toast(`No slicer found on this computer, so this is a rough estimate: ${parts}. Saved ${files}. `
          + "Install PrusaSlicer, OrcaSlicer, Bambu Studio or ElegooSlicer for G-code and real numbers.", "info", 15000);
        if (host.filesChanged) host.filesChanged();
      } } };
  }

  /** Requests about the selection, for the "Ask copilot" menu; they fill the message box. */
  function suggestions(a) {
    if (a.onlyEdges) {
      return ["Fillet these edges with the largest radius that still works.",
        "How long are these edges, and which faces do they join?",
        "Make these edges a 1 mm × 45° chamfer and keep the overall size."];
    }
    if (a.onlyFaces && a.faces.length === 1) {
      return ["Add four M4 clearance holes 6 mm from the corners of this face.",
        "Sketch a 20 × 10 mm rectangle centred on this face and pad it 5 mm.",
        "Move this face out by 5 mm.",
        "How far is this face from the opposite side of the part?"];
    }
    if (a.faces.length + a.edges.length === 2) {
      return ["What is the distance and the angle between these two?",
        "Make these two parallel."];
    }
    if (a.whole && a.one && a.objects[0].sketch) {
      return ["Pad this sketch 10 mm.", "Make this sketch 5 mm wider and keep it centred.",
        "Revolve this sketch 360° around its vertical axis."];
    }
    if (a.items.length > 1) {
      return ["Fuse these parts into one.", "Subtract the second part from the first.",
        "Do these parts collide? Give me the clearance between them."];
    }
    return ["What is this part? Give me its size, volume and mass.",
      "Make a copy 50 mm along X.",
      "Make an A3 drawing of this part with dimensions, as PDF.",
      "Check this part for problems before 3D printing it.",
      "Make this part efficient to 3D print: best orientation, settings and design changes."];
  }

  // ------------------------------------------------------------------ running commands
  /** `view.fit`: fit the 3D view to the model once the change is shown. */
  async function exec(tool, args, view) {
    const pid = host.projectId();
    const res = await host.api("POST", `/api/projects/${pid}/command`, { tool, args });
    if (res.changed && host.projectId() === pid) host.changed(view);
    return res;
  }

  function busyWhy() {
    if (host.busy()) return "Wait until the copilot has finished";
    if (st.running) return "Another command is running";
    return null;
  }

  function remember(id, values) {
    st.remembered[id] = values;
    try { localStorage.setItem(STORE_KEY, JSON.stringify(st.remembered)); } catch (_) { /* private mode */ }
  }

  async function remove(objs) {
    const list = names(objs.map((o) => o.label));
    if (!confirm(`Delete ${list} from the model? Undo brings ${objs.length === 1 ? "it" : "them"} back.`)) return;
    const args = { objects: objs.map((o) => o.name) };
    st.running = "delete";
    render();
    try {
      let res;
      try {
        res = await exec("delete_objects", args);
      } catch (err) {
        const m = err.message.match(/^(.+? is used by [^;]+)/);
        if (!m || !confirm(`${m[1]}. Delete ${m[1].includes(",") ? "those" : "that"} too?`)) throw err;
        res = await exec("delete_objects", Object.assign(args, { with_dependents: true }));
      }
      host.toast(`Deleted ${names(res.result.deleted || [])}.`, "ok");
    } catch (err) {
      host.toast(`Could not delete ${list}: ${err.message}`, "error", 9000);
    } finally {
      st.running = null;
      render();
    }
  }

  function created(res, cmd) {
    const c = res.result && res.result.created;
    const name = typeof c === "string" ? c : c && (c.label || c.name);
    host.toast(name ? `${cmd.label} added: ${name}.` : `${cmd.label} done.`, "ok");
  }

  // ------------------------------------------------------------------ popovers
  function close() {
    if (!st.open) return false;
    const { el, button, cmd, applied } = st.open;
    st.open = null;
    if (cmd.form && cmd.form.live) cmd.form.live(null, () => {}, applied);
    el.remove();
    if (button && button.isConnected) {
      button.setAttribute("aria-expanded", "false");
      if (el.contains(document.activeElement)) button.focus();
    }
    return true;
  }

  function place(pop, button) {
    // the ribbon redraws its buttons while a command runs: follow the one that is there now
    if (!button.isConnected && st.open && st.open.el === pop) button = st.open.button;
    if (!button.isConnected) return;
    const root = els.root.getBoundingClientRect();
    const b = button.getBoundingClientRect();
    pop.style.top = `${b.bottom - root.top + 4}px`;
    let left = Math.max(4, Math.min(b.left - root.left, root.width - pop.offsetWidth - 4));
    // a form that shows its effect in the 3D view stays beside the view where there is room
    if (st.open && st.open.cmd.form && st.open.cmd.form.live && host.viewer()) {
      const beside = host.viewer().container.getBoundingClientRect().left - root.left - pop.offsetWidth - 4;
      if (beside >= -4 && beside < left) left = Math.max(0, beside);
    }
    pop.style.left = `${left}px`;
  }

  function popover(cmd, button, kind, title, subtitle) {
    close();
    // (pop-*: the page already styles a plain .menu as a dropdown)
    const el = h("div", { class: `ribbon-pop pop-${kind}`, role: "dialog", "aria-label": title },
      h("div", { class: "rp-head" },
        h("strong", { text: title }),
        subtitle ? h("span", { class: "rp-sub muted small", text: subtitle, title: subtitle }) : h("span", { class: "rp-sub" }),
        h("button", { type: "button", class: "icon-btn", "aria-label": "Close", text: "✕", onclick: close })));
    el.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    });
    els.root.append(el);
    st.open = { id: cmd.id, kind, el, button, cmd };
    button.setAttribute("aria-expanded", "true");
    return el;
  }

  function fieldRow(f, values, onChange) {
    const id = `rp-${f.name}`;
    let control;
    if (isLength(f)) { // lengths also take a unit: "1/4 in", "6 mm"
      control = h("span", { class: "rp-num" },
        h("input", { id, type: "text", class: "rp-len", value: String(f.value), inputmode: "decimal", autocomplete: "off",
          spellcheck: "false", maxlength: "40", title: "A number, or a length with its unit such as 6 mm or 1/4 in" }),
        h("span", { class: "muted small rp-unit", text: unitOf(f, values) }));
    } else if (f.type === "number") {
      control = h("span", { class: "rp-num" },
        h("input", { id, type: "number", step: "any", min: f.positive ? "0" : null, value: String(f.value), inputmode: "decimal" }),
        f.unit ? h("span", { class: "muted small", text: f.unit }) : null);
    } else if (f.type === "check") {
      const box = h("input", { id, type: "checkbox" });
      box.checked = !!f.value;
      return h("label", { class: "rp-check", "data-field": f.name }, box, document.createTextNode(f.label));
    } else if (f.type === "select") {
      control = h("select", { id });
      const option = (o) => {
        const [value, label] = Array.isArray(o) ? o : [o, o];
        return h("option", { value, text: label });
      };
      for (const o of f.options) {
        if (o && o.group) { // {group, options}: an <optgroup>
          const g = h("optgroup", { label: o.group });
          for (const x of o.options) g.append(option(x));
          control.append(g);
        } else control.append(option(o));
      }
      control.value = f.value;
      if (f.button) { // a button next to the list that changes its value
        const list = control;
        control = h("span", { class: "rp-with" }, list, h("button", { type: "button", class: "btn rp-small", text: f.button.label,
          title: f.button.title, onclick: () => {
            list.value = f.button.next(list.value);
            list.dispatchEvent(new Event("change", { bubbles: true }));
          } }));
      }
    } else if (f.type === "text") {
      const listId = f.list && f.list.length ? `${id}-list` : null;
      control = h("span", { class: "rp-text" },
        h("input", { id, type: "text", value: f.value, placeholder: f.placeholder || null, list: listId, autocomplete: "off",
          spellcheck: "false", maxlength: "200" }),
        listId ? h("datalist", { id: listId }, ...f.list.map((m) => h("option", { value: m }))) : null);
    } else if (f.type === "point") {
      const inputs = ["X", "Y", "Z"].map((axis, i) => h("label", { class: "rp-axis" },
        h("span", { class: "muted small", text: axis }),
        h("input", { type: "number", step: "any", value: String(f.value[i]), "aria-label": `${f.label} ${axis} (mm)`,
          "data-axis": String(i) })));
      control = h("span", { class: "rp-point", id }, ...inputs,
        f.reset ? h("button", { type: "button", class: "btn rp-small", text: "Face centre", onclick: () => {
          inputs.forEach((l, i) => { l.querySelector("input").value = String(f.reset[i]); });
          inputs[0].querySelector("input").dispatchEvent(new Event("change", { bubbles: true }));
        } }) : null);
    } else if (f.type === "colour") {
      const hex = (c) => `#${c.map((x) => Math.round(Math.max(0, Math.min(1, x)) * 255).toString(16).padStart(2, "0")).join("")}`;
      const custom = h("input", { type: "color", id, value: hex(f.value), "aria-label": "Custom colour" });
      control = h("span", { class: "rp-colours" },
        ...COLOURS.map(([name, rgb]) => {
          const b = h("button", { type: "button", class: "rp-swatch", title: name, "aria-label": name,
            onclick: () => { custom.value = hex(rgb); onChange("submit"); } });
          b.style.background = hex(rgb);
          return b;
        }), custom);
    }
    return h("div", { class: "rp-field", "data-field": f.name },
      h("label", { for: f.type === "point" ? null : id, text: f.label }), control);
  }

  function readValues(cmd, el) {
    const v = {};
    // lengths are read as text first, then parsed in the unit the form shows (which may depend on other fields)
    for (const f of cmd.form.fields) {
      const row = el.querySelector(`[data-field="${f.name}"]`);
      if (isLength(f)) v[f.name] = row.querySelector("input").value.trim();
      else if (f.type === "number") v[f.name] = parseFloat(row.querySelector("input").value);
      else if (f.type === "check") v[f.name] = row.querySelector("input").checked;
      else if (f.type === "select") v[f.name] = row.querySelector("select").value;
      else if (f.type === "text") v[f.name] = row.querySelector("input").value.trim();
      else if (f.type === "point") v[f.name] = [...row.querySelectorAll("input")].map((i) => parseFloat(i.value));
      else if (f.type === "colour") {
        const hex = row.querySelector("input[type=color]").value;
        v[f.name] = [1, 3, 5].map((i) => Math.round(parseInt(hex.slice(i, i + 2), 16) / 255 * 1000) / 1000);
      }
    }
    for (const f of cmd.form.fields) {
      if (isLength(f)) v[f.name] = v[f.name] === "" ? NaN : parseLength(v[f.name], unitOf(f, v));
    }
    return v;
  }

  /** The form's values that count, {v} (rows hidden by ``when`` and empty optional numbers left out), or
   *  what is wrong with them, {error, row}. */
  function checkedValues(cmd, el) {
    const v = readValues(cmd, el);
    for (const f of cmd.form.fields) {
      const row = el.querySelector(`[data-field="${f.name}"]`);
      if (row.hidden || (f.optional && f.type === "number" && row.querySelector("input").value.trim() === "")) {
        delete v[f.name];
        continue;
      }
      const bad = f.type === "number" ? (!Number.isFinite(v[f.name]) || (f.positive && v[f.name] <= 0))
        : f.type === "point" ? !v[f.name].every(Number.isFinite) : f.type === "text" && f.required && !v[f.name];
      if (bad) {
        return { row, error: f.required && f.type === "text" ? `${f.required}.`
          : isLength(f) ? `Enter a ${f.positive ? "positive " : ""}length for ${f.label.toLowerCase()}, such as 6 or 1/4 in.`
            : `Enter ${f.type === "point" ? "a position" : `a ${f.positive ? "positive " : ""}number for ${f.label.toLowerCase()}`}.` };
      }
    }
    return { v };
  }

  /** What was typed into a form's fields, put into the same fields of the form that takes its place. */
  function carryOver(from, to, fields) {
    for (const f of fields) {
      if (f.fresh) continue; // belongs to what is selected now
      const a = from.querySelectorAll(`[data-field="${f.name}"] input, [data-field="${f.name}"] select`);
      const b = to.querySelectorAll(`[data-field="${f.name}"] input, [data-field="${f.name}"] select`);
      if (a.length !== b.length) continue;
      b.forEach((x, i) => {
        if (x.type === "checkbox") x.checked = a[i].checked;
        else if (x.tagName !== "SELECT" || [...x.options].some((o) => o.value === a[i].value)) x.value = a[i].value;
      });
    }
  }

  /** ``form.live(values, say)``: called with the form's values as they change (null: they are not complete,
   *  or the form is closed), to show what it would do; ``say(text, isError)`` writes under the fields.
   *  ``before``: the form this one takes the place of, when the selection changed (``form.refill``). */
  function openForm(cmd, button, before) {
    const form = cmd.form;
    const el = popover(cmd, button, "form", form.title, form.subtitle);
    // the command for the selection as it is now: picking more edges while the form is open counts
    const current = () => (st.open && st.open.el === el ? st.open.cmd : cmd);
    const error = h("p", { class: "error small rp-error", role: "alert", hidden: true });
    const apply = h("button", { type: "submit", class: "btn primary", text: form.submit || "Apply" });
    const body = h("form", { class: "rp-form", novalidate: true });
    const showWhen = () => {
      const v = readValues(cmd, el);
      for (const f of form.fields) {
        const row = el.querySelector(`[data-field="${f.name}"]`);
        row.hidden = !!(f.when && !f.when(v));
        const unit = row.querySelector(".rp-unit");
        if (unit) unit.textContent = unitOf(f, v);
      }
    };
    const submit = async () => {
      const { v, error: wrong, row: badRow } = checkedValues(cmd, el);
      if (wrong) {
        error.textContent = wrong;
        error.hidden = false;
        (badRow.querySelector("input:not([type=checkbox])") || badRow.querySelector("input, select")).focus();
        return;
      }
      const why = busyWhy();
      if (why) { error.textContent = `${why}.`; error.hidden = false; return; }
      error.hidden = true;
      const kept = {};
      for (const f of form.fields) if (f.remember !== false && v[f.name] !== undefined) kept[f.name] = v[f.name];
      remember(cmd.id, Object.assign({}, st.remembered[cmd.id], kept));
      const now = current();
      let args;
      try { args = now.form.args(v); } catch (err) { error.textContent = err.message; error.hidden = false; return; }
      st.running = cmd.id;
      apply.disabled = true;
      apply.textContent = "Working…";
      render();
      try {
        const res = await (now.exec ? now.exec(args) : exec(now.tool, args));
        if (st.open && st.open.el === el) { st.open.applied = true; close(); }
        (now.form.done || ((r) => created(r, now)))(res);
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
      } finally {
        st.running = null;
        apply.disabled = false;
        apply.textContent = form.submit || "Apply";
        render();
      }
    };
    for (const f of form.fields) body.append(fieldRow(f, null, (what) => { if (what === "submit") submit(); }));
    if (form.note) body.append(h("p", { class: "muted small rp-note", text: form.note }));
    for (const f of form.fields) if (f.note) body.querySelector(`[data-field="${f.name}"]`).append(h("p", { class: "muted small rp-note", text: f.note }));
    const said = h("p", { class: "small rp-note rp-live", "aria-live": "polite", hidden: true });
    const say = (text, isError) => {
      said.textContent = text || "";
      said.hidden = !text;
      said.classList.toggle("error", !!isError);
      if (isError) error.hidden = true; // one message at a time
      if (st.open && st.open.el === el) place(el, st.open.button);
    };
    const live = () => {
      const now = current();
      if (!now.form.live || !st.open || st.open.el !== el) return;
      now.form.live(checkedValues(cmd, el).v || null, say);
    };
    if (form.live) {
      body.addEventListener("input", live);
      body.addEventListener("change", live);
    }
    body.append(said, error, h("div", { class: "rp-buttons" },
      h("button", { type: "button", class: "btn", text: "Cancel", onclick: close }), apply));
    body.addEventListener("submit", (e) => { e.preventDefault(); submit(); });
    body.addEventListener("change", showWhen);
    el.append(body);
    if (before) carryOver(before, el, form.fields);
    showWhen();
    place(el, button);
    st.open.live = live;
    live();
    if (before) return; // the pointer is in the 3D view
    const first = el.querySelector(".rp-field:not([hidden]) input:not([type=checkbox]), .rp-field:not([hidden]) select");
    if (first) { first.focus(); if (first.select) first.select(); }
  }

  // ------------------------------------------------------------------ results (measure, mass)
  const UNITS = { mm: "mm", mm2: "mm²", mm3: "mm³" };
  const TYPE_NAMES = { Plane: "Flat", Cylinder: "Cylindrical", Cone: "Conical", Sphere: "Spherical", Toroid: "Toroidal",
    Line: "Straight", Circle: "Circle", ArcOfCircle: "Arc", BSplineCurve: "Spline", BSplineSurface: "Freeform" };

  function measureRows(r) {
    const rows = [];
    const add = (label, value) => { if (value !== undefined && value !== null && value !== "") rows.push([label, value]); };
    if (r.min_distance !== undefined) {
      add("Distance", `${num(r.min_distance)} ${UNITS.mm}`);
      if (r.angle_deg !== undefined) add("Angle", `${num(r.angle_deg, 2)}°`);
      if (r.closest_points) add("Closest points", `${vec(r.closest_points[0])} – ${vec(r.closest_points[1])}`);
      return rows;
    }
    if (r.kind === "mesh") return meshRows(r, add, rows);
    if (r.type) add("Type", TYPE_NAMES[r.type] || r.type);
    if (r.length !== undefined) add("Length", `${num(r.length)} ${UNITS.mm}`);
    if (r.radius !== undefined) {
      add("Radius", `${num(r.radius)} ${UNITS.mm}`);
      add("Diameter", `${num(r.radius * 2)} ${UNITS.mm}`);
    }
    if (r.size) add("Size", `${r.size.map((x) => num(x)).join(" × ")} ${UNITS.mm}`);
    if (r.volume !== undefined) add("Volume", `${num(r.volume, 1)} ${UNITS.mm3} (${num(r.volume / 1000, 3)} cm³)`);
    if (r.area !== undefined) add("Area", `${num(r.area, 2)} ${UNITS.mm2}`);
    if (r.mass_g !== undefined) add("Mass", `${num(r.mass_g, 2)} g${r.material ? ` (${r.material})` : ""}`);
    if (r.center_of_mass) add("Centre of mass", vec(r.center_of_mass));
    else if (r.center) add("Centre", vec(r.center));
    if (r.normal) add("Normal", vec(r.normal));
    if (r.axis) add("Axis", vec(r.axis));
    if (r.start && r.end && !r.closed) add("From – to", `${vec(r.start)} – ${vec(r.end)}`);
    if (r.solids !== undefined) {
      add("Topology", `${r.solids} solid${r.solids === 1 ? "" : "s"}, ${r.faces} faces, ${r.edges} edges`);
    }
    return rows;
  }

  /** measure / check_geometry of a mesh (see mesh_tools.mesh_report) */
  function meshRows(r, add, rows) {
    const yes = (b) => (b ? "Yes" : "No");
    add("Triangles", num(r.triangles, 0));
    if (r.size) add("Size", `${r.size.map((x) => num(x)).join(" × ")} ${UNITS.mm}`);
    add("Area", `${num(r.area, 2)} ${UNITS.mm2}`);
    if (r.volume !== undefined) add("Volume", `${num(r.volume, 1)} ${UNITS.mm3} (${num(r.volume / 1000, 3)} cm³)`);
    if (r.mass_g !== undefined) add("Mass", `${num(r.mass_g, 2)} g${r.material ? ` (${r.material})` : ""}`);
    add("Closed", r.closed ? "Yes" : `No${r.open_edges ? ` (${num(r.open_edges, 0)} open edges)` : ""}`);
    add("Manifold", yes(r.manifold));
    if (r.self_intersecting !== undefined) add("Self-intersections", yes(r.self_intersecting));
    add("Normals", r.normals_inward ? "Inward" : r.consistent_normals ? "Consistent" : `${num(r.flipped_triangles || 0, 0)} flipped`);
    if (r.components > 1) add("Pieces", num(r.components, 0));
    add("Watertight", r.watertight ? "Yes: it can be converted to a solid" : "No: use Repair first");
    return rows;
  }

  function massRows(r) {
    const rows = [];
    const one = (x, prefix = "") => {
      rows.push([`${prefix}Mass`, x.mass_kg >= 1 ? `${num(x.mass_kg, 3)} kg` : `${num(x.mass_g, 2)} g`]);
      rows.push([`${prefix}Volume`, `${num(x.volume_cm3, 3)} cm³`]);
      if (x.material) rows.push([`${prefix}Material`, x.density_kg_m3 ? `${x.material} (${num(x.density_kg_m3, 0)} kg/m³)` : x.material]);
      if (x.center_of_mass_mm) rows.push([`${prefix}Centre of mass`, vec(x.center_of_mass_mm)]);
    };
    if (r.objects && r.total) {
      one(r.total, "Total ");
      for (const o of r.objects) rows.push([o.label || o.object, `${num(o.mass_g, 2)} g · ${o.material || ""}`]);
    } else {
      one(r);
    }
    for (const n of r.notes || []) rows.push(["Note", n]);
    return rows;
  }

  async function openResult(cmd, button) {
    const subtitle = cmd.id === "measure" ? summary(analyse(st.items)) : names(analyse(st.items).objects.map((o) => o.label));
    const el = popover(cmd, button, "result", cmd.label === "Mass" ? "Mass properties" : cmd.label, subtitle);
    const body = h("div", { class: "rp-body" }, h("p", { class: "muted small", text: "Working…" }));
    el.append(body);
    place(el, button);
    el.querySelector("button").focus();
    st.running = cmd.id;
    render();
    try {
      const res = await exec(cmd.tool, cmd.result());
      const rows = cmd.id === "mass" ? massRows(res.result) : measureRows(res.result);
      body.textContent = "";
      const table = h("table", { class: "rp-table" });
      for (const [k, val] of rows) table.append(h("tr", {}, h("th", { scope: "row", text: k }), h("td", { text: val })));
      body.append(rows.length ? table : h("p", { class: "muted small", text: "Nothing to report." }));
    } catch (err) {
      body.textContent = "";
      body.append(h("p", { class: "error small", text: err.message }));
      if (cmd.id === "mass" && /material/i.test(err.message)) {
        body.append(h("button", { type: "button", class: "btn rp-small", text: "Set a material…", onclick: () => {
          const b = els.root.querySelector('[data-command="material"]');
          if (b) b.click();
        } }));
      }
    } finally {
      st.running = null;
      render();
    }
    if (st.open && st.open.el === el) place(el, button);
  }

  function openMenu(cmd, button) {
    const el = popover(cmd, button, "menu", "Ask the copilot", "about the selection");
    const list = h("div", { class: "rp-menu", role: "menu" });
    for (const text of cmd.menu) {
      list.append(h("button", { type: "button", role: "menuitem", text, onclick: () => { close(); host.ask(text); } }));
    }
    list.append(h("button", { type: "button", role: "menuitem", class: "rp-own", text: "Write your own…",
      onclick: () => { close(); host.ask(""); } }));
    el.append(list, h("p", { class: "muted small rp-note", text: "The selection goes with your message." }));
    place(el, button);
    list.querySelector("button").focus();
  }

  function activate(cmd, button) {
    if (button.getAttribute("aria-disabled") === "true") return;
    if (st.open && st.open.id === cmd.id) { close(); return; }
    if (cmd.form) openForm(cmd, button);
    else if (cmd.result) openResult(cmd, button);
    else if (cmd.menu) openMenu(cmd, button);
    else { close(); cmd.run(); }
  }

  // ------------------------------------------------------------------ drawing
  function render(items) {
    if (!host) return;
    if (window.CopilotDFM) window.CopilotDFM.refresh(); // its results may be about a part that changed
    if (items) st.items = items;
    const key = JSON.stringify(st.items.map((it) => [it.object, it.elements]));
    const changed = key !== st.key;
    st.key = key;
    const a = analyse(st.items);
    // build.js adds what is built by hand: shapes, join and cut, copies, moving, mates, joints
    const list = window.CopilotBuild ? window.CopilotBuild.groups(groups(a), a, assemblyOf(a.items)) : groups(a);
    const busy = busyWhy();

    els.context.textContent = "";
    els.context.append(icon("selection"), h("span", { class: "rc-text" },
      h("span", { class: "rc-caption", text: "Selected" }),
      h("span", { class: "rc-what", text: summary(a), title: summary(a) })));
    els.context.classList.toggle("empty", !a.items.length);

    els.groups.textContent = "";
    const found = new Map();
    for (const g of list) {
      const group = h("div", { class: `rgroup${g.compact ? " compact" : ""}`, role: "group", "aria-label": g.name });
      for (const cmd of g.commands) {
        const why = cmd.why || (g.local ? null : busy);
        const button = h("button", { type: "button", class: `rbtn${cmd.danger ? " danger" : ""}`, "data-command": cmd.id,
          "aria-disabled": why ? "true" : null, title: why ? `${cmd.title}. ${why}.` : cmd.title,
          "aria-pressed": cmd.active === undefined ? null : String(!!cmd.active),
          "aria-haspopup": cmd.form || cmd.result ? "dialog" : cmd.menu ? "menu" : null,
          "aria-expanded": cmd.form || cmd.result || cmd.menu ? "false" : null },
        icon(cmd.icon), h("span", { class: "rlabel", text: cmd.label }),
        st.running === cmd.id ? h("span", { class: "rspin", "aria-hidden": "true" }) : null);
        button.addEventListener("click", (e) => { e.stopPropagation(); activate(cmd, button); });
        group.append(button);
        found.set(cmd.id, { cmd, button });
      }
      els.groups.append(group);
    }
    if (!a.items.length) {  // (after the commands of the model's assembly, when it has one)
      els.groups.append(h("p", { class: "ribbon-hint muted small",
        text: "Click a face or an edge in the 3D view, or an object in the design tree, to see what you can do with it." }));
    }

    // an open form stays while its command still suits the selection; results are about the old one
    if (st.open) {
      const now = found.get(st.open.id);
      const stale = changed && (st.open.kind !== "form" || now && now.cmd.closeOnChange);
      if (!now || now.cmd.why || stale) close();
      else if (changed && now.cmd.form && now.cmd.form.refill) {
        const old = st.open.el;
        st.open.cmd = { id: st.open.id }; // (its preview goes on: the new form takes it over)
        openForm(now.cmd, now.button, old);
      } else {
        st.open.button = now.button;
        now.button.setAttribute("aria-expanded", "true");
        st.open.cmd = now.cmd;
        const sub = now.cmd.form && now.cmd.form.subtitle;
        if (sub !== undefined && st.open.kind === "form") st.open.el.querySelector(".rp-sub").textContent = sub;
        place(st.open.el, now.button);
        if (changed && st.open.live) st.open.live();
      }
    }
  }

  /** Open or run a command of the ribbon as it is now (the command palette, the move tool). */
  function open(id) {
    const button = els.groups.querySelector(`[data-command="${id}"]`);
    if (button && !(st.open && st.open.id === id)) button.click();
    return !!button;
  }

  function init(h_) {
    host = h_;
    els.root = host.root;
    els.root.textContent = "";
    els.context = h("div", { class: "ribbon-context", "aria-live": "polite" });
    els.groups = h("div", { class: "ribbon-groups", role: "toolbar", "aria-label": "Commands for the selection" });
    els.root.append(els.context, els.groups);
    try { st.remembered = JSON.parse(localStorage.getItem(STORE_KEY) || "{}") || {}; } catch (_) { st.remembered = {}; }
    // a click elsewhere closes a popover; picking in the 3D view keeps an open form for the new selection
    document.addEventListener("click", (e) => {
      // (a target gone from the page was in a popover that the click itself replaced)
      if (st.open && e.target.isConnected && !st.open.el.contains(e.target) && !e.target.closest(".viewer")) close();
    });
    window.addEventListener("resize", () => { if (st.open) place(st.open.el, st.open.button); });
    if (window.CopilotBuild) {
      window.CopilotBuild.init({ host, exec, render, open, close, names, countText, num, round2, round3, parseLength, ICONS,
        remembered: () => st.remembered, running: (id) => { st.running = id; render(); },
        formOpen: (id) => !!st.open && st.open.id === id });
    }
    render([]);
  }

  window.CopilotRibbon = { init, render, close, open, ICONS };
})();
