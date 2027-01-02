/* OpenFillet: building by hand from the ribbon.
 *
 * Adds these groups to the command ribbon (ribbon.js calls groups()):
 *
 *   Add       a box, cylinder, cone, sphere or tube, at a position or standing on the picked face
 *   Combine   join, cut and intersect the picked solids
 *   Arrange   move (movetool.js), pattern, mirror
 *   Mates     make an assembly, add parts to it, mate two picked faces or edges, ground a part, show the joints
 *   Joint     (when one is selected) edit, flip, suppress, delete
 *
 * Each is one of the copilot's own tools, run through POST /command as the ribbon's other commands are, so
 * the model is the same ordinary FreeCAD model either way. The forms show what they would do in the 3D
 * view while they are filled in (preview.js). The joints come from GET /joints (openfillet/scene/direct.py)
 * and are drawn in the view as buttons that select them.
 */
"use strict";

(() => {
  let ui = null; // what ribbon.js hands over in init()
  let host = null;
  let preview = null;
  let move = null;
  const st = {
    assemblies: [], // GET /joints
    pid: null,
    seq: 0,
    showJoints: true,
    picks: [], // the edit form's newly picked references: [{object, label, element}]
    facing: null, // how the previewed mate faces: "aligned" or "opposed"
    layer: null,
    markers: [], // [{joint, el}]
  };
  const SHOW_KEY = "openfillet.joints";

  const ICONS = {
    box: '<path d="M8 1.8 13.8 5v6.2L8 14.4l-5.8-3.2V5z"/><path d="M2.2 5 8 8.1 13.8 5M8 8.1v6.3" opacity=".55"/>',
    cylinder: '<ellipse cx="8" cy="3.8" rx="4.8" ry="2"/><path d="M3.2 3.8v8.4c0 1.1 2.1 2 4.8 2s4.8-.9 4.8-2V3.8"/>',
    cone: '<path d="M8 1.8 3 12.3M8 1.8l5 10.5"/><ellipse cx="8" cy="12.3" rx="5" ry="1.9"/>',
    sphere: '<circle cx="8" cy="8" r="6"/><path d="M2 8c0 1.5 2.7 2.6 6 2.6S14 9.5 14 8" opacity=".55"/>',
    tube: '<ellipse cx="8" cy="3.8" rx="4.8" ry="2"/><ellipse cx="8" cy="3.8" rx="2.3" ry=".9"/><path d="M3.2 3.8v8.4c0 1.1 2.1 2 4.8 2s4.8-.9 4.8-2V3.8"/>',
    join: '<path d="M2 5.5h3.5V2H14v8.5h-3.5V14H2z"/>',
    cut: '<path d="M2 5.5h3.5v5h5V14H2z"/><path d="M5.5 5.5V2H14v8.5h-3.5" stroke-dasharray="1.6 1.6" opacity=".6"/>',
    common: '<path d="M2 5.5h8.5V14H2z" opacity=".4"/><path d="M5.5 2H14v8.5H5.5z" opacity=".4"/><path d="M5.5 5.5h5v5h-5z" fill="currentColor" fill-opacity=".3"/>',
    place: '<path d="M8 1.5v13M1.5 8h13M6 3.5l2-2 2 2M6 12.5l2 2 2-2M3.5 6l-2 2 2 2M12.5 6l2 2-2 2"/>',
    pattern: '<path d="M2 2h4v4H2z"/><path d="M10 2h4v4h-4zM2 10h4v4H2zM10 10h4v4h-4z" opacity=".55"/>',
    mirror: '<path d="M8 1.5v13" stroke-dasharray="2 1.5"/><path d="M5.8 4v8L1.8 12z"/><path d="M10.2 4v8l4 0z" opacity=".55"/>',
    assembly: '<path d="M2 8.5h5.5V14H2zM8.5 8.5H14V14H8.5zM5.2 2h5.5v5.5H5.2z"/>',
    addpart: '<path d="M2 7h7v7H2zM12 2v6M9 5h6"/>',
    mate: '<path d="M2 3h4v10H2zM10 3h4v10h-4z"/><path d="M6 8h4"/><circle cx="8" cy="8" r="1.3" fill="currentColor"/>',
    ground: '<path d="M8 2v7M3 9h10M4.5 9l-2 3M8 9l-2 3M11.5 9l-2 3"/>',
    joints: '<circle cx="4" cy="12" r="2.2"/><circle cx="12" cy="4" r="2.2"/><path d="M5.6 10.4l4.8-4.8"/>',
    editjoint: '<path d="M10.5 2.5l3 3L6 13l-3.5.5L3 10z"/><path d="M9 4l3 3" opacity=".55"/>',
    flip: '<path d="M5 2v11M2.5 10.5 5 13l2.5-2.5M11 14V3M8.5 5.5 11 3l2.5 2.5"/>',
  };

  const TYPES = [["fixed", "Fixed: no motion"], ["revolute", "Revolute: turns"], ["slider", "Slider: slides"],
    ["cylindrical", "Cylindrical: turns and slides"], ["ball", "Ball: turns every way"], ["distance", "Distance"]];
  const TYPE_NAMES = { fixed: "Fixed", revolute: "Revolute", slider: "Slider", cylindrical: "Cylindrical", ball: "Ball",
    distance: "Distance", parallel: "Parallel", perpendicular: "Perpendicular", angle: "Angle", rack_pinion: "Rack and pinion",
    screw: "Screw", gears: "Gears", belt: "Belt" };
  const GLYPHS = { fixed: "▣", revolute: "↻", slider: "↔", cylindrical: "⟲", ball: "●", distance: "⇿" };
  const OFFSET = ["fixed", "revolute", "ball"];
  const FACING = ["fixed", "revolute", "cylindrical", "slider"];
  const TURNS = ["revolute", "cylindrical"];
  const SLIDES = ["slider", "cylindrical"];
  const AXES = [["x", "X"], ["y", "Y"], ["z", "Z"]];
  const remembered = (id) => ui.remembered()[id] || {};

  // ------------------------------------------------------------------ previews
  /** A form's ``live``: show what ``tool`` does with ``args(values)``. ``told(answer)`` may say something. */
  function live(tool, args, told) {
    return (v, say, applied) => {
      if (!v) { preview.clear(applied); say(""); return; }
      let a;
      try { a = args(v); } catch (err) { preview.clear(); say(err.message); return; }
      preview.ask(tool, a, (err, answer) => {
        if (err) say(err.message, true);
        else say((told && told(answer)) || "");
      });
    };
  }

  // ------------------------------------------------------------------ what is selected
  const row = (name) => st.assemblies.find((x) => x.name === name) || null;

  function joint(name) {
    for (const asm of st.assemblies) for (const j of asm.joints) if (j.name === name) return { asm, j };
    return null;
  }

  /** The assembly part an object is or belongs to, {asm, part}, or null. */
  function partOf(name) {
    const chain = [name, ...host.treePath(name).map((n) => n.name).reverse()];
    for (const n of chain) for (const asm of st.assemblies) if (asm.parts.includes(n)) return { asm, part: n };
    return null;
  }

  const bodyOf = (name) => {
    const chain = [...host.treePath(name), host.treeNode(name)].filter(Boolean);
    return chain.reverse().find((n) => n.type === "PartDesign::Body") || null;
  };
  const label = (name) => (host.treeNode(name) || {}).label || name;

  /** The picked solids as [[name, label]], each once; the features of a Body stand for the Body. */
  function solids(a) {
    const out = new Map();
    for (const o of a.objects) {
      const body = bodyOf(o.name);
      if (body) out.set(body.name, body.label); else out.set(o.name, o.label);
    }
    return [...out];
  }

  // ------------------------------------------------------------------ Add: a shape
  const len = (name, text, value, more = {}) => ({ name, label: text, type: "number", unit: "mm", value, positive: true, ...more });
  const SHAPES = {
    box: { label: "Box", sizes: (r) => [len("length", "Length", r.length ?? 20), len("width", "Width", r.width ?? 20),
      len("height", "Height", r.height ?? 20)] },
    cylinder: { label: "Cylinder", sizes: (r) => [len("radius", "Radius", r.radius ?? 10), len("height", "Height", r.height ?? 20)] },
    cone: { label: "Cone", sizes: (r) => [len("radius1", "Bottom radius", r.radius1 ?? 10),
      len("radius2", "Top radius", r.radius2 ?? 0, { positive: false }), len("height", "Height", r.height ?? 20)] },
    sphere: { label: "Sphere", sizes: (r) => [len("radius", "Radius", r.radius ?? 10)] },
    tube: { label: "Tube", sizes: (r) => [len("radius", "Outer radius", r.radius ?? 10),
      len("inner_radius", "Inner radius", r.inner_radius ?? 8), len("height", "Height", r.height ?? 20)] },
  };

  function addGroup(a) {
    // the one flat face that is picked, if any
    let face = null;
    if (a.onlyFaces && a.faces.length === 1 && !a.objects[0].mesh) {
      const info = host.viewer() && host.viewer().faceInfo(a.faces[0].object, a.faces[0].element);
      if (info && info.planar) face = { ...a.faces[0], info, body: bodyOf(a.faces[0].object) };
    }
    const at = face ? (face.point || face.info.center).map(ui.round2) : [0, 0, 0];
    const commands = Object.entries(SHAPES).map(([kind, shape]) => {
      const id = `add_${kind}`;
      const r = remembered(id);
      const into = face && face.body && kind !== "tube" && !partOf(face.object) ? face.body : null;
      const fields = shape.sizes(r);
      if (face) {
        fields.push({ name: "place", label: "Place it", type: "select", value: "face", remember: false, fresh: true,
          options: [["face", `On ${face.element} of ${label(face.object)}`], ["point", "At a position"]] });
      }
      fields.push({ name: "position", label: "Position", type: "point", value: at, remember: false, fresh: true,
        reset: face ? face.info.center.map(ui.round3) : null,
        note: face ? null : "Or pick a flat face in the 3D view to stand it on." });
      if (into) {
        fields.push({ name: "target", label: "As", type: "select", value: r.target || "new", when: (v) => v.place === "face",
          options: [["new", "A new part"], ["add", `Part of ${into.label}`], ["cut", `A cut in ${into.label}`]] });
      }
      if (kind !== "sphere") {
        fields.push({ name: "turn", label: "Turn", type: "number", unit: "°", value: 0, remember: false });
      }
      if (kind === "box") {
        fields.push({ name: "centered", label: "Centred on the position", type: "check", value: face ? true : !!r.centered,
          remember: !face, fresh: true });
      }
      if (face) {
        fields.push({ name: "inward", label: "Into the part", type: "check", value: false, remember: false,
          when: (v) => v.place === "face" && v.target !== "cut" });
      }
      const args = (v) => {
        const x = { kind };
        for (const f of shape.sizes(r)) x[f.name] = v[f.name];
        if (kind === "cone" && x.radius2 < 0) throw new Error("The top radius cannot be negative.");
        if (kind === "tube" && x.inner_radius >= x.radius) throw new Error("The inner radius must be smaller than the outer radius.");
        const on = face && v.place === "face";
        x.position = v.position;
        if (kind === "box") x.centered = !!v.centered;
        if (on) {
          x.on_face = `${face.object}:${face.element}`;
          if (v.target === "add" || v.target === "cut") Object.assign(x, { body: into.name, subtractive: v.target === "cut" });
          if (v.target !== "cut") x.inward = !!v.inward;
          if (v.turn) x.rotation_angle = v.turn;
        } else if (v.turn) Object.assign(x, { rotation_axis: [0, 0, 1], rotation_angle: v.turn });
        return x;
      };
      return { id, tool: "create_primitive", label: shape.label, icon: kind, why: null,
        title: face ? `Add a ${kind} on the picked face` : `Add a ${kind}`,
        form: { title: shape.label, subtitle: face ? `${face.element} of ${label(face.object)}` : "", fields, args, refill: true,
          submit: "Add", live: live("create_primitive", args) } };
    });
    return { name: "Add", compact: a.items.length > 0, commands };
  }

  // ------------------------------------------------------------------ Combine
  function combineGroup(a) {
    if (!a.objects.every((o) => o.solid || o.mesh)) return null;
    const list = solids(a);
    if (list.length < 2 || list.every(([n]) => partOf(n))) return null; // (two parts of an assembly are mated)
    const why = a.objects.some((o) => o.mesh) ? "Meshes cannot be combined; convert them to solids first"
      : list.some(([n]) => partOf(n)) ? "Parts of an assembly stay separate; combine the parts they are made from"
        : list.some(([n]) => row(n)) ? "Select the solids themselves, not their assembly" : null;
    const make = (id, operation, text, title, baseLabel) => {
      const fields = [{ name: "base", label: baseLabel, type: "select", value: list[0][0], options: list, remember: false }];
      const args = (v) => ({ operation, base: v.base, tools: list.map(([n]) => n).filter((n) => n !== v.base) });
      const told = (answer) => (answer.result.created || {}).warning || "";
      return { id, tool: "boolean", label: text, icon: id, why, title, closeOnChange: true,
        form: { title: text, subtitle: ui.names(list.map(([, l]) => l)), fields, args, live: live("boolean", args, told),
          note: "The solids are kept inside the result: change one and it follows." } };
    };
    return { name: "Combine", commands: [
      make("join", "union", "Join", "Make one solid of the selected solids", "First"),
      make("cut", "cut", "Cut", "Cut the other selected solids out of one of them", "Keep"),
      make("common", "intersection", "Common", "Keep only what the selected solids have in common", "First")] };
  }

  // ------------------------------------------------------------------ Arrange: move, pattern, mirror
  function arrangeGroup(a) {
    const one = a.one ? a.objects[0] : null;
    if (!one) return null;
    const where = one && partOf(one.name);
    const target = where ? where.part : one.name;
    const isAsm = !!row(one.name) && !where;
    const commands = [
      { id: "place", tool: "transform_object", label: "Move", icon: "place", why: null, active: !!(move && move.on),
        title: `Move or turn ${label(target)} with handles or numbers`,
        run: () => {
          if (move.on) { move.stop(); return; }
          if (host.showView) host.showView();
          move.start(target, label(target));
        } }];
    if (one.solid || one.mesh) {
      const r = remembered("pattern");
      const args = (v) => {
        const count = Math.round(v.count);
        if (!(count >= 2)) throw new Error("A pattern has two instances or more.");
        const grid = v.kind === "grid";
        const x = where ? { part: target, count } : { object: one.name, count, kind: v.kind === "circular" ? "polar" : "linear" };
        const unit = (k) => [0, 1, 2].map((i) => Number("xyz"[i] === k));
        if (v.kind === "circular") {
          Object.assign(x, { axis: where ? unit(v.axis) : v.axis, angle: v.angle, center: v.center });
          return x;
        }
        Object.assign(x, { spacing: v.spacing, direction: where ? unit(v.direction) : v.direction });
        if (grid) {
          const count2 = Math.round(v.count2);
          if (!(count2 >= 2)) throw new Error("A grid has two rows or more.");
          if (v.direction2 === v.direction) throw new Error("The rows need another direction than the columns.");
          Object.assign(x, { count2, spacing2: v.spacing2, direction2: where ? unit(v.direction2) : v.direction2 });
        }
        return x;
      };
      const tool = where ? "pattern_part" : "pattern";
      const line = (v) => v.kind !== "circular";
      const grid = (v) => v.kind === "grid";
      commands.push({ id: "pattern", tool, label: "Pattern", icon: "pattern",
        why: one.mesh ? "Meshes cannot be patterned; convert the mesh to a solid first" : isAsm ? "Select a part of the assembly" : null,
        title: "Repeat the part in a row, a grid or around an axis", closeOnChange: true,
        form: { title: "Pattern", subtitle: label(target), args, live: live(tool, args), fields: [
          { name: "kind", label: "Layout", type: "select", value: r.kind || "linear",
            options: [["linear", "In a row"], ["grid", "In a grid"], ["circular", "Around an axis"]] },
          { name: "count", label: "Count", type: "number", value: r.count ?? 3, positive: true },
          { name: "spacing", label: "Spacing", type: "number", unit: "mm", value: r.spacing ?? 30, when: line },
          { name: "direction", label: "Along", type: "select", value: r.direction || "x", options: AXES, when: line },
          { name: "count2", label: "Rows", type: "number", value: r.count2 ?? 2, positive: true, when: grid },
          { name: "spacing2", label: "Row spacing", type: "number", unit: "mm", value: r.spacing2 ?? 30, when: grid },
          { name: "direction2", label: "Rows along", type: "select", value: r.direction2 || "y", options: AXES, when: grid },
          { name: "axis", label: "Axis", type: "select", value: r.axis || "z", options: AXES, when: (v) => !line(v) },
          { name: "center", label: "Through", type: "point", value: [0, 0, 0], remember: false, when: (v) => !line(v) },
          { name: "angle", label: "Over", type: "number", unit: "°", value: r.angle ?? 360, when: (v) => !line(v) }],
        note: "The count includes the original." } });
      // mirror: across the picked flat face of the part itself, or a main plane
      const face = a.onlyFaces && a.faces.length === 1 && !one.mesh ? a.faces[0] : null;
      const info = face && host.viewer() && host.viewer().faceInfo(face.object, face.element);
      const own = info && info.planar ? face : null;
      const rm = remembered("mirror");
      const planes = [["YZ", "Left to right (YZ plane)"], ["XZ", "Front to back (XZ plane)"], ["XY", "Top to bottom (XY plane)"]];
      const pd = /^PartDesign::/.test(one.type) && one.type !== "PartDesign::Body";
      const margs = (v) => {
        const x = { object: one.name, kind: "mirror" };
        if (own && v.across === "face") x.mirror_face = own.element;
        else Object.assign(x, { plane: v.across === "face" ? "YZ" : v.across, center: v.center });
        if (!pd) x.join = !!v.join;
        return x;
      };
      commands.push({ id: "mirror", tool: "pattern", label: "Mirror", icon: "mirror",
        why: one.mesh ? "Meshes cannot be mirrored here; convert the mesh to a solid first"
          : where || isAsm ? "Mirror the part itself, then add its mirror image to the assembly" : null,
        title: "Make the mirror image of the part: across a plane, or across its picked flat face", closeOnChange: true,
        form: { title: "Mirror", subtitle: one.label, args: margs, live: live("pattern", margs), fields: [
          { name: "across", label: "Across", type: "select", value: own ? "face" : rm.across && rm.across !== "face" ? rm.across : "YZ",
            options: (own ? [["face", `The picked face (${own.element})`]] : []).concat(planes) },
          { name: "center", label: "Through", type: "point", value: [0, 0, 0], remember: false,
            when: (v) => v.across !== "face" && !pd },
          ...(pd ? [] : [{ name: "join", label: "Join with the original", type: "check", value: rm.join ?? false }])],
        note: own ? null : "Pick a flat face of the part first to mirror across it." } });
    }
    return { name: "Arrange", commands };
  }

  // ------------------------------------------------------------------ Mates
  /** What is picked for a mate: [{object, label, element}] on two different parts, in the order picked. */
  function references(a) {
    return a.items.filter((it) => partOf(it.object) && it.elements.length)
      .map((it) => ({ object: it.object, label: it.label, element: it.elements[it.elements.length - 1] }));
  }
  const refText = (r) => `${r.element} of ${r.label}`;
  const ref = (r) => `${r.object}:${r.element}`;
  const pairText = (list) => (list.length ? list.map(refText).join(" ↔ ") : "pick on two parts");

  /** The fields of a mate; ``j`` is the joint that is edited. */
  function mateFields(j) {
    const r = j || remembered("mate");
    const limits = (j && j.limits) || {};
    const has = (v, list) => list.includes(v.type);
    const fields = [
      { name: "type", label: "Joint", type: "select", value: (j ? j.type : r.type) || "fixed", options: TYPES },
      { name: "facing", label: "Facing", type: "select", value: (j && j.orientation) || "auto", remember: false,
        options: [["auto", "As they are now"], ["opposed", "Face to face"], ["aligned", "The same way"]],
        when: (v) => has(v, FACING), button: { label: "Flip", title: "Turn the second part round",
          next: (now) => ((now === "auto" ? st.facing : now) === "opposed" ? "aligned" : "opposed") } },
      { name: "offset", label: "Offset", type: "number", unit: "mm", value: (j && j.offset) || 0, remember: false,
        when: (v) => has(v, OFFSET) },
      { name: "distance", label: "Distance", type: "number", unit: "mm", value: (j && j.type === "distance" && j.offset) || 0,
        remember: false, when: (v) => v.type === "distance" },
      { name: "angle", label: "Angle", type: "number", unit: "°", value: (j && j.angle) || 0, remember: false,
        when: (v) => has(v, ["fixed", "slider"]) },
      { name: "limited", label: "Limit the motion", type: "check", value: Object.keys(limits).length > 0, remember: false,
        when: (v) => has(v, TURNS) || has(v, SLIDES) },
    ];
    for (const [name, text, unit, list] of [["min_angle", "Angle from", "°", TURNS], ["max_angle", "Angle to", "°", TURNS],
      ["min_length", "Travel from", "mm", SLIDES], ["max_length", "Travel to", "mm", SLIDES]]) {
      fields.push({ name, label: text, type: "number", unit, value: limits[name] ?? "", optional: true, remember: false,
        when: (v) => v.limited && has(v, list) });
    }
    return fields;
  }

  function mateValues(v) {
    const x = { type: v.type };
    if (v.facing !== undefined) x.orientation = v.facing;
    if (v.type === "distance") x.offset = v.distance;
    else if (v.offset !== undefined) x.offset = v.offset;
    if (v.angle !== undefined) x.angle = v.angle;
    for (const k of ["min_angle", "max_angle", "min_length", "max_length"]) if (v[k] !== undefined) x[k] = v[k];
    return x;
  }

  /** What the previewed mate does, in words; remembers how it faces for the Flip button. */
  function mateSays(answer) {
    const r = answer.result || {};
    st.facing = r.orientation || null;
    const at = r.position || {};
    const now = [at.length !== undefined ? `${ui.num(at.length, 2)} mm` : "", at.angle !== undefined ? `${ui.num(at.angle, 1)}°` : ""]
      .filter(Boolean).join(", ");
    return [now && `The joint is at ${now} now; its limits count from the same zero.`, r.warning && "Another joint already holds some of this."]
      .filter(Boolean).join(" ");
  }

  /** While a mate's form is open, a click picks a reference: one on each of two parts. */
  function pickMates(on) {
    const v = host.viewer();
    if (!v) return;
    v.onPick = !on ? null : (o, element, point) => {
      const mine = partOf(o.name);
      if (!mine || !element) { host.toast("Pick a face or an edge of a part in the assembly.", "info"); return true; }
      const used = [...v.selected.keys()].filter((n) => partOf(n));
      const same = used.find((n) => partOf(n).part === mine.part);
      for (const n of [...v.selected.keys()]) { // one element on each part; a third part takes the second's place
        if (!used.includes(n) || n === same || (!same && used.length > 1 && n === used[used.length - 1])) v.selected.delete(n);
      }
      v.selected.set(o.name, { label: o.label, elements: new Set([element]), points: new Map(point ? [[element, point]] : []) });
      v.picked(o.name, element);
      v.emitSelection();
      v.render();
      return true;
    };
  }

  /** The joint form's picks: two new references for the joint, shown marked; the joint stays selected. */
  function pickForJoint(on, rerun) {
    const v = host.viewer();
    if (!v) return;
    const marks = () => {
      const m = {};
      for (const p of st.picks) m[p.object] = [p.element];
      v.setMarks(m);
    };
    if (!on) { st.picks = []; v.onPick = null; v.setMarks(null); return; }
    v.onPick = (o, element) => {
      const mine = partOf(o.name);
      if (!mine || !element) return true;
      st.picks = st.picks.filter((p) => partOf(p.object).part !== mine.part).slice(-1);
      st.picks.push({ object: o.name, label: o.label, element });
      marks();
      rerun();
      return true;
    };
  }

  function matesGroup(a, asm) {
    const commands = [];
    const byName = asm && row(asm.name);
    const any = byName || st.assemblies.find((x) => x.parts.length > 1) || st.assemblies[0] || null;
    const list = a.items.length && a.objects.every((o) => o.solid || o.mesh) ? solids(a) : [];
    const loose = list.filter(([n]) => !partOf(n) && !row(n));
    if (!any) {
      if (loose.length < 2) return null; // (one part is no assembly)
      commands.push({ id: "assembly_new", tool: "create_assembly", label: "Assembly", icon: "assembly", why: null,
        title: `Put ${ui.names(loose.map(([, l]) => l))} into an assembly, to mate them with joints`,
        run: () => simple("assembly_new", "create_assembly", { label: "Assembly", parts: loose.map(([n]) => n) },
          "Assembly made; its first part is grounded. Now mate the parts: pick a face on each.") });
      return { name: "Mates", commands };
    }
    const shownAs = asm && asm.layout !== "assembled" ? "Click Assemble first: the parts are shown apart" : null;
    if (loose.length === 1 && a.items.length === 1) {
      commands.push({ id: "assembly_add", tool: "add_part", label: "Add part", icon: "addpart", why: shownAs,
        title: `Put ${loose[0][1]} into ${any.label}`,
        run: () => simple("assembly_add", "add_part", { source: loose[0][0], assembly: any.name }, `${loose[0][1]} is in ${any.label}.`) });
    }
    const refs = references(a);
    const args = (v) => {
      if (refs.length < 2) throw new Error(refs.length ? "Now pick a face or an edge on the other part." : "Pick a face or an edge on each of two parts.");
      const [first, second] = refs.slice(0, 2);
      return Object.assign({ a: ref(first), b: ref(second) }, mateValues(v));
    };
    const show = live("add_joint", args, mateSays);
    commands.push({ id: "mate", tool: "add_joint", label: "Mate", icon: "mate",
      why: shownAs || (any.parts.length < 2 ? "The assembly needs two parts: select a part and add it" : null),
      title: "Join two parts at a face, edge or axis picked on each",
      form: { title: "Mate", subtitle: pairText(refs), fields: mateFields(null), args, submit: "Mate",
        note: "Pick where the parts meet: two flat faces, or two round edges or holes for a common axis. The second part comes to the first.",
        live: (v, say, applied) => {
          const open = ui.formOpen("mate");
          pickMates(open);
          if (!open) st.facing = null;
          show(v, say, applied);
        },
        done: (res) => host.toast(`${TYPE_NAMES[res.result.type] || "Joint"} joint added.`, "ok") } });
    const mine = a.one && partOf(a.one.object);
    if (mine) {
      const fixed = mine.asm.grounded.includes(mine.part);
      commands.push({ id: "ground", tool: "edit_part", label: fixed ? "Unground" : "Ground", icon: "ground", why: null, active: fixed,
        title: fixed ? `Let ${label(mine.part)} move` : `Fix ${label(mine.part)} in place; the others move to it`,
        run: () => simple("ground", "edit_part", { part: mine.part, assembly: mine.asm.name, grounded: !fixed },
          `${label(mine.part)} is ${fixed ? "free to move" : "fixed in place"}.`) });
    }
    const count = st.assemblies.reduce((n, x) => n + x.joints.length, 0);
    commands.push({ id: "joints", label: "Joints", icon: "joints", why: count ? null : "There are no joints yet",
      active: st.showJoints && count > 0, title: "Show the joints in the 3D view; click one to edit or delete it",
      run: () => {
        st.showJoints = !st.showJoints;
        try { localStorage.setItem(SHOW_KEY, st.showJoints ? "1" : "0"); } catch (_) { /* private mode */ }
        drawMarkers();
        ui.render();
      } });
    return { name: "Mates", commands };
  }

  /** The commands for a selected joint. */
  function jointGroup({ asm, j }, all) {
    const only = j.editable ? null : j.error ? `It cannot be edited: ${j.error}. Delete it and mate the parts again`
      : `Ask the copilot to change a ${(TYPE_NAMES[j.type] || j.type).toLowerCase()} joint`;
    const args = (v) => {
      const x = Object.assign({ joint: j.name, assembly: asm.name }, mateValues(v));
      if (x.type === j.type) delete x.type;
      if (x.orientation === j.orientation && !st.picks.length) delete x.orientation;
      if (st.picks.length === 1) throw new Error("Now pick a face or an edge on the other part.");
      if (st.picks.length === 2) Object.assign(x, { a: ref(st.picks[0]), b: ref(st.picks[1]) });
      x.clear_limits = true; // then those that are filled in
      return x;
    };
    const show = live("edit_joint", args, mateSays);
    const note = (answer) => host.toast(answer, "ok");
    const commands = [
      { id: "joint_edit", tool: "edit_joint", label: "Edit", icon: "editjoint", why: only, closeOnChange: true,
        title: `Change ${j.label}: its type, offset, facing and limits`,
        form: { title: j.label, subtitle: `${j.a_label} ↔ ${j.b_label}`, fields: mateFields(j), args,
          note: "To move the joint, pick a new face or edge on each part.",
          live: (v, say, applied) => {
            const open = ui.formOpen("joint_edit");
            if (open !== !!(host.viewer() && host.viewer().onPick)) pickForJoint(open, () => show(st.last, say));
            st.last = v;
            if (open && v && !st.facing) st.facing = j.orientation || null;
            if (!open) st.facing = null;
            show(v, say, applied);
          },
          done: () => note(`${j.label} changed.`) } },
      { id: "joint_flip", tool: "edit_joint", label: "Flip", icon: "flip",
        why: only || (j.orientation ? null : `A ${j.type} joint has no facing`), title: "Turn the second part round",
        run: () => simple("joint_flip", "edit_joint", { joint: j.name, assembly: asm.name,
          orientation: j.orientation === "opposed" ? "aligned" : "opposed" }, `${j.label} flipped.`) },
      { id: "joint_suppress", tool: "edit_joint", label: j.suppressed ? "Activate" : "Suppress",
        icon: j.suppressed ? "unsuppress" : "suppress", why: j.error ? only : null,
        title: j.suppressed ? `Let ${j.label} hold the parts again` : `Let the parts go without deleting ${j.label}`,
        run: () => simple("joint_suppress", "edit_joint", { joint: j.name, assembly: asm.name, suppressed: !j.suppressed },
          `${j.label} is ${j.suppressed ? "active again" : "suppressed: its parts can be moved freely"}.`) },
    ];
    const remove = all.flatMap((g) => g.commands).find((c) => c.id === "delete");
    if (remove) commands.push(remove);
    return { name: "Joint", commands };
  }

  async function simple(id, tool, args, ok) {
    ui.running(id);
    try {
      await ui.exec(tool, args);
      host.toast(ok, "ok", 6000);
    } catch (err) {
      host.toast(err.message, "error", 9000);
    } finally {
      ui.running(null);
    }
  }

  // ------------------------------------------------------------------ the ribbon's groups
  /** The ribbon's groups (``list``, ribbon.js) with these added, for the selection ``a``. */
  function groups(list, a, asm) {
    const picked = a.whole && a.one && joint(a.one.object);
    if (picked) {
      const keep = list.filter((g) => ["Assembly", "Copilot"].includes(g.name));
      return [jointGroup(picked, list), matesGroup({ ...a, items: [], objects: [], one: null }, asm), ...keep].filter(Boolean);
    }
    const mates = matesGroup(a, asm);
    if (!a.items.length) return [addGroup(a), ...list, mates].filter(Boolean);
    const sketch = a.objects.some((o) => o.sketch);
    const own = sketch ? [] : [combineGroup(a), arrangeGroup(a)];
    const at = list.findIndex((g) => g.name === "Part");
    const k = at < 0 ? list.length : at;
    const end = list.findIndex((g) => g.name === "Inspect");
    const e = end < 0 ? list.length : end;
    const inside = a.items.some((it) => partOf(it.object)); // (many commands already; nothing stands on an instance)
    return [...list.slice(0, k), ...own, ...list.slice(k, e), mates, ...list.slice(e), inside ? null : addGroup(a)].filter(Boolean);
  }

  /** For the command palette: the same commands, found by name. */
  function searchCommands() {
    if (!ui) return [];
    const run = (id) => () => { if (host.showView) host.showView(); window.CopilotRibbon.open(id); };
    const now = (id) => {
      const b = host.root.querySelector(`[data-command="${id}"]`);
      return !b ? "missing" : b.getAttribute("aria-disabled") === "true" ? (b.title.split(". ").pop() || "").replace(/\.$/, "") : null;
    };
    const out = [];
    const add = (id, title, detail, keywords, missing) => {
      const why = now(id);
      const clear = why === "missing" && !missing; // offered when nothing is selected
      out.push({ id: `build-${id}`, title, detail, keywords, why: why === "missing" ? missing : why,
        run: () => { if (clear && host.viewer()) host.viewer().clearSelection(); run(id)(); } });
    };
    for (const [kind, s] of Object.entries(SHAPES)) {
      add(`add_${kind}`, `Add a ${s.label.toLowerCase()}…`, "Type its sizes; stands on the picked face, or at a position",
        ["add", "create", "new", "shape", "primitive", "solid", kind, ...(kind === "tube" ? ["pipe", "ring", "hollow"] : [])],
        null);
    }
    const solid = "Select the solids first (Shift-click for more)";
    add("join", "Join solids…", "Make one solid of the selected ones", ["join", "union", "fuse", "merge", "add", "boolean", "combine"], solid);
    add("cut", "Cut solids…", "Cut the other selected solids out of one", ["cut", "subtract", "difference", "boolean", "combine"], solid);
    add("common", "Common part of solids…", "Keep what the selected solids share", ["common", "intersect", "intersection", "boolean"], solid);
    add("place", "Move or turn a part", "With handles in the 3D view, or typed values",
      ["move", "rotate", "turn", "translate", "drag", "position", "place", "handles", "gizmo", "triad"], "Select a part first");
    add("pattern", "Pattern…", "Repeat the selected part in a row, a grid or around an axis",
      ["pattern", "array", "repeat", "copy", "linear", "circular", "polar", "grid"], "Select a part first");
    add("mirror", "Mirror…", "The mirror image of the selected part", ["mirror", "reflect", "symmetry", "flip"], "Select a part first");
    add("assembly_new", "Make an assembly of the selected parts", "To mate them with joints", ["assembly", "group", "parts"],
      st.assemblies.length ? "The model has an assembly already" : "Select two or more parts first");
    add("mate", "Mate two parts…", "Pick a face or an edge on each: fixed, revolute, slider, cylindrical, ball, distance",
      ["mate", "joint", "constraint", "assemble", "connect", "fixed", "revolute", "hinge", "slider", "ball", "distance"],
      "Make an assembly first: select its parts");
    add("joints", st.showJoints ? "Hide the joints" : "Show the joints", "In the 3D view", ["joints", "mates", "show", "hide"],
      "The model has no assembly");
    return out;
  }

  // ------------------------------------------------------------------ the joints in the view
  /** The model changed: read the joints again. */
  async function modelChanged() {
    if (!ui) return;
    const pid = host.projectId();
    const seq = ++st.seq;
    if (pid !== st.pid) { st.assemblies = []; st.pid = pid; if (move) move.stop(); drawMarkers(); }
    if (!pid) return;
    let data;
    try {
      data = await host.api("GET", `/api/projects/${pid}/joints`);
    } catch (_) {
      return; // (the joints are an extra; the next change asks again)
    }
    if (seq !== st.seq || host.projectId() !== pid) return;
    if (JSON.stringify(data.assemblies) === JSON.stringify(st.assemblies)) return;
    st.assemblies = data.assemblies || [];
    drawMarkers();
    ui.render();
  }

  function drawMarkers() {
    const v = host && host.viewer();
    if (!v) return;
    if (!st.layer) {
      st.layer = host.h("div", { class: "joint-layer" });
      v.container.append(st.layer);
      v.onOverlay = placeMarkers;
    }
    st.layer.textContent = "";
    st.markers = [];
    for (const asm of st.assemblies) {
      if (!asm.shown) continue;
      for (const j of asm.joints) {
        if (!j.point) continue;
        const name = `${j.label} (${(TYPE_NAMES[j.type] || j.type).toLowerCase()} joint, ${j.a_label} to ${j.b_label})`;
        const b = host.h("button", { type: "button", class: `joint-mark${j.suppressed ? " off" : ""}`, title: name, "aria-label": name,
          text: GLYPHS[j.type] || "◆", onclick: (e) => { e.stopPropagation(); v.selectObject(j.name, j.label, false); } });
        st.layer.append(b);
        st.markers.push({ j, el: b });
      }
    }
    v.render();
  }

  /** Called with every picture: each button goes where its joint is; joints at one place side by side. */
  function placeMarkers(m) {
    const v = host.viewer();
    const show = !!m && st.showJoints && !v.measure.on && !v.interaction && !v.poses && !(v.preview && v.preview.hidden.size);
    st.layer.hidden = !show;
    if (!show) return;
    const taken = new Map();
    for (const { j, el } of st.markers) {
      const p = v.project(j.point, m);
      const on = !!p && p[0] > 0 && p[1] > 0 && p[0] < v.canvas.clientWidth && p[1] < v.canvas.clientHeight;
      el.hidden = !on;
      if (!on) continue;
      const cell = `${Math.round(p[0] / 12)}:${Math.round(p[1] / 12)}`;
      const n = taken.get(cell) || 0;
      taken.set(cell, n + 1);
      el.style.transform = `translate(${(p[0] + n * 22 - 10).toFixed(1)}px, ${(p[1] - 10).toFixed(1)}px)`;
      const sel = v.selected.has(j.name);
      if (el.classList.contains("on") !== sel) el.classList.toggle("on", sel);
    }
  }

  function editJoint(j) {
    const v = host.viewer();
    if (!v) return;
    if (!v.isSelected(j.name, null)) v.selectObject(j.name, j.label, false);
    window.CopilotRibbon.open("joint_edit");
  }

  function init(u) {
    ui = u;
    host = u.host;
    Object.assign(u.ICONS, ICONS);
    try { st.showJoints = localStorage.getItem(SHOW_KEY) !== "0"; } catch (_) { /* private mode */ }
    preview = new window.CopilotPreviewer(host);
    move = new window.CopilotMoveTool({ h: host.h, api: host.api, toast: host.toast, exec: ui.exec, projectId: host.projectId,
      viewer: host.viewer, preview, parseLength: ui.parseLength, toggleHandsOn: host.toggleHandsOn, editJoint,
      changed: () => ui.render() });
  }

  window.CopilotBuild = { init, groups, searchCommands, modelChanged, state: () => st, moveTool: () => move };
})();
