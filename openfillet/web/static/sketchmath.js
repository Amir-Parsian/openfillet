/* OpenFillet sketch editor: the geometry behind the pointer (no DOM; tests/js/sketchmath.test.js).
 *
 * What the pointer is near, what it snaps to and which constraints follow from that, which constraints
 * suit a selection, where a dimension is drawn, and what a typed value means. It only proposes: FreeCAD's
 * solver, behind the server's sketch session, decides what the sketch is.
 *
 * Geometry as the server sends it: {i, kind, p, x}, with p: line [x1, y1, x2, y2]; circle [cx, cy, r];
 * arc [cx, cy, r, start angle, end angle] (radians, counter-clockwise); point [x, y]; curve [[x, y], ...].
 * i is the index, below -2 for the model's edges; -1 is the x axis, -2 the y axis, and point 1 of -1 the
 * origin. Points of geometry: 1 start, 2 end, 3 centre; 0 is the curve itself.
 */
"use strict";

(() => {
  const TAU = 2 * Math.PI;
  const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
  const mod = (a, n) => ((a % n) + n) % n;
  const polar = (c, r, a) => [c[0] + r * Math.cos(a), c[1] + r * Math.sin(a)];
  const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
  const AXES = [{ i: -1, kind: "axis", p: [1, 0] }, { i: -2, kind: "axis", p: [0, 1] }];
  const isRound = (g) => g.kind === "circle" || g.kind === "arc";

  function points(g) {
    const p = g.p;
    switch (g.kind) {
      case "line": return [{ pos: 1, at: [p[0], p[1]] }, { pos: 2, at: [p[2], p[3]] }];
      case "circle": return [{ pos: 3, at: [p[0], p[1]] }];
      case "arc": return [{ pos: 1, at: polar(p, p[2], p[3]) }, { pos: 2, at: polar(p, p[2], p[4]) }, { pos: 3, at: [p[0], p[1]] }];
      case "point": return [{ pos: 1, at: [p[0], p[1]] }];
      case "curve": return [{ pos: 1, at: p[0] }, { pos: 2, at: p[p.length - 1] }];
      default: return [];
    }
  }
  function pointOf(g, pos) {
    if (g.i === -1) return [0, 0];
    const found = points(g).find((x) => x.pos === pos);
    return found ? found.at : null;
  }

  function onSegment(a, b, q) {
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const l2 = dx * dx + dy * dy;
    const t = l2 ? Math.max(0, Math.min(1, ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / l2)) : 0;
    return [a[0] + t * dx, a[1] + t * dy];
  }
  const within = (g, angle) => mod(angle - g.p[3], TAU) <= mod(g.p[4] - g.p[3], TAU) + 1e-9;

  /** The point of a curve nearest to q. */
  function closest(g, q) {
    const p = g.p;
    if (g.kind === "axis") return g.i === -1 ? [q[0], 0] : [0, q[1]];
    if (g.kind === "line") return onSegment([p[0], p[1]], [p[2], p[3]], q);
    if (g.kind === "point") return [p[0], p[1]];
    if (isRound(g)) {
      const a = Math.atan2(q[1] - p[1], q[0] - p[0]);
      if (g.kind === "circle" || within(g, a)) return polar(p, p[2], a);
      const [s, e] = points(g);
      return dist(s.at, q) < dist(e.at, q) ? s.at : e.at;
    }
    let best = p[0];
    for (let k = 1; k < p.length; k += 1) {
      const c = onSegment(p[k - 1], p[k], q);
      if (dist(c, q) < dist(best, q)) best = c;
    }
    return best;
  }

  /** What is under the pointer: {g, pos} (points before curves), or null. `list`: geometry to look at. */
  function hit(list, q, tol, axes = true) {
    let best = null;
    const take = (g, pos, d) => { if (d <= tol && (!best || d < best.d - 1e-12)) best = { g, pos, d }; };
    for (const g of list) for (const x of points(g)) take(g.i, x.pos, dist(x.at, q));
    if (axes) take(-1, 1, Math.hypot(q[0], q[1]));
    if (best) return { g: best.g, pos: best.pos };
    for (const g of list) if (g.kind !== "point") take(g.i, 0, dist(closest(g, q), q));
    if (!best && axes) for (const g of AXES) take(g.i, 0, dist(closest(g, q), q));
    return best && { g: best.g, pos: best.pos };
  }

  // ------------------------------------------------------------------ snapping
  /** What a new point at q snaps to: {at, kind, bind}. kind: "point", "mid", "curve", "edge-point", "grid"
   *  or "". bind describes the constraint that follows (see constraint()); null for the grid or nothing.
   *  skip(g, pos): things to leave out (what is being dragged). passive: points to snap to without a
   *  constraint (corners of the model behind the sketch). */
  function snap(list, q, { tol, grid = 0, skip = null, passive = [], off = false } = {}) {
    if (off) return { at: q.slice(), kind: "", bind: null };
    let best = null;
    const near = (at, kind, bind, limit = tol) => {
      const d = dist(at, q);
      if (d <= limit && (!best || d < best.d - 1e-9)) best = { d, at, kind, bind };
    };
    const left = (g, pos) => skip && skip(g, pos);
    for (const g of list) for (const x of points(g)) if (!left(g.i, x.pos)) near(x.at, "point", { on: "point", g: g.i, pos: x.pos });
    near([0, 0], "point", { on: "point", g: -1, pos: 1 });
    if (!best) {
      for (const g of list) {
        if (g.kind === "line" && !left(g.i, 0)) near(mid([g.p[0], g.p[1]], [g.p[2], g.p[3]]), "mid", { on: "mid", g: g.i });
      }
      for (const at of passive) near(at, "edge-point", null);
    }
    if (!best) for (const g of list) if (g.kind !== "point" && !left(g.i, 0)) near(closest(g, q), "curve", { on: "curve", g: g.i });
    if (!best) for (const g of AXES) near(closest(g, q), "curve", { on: "curve", g: g.i });
    if (best && best.kind === "curve" && best.bind.g < 0 && best.bind.g > -3 && grid) {  // along an axis: on the grid
      best.at = best.at.map((v) => Math.round(v / grid) * grid);
    }
    if (best) return { at: best.at, kind: best.kind, bind: best.bind };
    if (grid) return { at: q.map((v) => Math.round(v / grid) * grid + 0), kind: "grid", bind: null };
    return { at: q.slice(), kind: "", bind: null };
  }

  /** The constraint that holds point `pos` of geometry `g` where it snapped to. */
  function constraint(bind, g, pos) {
    if (!bind) return null;
    if (bind.on === "point") return { type: "Coincident", args: [g, pos, bind.g, bind.pos] };
    if (bind.on === "mid") return { type: "Symmetric", args: [bind.g, 1, bind.g, 2, g, pos] };
    return { type: "PointOnObject", args: [g, pos, bind.g] };
  }

  /** The direction a line leaves geometry `g` at its end `pos` (unit vector along which the curve goes on). */
  function leaving(g, pos) {
    const p = g.p;
    if (g.kind === "line") {
      const l = dist([p[0], p[1]], [p[2], p[3]]) || 1;
      const s = pos === 2 ? 1 : -1;
      return [(s * (p[2] - p[0])) / l, (s * (p[3] - p[1])) / l];
    }
    if (g.kind === "arc" && pos !== 3) {
      const a = pos === 2 ? p[4] : p[3];
      return pos === 2 ? [-Math.sin(a), Math.cos(a)] : [Math.sin(a), -Math.cos(a)];
    }
    return null;
  }

  /** A line from `from` to the snapped pointer `s`: make it horizontal, vertical, or (from the end of
   *  another curve, `start` = {g: geometry, pos}) tangent or perpendicular when it nearly is.
   *  Returns {at, rule}: rule "Horizontal", "Vertical", "Tangent", "Perpendicular" or null. */
  function straighten(from, s, { start = null, list = [], tol = 3, grid = 0 } = {}) {
    const d = [s.at[0] - from[0], s.at[1] - from[1]];
    const len = Math.hypot(d[0], d[1]);
    if (len < 1e-9) return { at: s.at, rule: null };
    const rays = [["Horizontal", [1, 0]], ["Vertical", [0, 1]]];
    const along = start && leaving(start.g, start.pos);
    if (along && start.g.kind === "arc") rays.unshift(["Tangent", along]);  // first: on from an arc, smooth matters most
    else if (along) rays.push(["Perpendicular", [-along[1], along[0]]]);
    const fixed = s.kind === "point" || s.kind === "mid" || s.kind === "edge-point";
    const limit = fixed ? 1e-4 : tol;
    let best = null;
    for (const [rule, u] of rays) {
      const dot = (d[0] * u[0] + d[1] * u[1]) / len;
      if (rule === "Tangent" && dot < 0) continue;
      const off = (Math.acos(Math.min(1, Math.abs(dot))) * 180) / Math.PI;
      if (off <= limit && (!best || off < best.off - 1e-6)) best = { rule, u, off, t: dot * len };
    }
    if (!best) return { at: s.at, rule: null };
    if (fixed) return { at: s.at, rule: best.rule };
    let t = best.t;
    if (s.kind === "curve") {  // to where the straightened line meets the curve
      const g = s.bind.g < 0 && s.bind.g > -3 ? AXES[-s.bind.g - 1] : list.find((x) => x.i === s.bind.g);
      const line = g && (g.kind === "axis" ? [[0, 0], g.p] : g.kind === "line" ? [[g.p[0], g.p[1]], [g.p[2] - g.p[0], g.p[3] - g.p[1]]] : null);
      if (!line) return { at: s.at, rule: null };
      const [o, v] = line;
      const det = best.u[0] * v[1] - best.u[1] * v[0];
      if (Math.abs(det) < 1e-9) return { at: s.at, rule: null, lies: true };
      t = ((o[0] - from[0]) * v[1] - (o[1] - from[1]) * v[0]) / det;
    } else if (grid && best.rule !== "Horizontal" && best.rule !== "Vertical") t = Math.round(t / grid) * grid || t;
    return { at: [from[0] + best.u[0] * t, from[1] + best.u[1] * t], rule: best.rule };
  }

  /** The grid step (mm) for a scale (px per mm): 1, 2 or 5 times a power of ten, at least `px` apart. */
  function gridStep(scale, px = 10) {
    const raw = px / scale;
    const power = 10 ** Math.floor(Math.log10(raw));
    const m = raw / power;
    return power * (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10);
  }

  // ------------------------------------------------------------------ shapes
  /** The arc through three points: {center, radius, start_angle, end_angle (degrees), swapped}; swapped:
   *  it starts at `b` (a sketch counts arcs counter-clockwise). Null when they are on one line. */
  function arcThrough(a, b, via) {
    const d = 2 * (a[0] * (b[1] - via[1]) + b[0] * (via[1] - a[1]) + via[0] * (a[1] - b[1]));
    if (Math.abs(d) < 1e-9 * Math.max(1, dist(a, b) ** 2)) return null;
    const s = [a, b, via].map((p) => p[0] * p[0] + p[1] * p[1]);
    const c = [(s[0] * (b[1] - via[1]) + s[1] * (via[1] - a[1]) + s[2] * (a[1] - b[1])) / d,
      (s[0] * (via[0] - b[0]) + s[1] * (a[0] - via[0]) + s[2] * (b[0] - a[0])) / d];
    const angle = (p) => Math.atan2(p[1] - c[1], p[0] - c[0]);
    const swapped = mod(angle(via) - angle(a), TAU) > mod(angle(b) - angle(a), TAU);
    const [s1, e1] = swapped ? [angle(b), angle(a)] : [angle(a), angle(b)];
    return { center: c, radius: dist(c, a), start_angle: (s1 * 180) / Math.PI, end_angle: (e1 * 180) / Math.PI, swapped };
  }

  /** The arc from a to b that leaves a in direction u (a unit vector), as a point it passes through. */
  function tangentVia(a, b, u) {
    const w = [b[0] - a[0], b[1] - a[1]];
    const n = [-u[1], u[0]];
    const side = w[0] * n[0] + w[1] * n[1];
    if (Math.abs(side) < 1e-9) return null;
    const r = (w[0] * w[0] + w[1] * w[1]) / (2 * side);
    const c = [a[0] + n[0] * r, a[1] + n[1] * r];
    const from = Math.atan2(a[1] - c[1], a[0] - c[0]);
    const to = Math.atan2(b[1] - c[1], b[0] - c[0]);
    const sweep = r > 0 ? mod(to - from, TAU) : -mod(from - to, TAU);
    return polar(c, Math.abs(r), from + sweep / 2);
  }

  function rectangle(a, b) {
    return { type: "rectangle", corner: [Math.min(a[0], b[0]), Math.min(a[1], b[1])], width: Math.abs(b[0] - a[0]), height: Math.abs(b[1] - a[1]) };
  }
  /** Which line of the rectangle (bottom, right, top, left) starts at the corner nearest to q. */
  function cornerLine(r, q) {
    const right = q[0] > r.corner[0] + r.width / 2;
    const top = q[1] > r.corner[1] + r.height / 2;
    return right ? (top ? 2 : 1) : top ? 3 : 0;
  }

  // ------------------------------------------------------------------ constraints for a selection
  const LABELS = { Coincident: "Coincident", Horizontal: "Horizontal", Vertical: "Vertical", Parallel: "Parallel",
    Perpendicular: "Perpendicular", Tangent: "Tangent", Equal: "Equal", Symmetric: "Symmetric", Block: "Fix",
    Distance: "Length or distance", DistanceX: "Horizontal distance", DistanceY: "Vertical distance", Angle: "Angle",
    Radius: "Radius", Diameter: "Diameter" };
  const NEEDS = {
    Coincident: "Pick two points, or a point and a curve", Horizontal: "Pick lines, or two points",
    Vertical: "Pick lines, or two points", Parallel: "Pick two or more lines", Perpendicular: "Pick two lines, or a line and a circle or arc",
    Tangent: "Pick two curves, one of them a circle or an arc", Equal: "Pick two or more lines, or circles and arcs",
    Symmetric: "Pick two points and then a line or a point to mirror them about, or a line and a point for its middle", Block: "Pick curves to fix in place",
    Distance: "Pick a line, two points, a point and a line, or two parallel lines", DistanceX: "Pick a line or two points",
    DistanceY: "Pick a line or two points", Angle: "Pick one or two lines", Radius: "Pick circles or arcs", Diameter: "Pick circles or arcs",
  };
  const DIMENSIONS = ["Distance", "DistanceX", "DistanceY", "Angle", "Radius", "Diameter"];

  const angleOf = (v) => (Math.atan2(v[1], v[0]) * 180) / Math.PI;
  const along = (g) => (g.kind === "axis" ? g.p : [g.p[2] - g.p[0], g.p[3] - g.p[1]]);

  /** Two lines as the angle constraint takes them: measured at the corner they share or come closest to,
   *  between the two arms seen from there, always less than 180°. */
  function angleBetween(a, b) {
    const ends = (g) => (g.kind === "axis" ? [{ pos: 0, at: [0, 0] }] : points(g));
    const arm = (g, end) => { const v = along(g); return end.pos === 2 ? [-v[0], -v[1]] : v; };
    let best = null;
    for (const x of ends(a)) for (const y of ends(b)) {
      const d = dist(x.at, y.at);
      if (!best || d < best.d - 1e-9) best = { d, x, y };
    }
    let first = { g: a, end: best.x }, second = { g: b, end: best.y };
    let value = mod(angleOf(arm(b, best.y)) - angleOf(arm(a, best.x)), 360);
    if (value > 180) { [first, second] = [second, first]; value = 360 - value; }
    const args = first.end.pos && second.end.pos ? [first.g.i, first.end.pos, second.g.i, second.end.pos] : [first.g.i, second.g.i];
    return { args, value };
  }

  /** The constraints `type` adds for the selection [{g, pos}]: {items: [{type, args}]} (a dimension's args
   *  end with what it measures now), or {why}: what to pick instead. `get(i)` finds geometry, axes too. */
  function choice(type, sel, get) {
    const no = { why: NEEDS[type] };
    const pts = sel.filter((s) => s.pos).map((s) => ({ ...s, at: pointOf(get(s.g), s.pos) }));
    const curves = sel.filter((s) => !s.pos).map((s) => get(s.g)).filter(Boolean);
    if (curves.length + pts.length !== sel.length || !sel.length || pts.some((p) => !p.at)) return no;
    const lines = curves.filter((g) => g.kind === "line" || g.kind === "axis");
    const round = curves.filter(isRound);
    const allLines = !pts.length && lines.length === curves.length;
    const allRound = !pts.length && round.length === curves.length;
    const moves = (...ids) => ids.some((i) => i >= 0);
    const ok = (items) => (items.every((x) => x.ok !== false) && items.length ? { items } : no);
    const one = (args, free = true) => ({ type, args, ok: free ? undefined : false });
    switch (type) {
      case "Coincident":
        if (pts.length >= 2 && !curves.length) {
          const base = pts.find((p) => p.g < 0) || pts[0];
          return ok(pts.filter((p) => p !== base).map((p) => one([p.g, p.pos, base.g, base.pos], moves(p.g, base.g))));
        }
        if (pts.length === 1 && curves.length === 1 && curves[0].i !== pts[0].g && curves[0].kind !== "point") {
          return ok([{ type: "PointOnObject", args: [pts[0].g, pts[0].pos, curves[0].i], ok: moves(pts[0].g, curves[0].i) ? undefined : false }]);
        }
        return no;
      case "Horizontal": case "Vertical":
        if (pts.length === 2 && !curves.length) return ok([one([pts[0].g, pts[0].pos, pts[1].g, pts[1].pos], moves(pts[0].g, pts[1].g))]);
        return allLines && curves.every((g) => g.i >= 0) ? ok(curves.map((g) => one([g.i]))) : no;
      case "Parallel":
        return allLines && lines.length > 1 ? ok(lines.slice(1).map((g) => one([lines[0].i, g.i], moves(lines[0].i, g.i)))) : no;
      case "Equal": {
        if (!(allLines || allRound) || curves.length < 2 || curves.some((g) => g.kind === "axis")) return no;
        return ok(curves.slice(1).map((g) => one([curves[0].i, g.i], moves(curves[0].i, g.i))));
      }
      case "Perpendicular": case "Tangent": {
        if (pts.length || curves.length !== 2) return no;
        const [a, b] = curves;
        if (type === "Tangent" && allLines) return no;
        if (type === "Perpendicular" && !lines.length) return no;
        return ok([one([a.i, b.i], moves(a.i, b.i))]);
      }
      case "Symmetric": {
        const line = lines.length === 1 && curves.length === 1 ? lines[0] : null;
        if (pts.length === 1 && line && line.kind === "line" && pts[0].g !== line.i) {  // the point is the line's middle
          return ok([one([line.i, 1, line.i, 2, pts[0].g, pts[0].pos], moves(line.i, pts[0].g))]);
        }
        const [a, b, c] = pts;
        if (pts.length === 2 && line) return ok([one([a.g, a.pos, b.g, b.pos, line.i], moves(a.g, b.g, line.i))]);
        if (pts.length === 3 && !curves.length) return ok([one([a.g, a.pos, b.g, b.pos, c.g, c.pos], moves(a.g, b.g, c.g))]);
        return no;
      }
      case "Block": return !pts.length && curves.every((g) => g.i >= 0) ? ok(curves.map((g) => one([g.i]))) : no;
      case "Radius": case "Diameter":
        return allRound && curves.every((g) => g.i >= 0) ? ok(round.map((g) => one([g.i, g.p[2] * (type === "Radius" ? 1 : 2)]))) : no;
      case "Angle": {
        if (!allLines || curves.length > 2) return no;
        if (curves.length === 1) return curves[0].i >= 0 ? ok([one([curves[0].i, mod(angleOf(along(curves[0])) + 180, 360) - 180])]) : no;
        const { args, value } = angleBetween(curves[0], curves[1]);
        return ok([one([...args, value], moves(curves[0].i, curves[1].i))]);
      }
      case "Distance":
        if (pts.length === 2 && !curves.length) {
          return ok([one([pts[0].g, pts[0].pos, pts[1].g, pts[1].pos, dist(pts[0].at, pts[1].at)], moves(pts[0].g, pts[1].g))]);
        }
        if (pts.length === 1 && allLinesWith(lines, curves, 1)) return ok([one([pts[0].g, pts[0].pos, lines[0].i, offLine(pts[0].at, lines[0])], moves(pts[0].g, lines[0].i))]);
        if (allLines && lines.length === 1 && lines[0].i >= 0) return ok([one([lines[0].i, Math.hypot(...along(lines[0]))])]);
        if (allLines && lines.length === 2) {
          const [u, v] = lines.map(along);
          if (Math.abs(u[0] * v[1] - u[1] * v[0]) > 1e-3 * Math.hypot(...u) * Math.hypot(...v)) return { why: "These lines are not parallel; give them an angle" };
          const [a, b] = lines[0].kind === "axis" ? [lines[1], lines[0]] : lines;
          return a.kind === "axis" ? no : ok([one([a.i, 1, b.i, offLine(pointOf(a, 1), b)], moves(a.i, b.i))]);
        }
        return no;
      case "DistanceX": case "DistanceY": {
        const k = type === "DistanceX" ? 0 : 1;
        let ends = pts;
        if (allLines && curves.length === 1 && lines[0].i >= 0) ends = points(lines[0]).map((x) => ({ g: lines[0].i, pos: x.pos, at: x.at }));
        else if (pts.length !== 2 || curves.length) return no;
        const [a, b] = ends[1].at[k] >= ends[0].at[k] ? ends : [ends[1], ends[0]];
        return ok([one([a.g, a.pos, b.g, b.pos, b.at[k] - a.at[k]], moves(a.g, b.g))]);
      }
      default: return no;
    }
  }
  const allLinesWith = (lines, curves, n) => lines.length === n && curves.length === n;
  function offLine(q, g) {
    const o = g.kind === "axis" ? [0, 0] : [g.p[0], g.p[1]];
    const v = along(g);
    return Math.abs((q[0] - o[0]) * v[1] - (q[1] - o[1]) * v[0]) / (Math.hypot(...v) || 1);
  }

  /** The dimension that suits a selection best (the Dimension tool): its type, or null. */
  function smartDimension(sel, get) {
    const curves = sel.filter((s) => !s.pos).map((s) => get(s.g)).filter(Boolean);
    if (sel.length === 1 && curves.length && curves[0].kind === "circle") return "Diameter";
    if (sel.length === 1 && curves.length && curves[0].kind === "arc") return "Radius";
    const d = choice("Distance", sel, get);
    if (d.items) return d.items[0].args[d.items[0].args.length - 1] > 1e-9 ? "Distance" : null;
    return choice("Angle", sel, get).items ? "Angle" : null;
  }

  // ------------------------------------------------------------------ dimensions on the drawing
  /** Where a dimension is drawn: {lines: [[a, b], ...], arrows: [[at, direction], ...], arc?: {c, r, from, to},
   *  at: middle of its text}, in sketch coordinates; `px`: how long a pixel is in mm, `level` stacks several. */
  function dimension(c, get, px, level = 0) {
    const [f, fp, s, sp] = c.g;
    const gap = (22 + 18 * level) * px;
    const first = get(f);
    const second = s > -2000 ? get(s) : null;
    if (!first) return null;
    if (c.type === "Radius" || c.type === "Diameter") {
      if (!isRound(first)) return null;
      const [cx, cy, r] = first.p;
      const a = first.kind === "arc" ? first.p[3] + mod(first.p[4] - first.p[3], TAU) * 0.4 : Math.PI / 4 + level * 0.5;
      const edge = polar([cx, cy], r, a), out = polar([cx, cy], r + 20 * px, a);
      const from = c.type === "Diameter" ? polar([cx, cy], r, a + Math.PI) : [cx, cy];
      const u = [Math.cos(a), Math.sin(a)];
      return { lines: [[from, out]], arrows: [[edge, u]].concat(c.type === "Diameter" ? [[from, [-u[0], -u[1]]]] : []), at: polar([cx, cy], r + 34 * px, a) };
    }
    if (c.type === "Angle") {
      const v1 = first.kind === "axis" ? [1, 0] : along(first).map((x) => (fp === 2 ? -x : x));
      let from = angleOf(second ? v1 : [1, 0]) / (180 / Math.PI);
      let centre = second ? null : pointOf(first, 1);
      if (second) centre = crossing(first, second) || pointOf(first, fp || 1) || [0, 0];
      let sweep = (c.value * Math.PI) / 180;
      if (sweep < 0) { from += sweep; sweep = -sweep; }
      const r = (34 + 16 * level) * px;
      return { lines: second ? [] : [[centre, [centre[0] + r * 1.3, centre[1]]]], arrows: [], arc: { c: centre, r, from, to: from + sweep }, at: polar(centre, r + 16 * px, from + sweep / 2) };
    }
    let a = null, b = null;
    if (!second) {
      if (first.kind === "line" && !fp) [a, b] = points(first).map((x) => x.at);
      else { a = [0, 0]; b = pointOf(first, fp); }
    } else {
      a = pointOf(first, fp) || (first.kind === "line" ? pointOf(first, 1) : null);
      b = sp ? pointOf(second, sp) : a && (second.kind === "line" || second.kind === "axis") ? footOn(a, second) : null;
    }
    if (!a || !b) return null;
    let u, n;
    if (c.type === "DistanceX") { u = [1, 0]; n = [0, -1]; } else if (c.type === "DistanceY") { u = [0, 1]; n = [1, 0]; } else {
      const l = dist(a, b);
      if (l < 1e-9) return null;
      u = [(b[0] - a[0]) / l, (b[1] - a[1]) / l];
      n = [u[1], -u[0]];
    }
    const along_ = (p) => p[0] * u[0] + p[1] * u[1], across = (p) => p[0] * n[0] + p[1] * n[1];
    const off = Math.max(across(a), across(b)) + gap;
    const put = (p) => [u[0] * along_(p) + n[0] * off, u[1] * along_(p) + n[1] * off];
    const a2 = put(a), b2 = put(b);
    const sign = along_(b) >= along_(a) ? 1 : -1;
    return { lines: [[a, a2], [b, b2], [a2, b2]], arrows: [[a2, [-u[0] * sign, -u[1] * sign]], [b2, [u[0] * sign, u[1] * sign]]], at: mid(a2, b2) };
  }
  function footOn(q, g) {
    const o = g.kind === "axis" ? [0, 0] : [g.p[0], g.p[1]];
    const v = along(g);
    const t = ((q[0] - o[0]) * v[0] + (q[1] - o[1]) * v[1]) / (v[0] * v[0] + v[1] * v[1] || 1);
    return [o[0] + t * v[0], o[1] + t * v[1]];
  }
  function crossing(a, b) {
    const o = a.kind === "axis" ? [0, 0] : [a.p[0], a.p[1]], u = along(a);
    const q = b.kind === "axis" ? [0, 0] : [b.p[0], b.p[1]], v = along(b);
    const det = u[0] * v[1] - u[1] * v[0];
    if (Math.abs(det) < 1e-9) return null;
    const t = ((q[0] - o[0]) * v[1] - (q[1] - o[1]) * v[0]) / det;
    return [o[0] + t * u[0], o[1] + t * u[1]];
  }

  // ------------------------------------------------------------------ numbers
  const UNITS = { mm: 1, cm: 10, m: 1000, in: 25.4, inch: 25.4, '"': 25.4, "″": 25.4, ft: 304.8, "'": 304.8 };
  /** A typed length in mm ("12", "1.5 cm", "1/4 in", '1 1/2"') or angle in degrees ("30", "30°", "0.5 rad");
   *  NaN when it is neither. A comma is a decimal point. */
  function parseValue(text, angle = false) {
    const m = String(text).trim().toLowerCase().replace(",", ".")
      .match(/^([-+]?)(?:(\d+)[ -]+(?=\d+\/))?(\d+\/\d+|\d+\.?\d*|\.\d+)\s*([a-z"″'°]*)$/);
    if (!m) return NaN;
    const [num, den] = m[3].split("/");
    const value = (m[1] === "-" ? -1 : 1) * (+(m[2] || 0) + (den ? +num / +den : +num));
    if (angle) return { "": 1, "°": 1, deg: 1, rad: 180 / Math.PI }[m[4]] * value;
    return (m[4] ? UNITS[m[4]] : 1) * value;
  }
  function fmt(x, digits = 2) {
    const text = (+x).toFixed(digits).replace(/\.?0+$/, "");
    return text === "-0" || text === "" ? "0" : text;
  }

  /** [x0, y0, x1, y1] around geometry (null when there is none). */
  function bounds(list, lines = []) {
    let box = null;
    const add = (x, y) => { box = box ? [Math.min(box[0], x), Math.min(box[1], y), Math.max(box[2], x), Math.max(box[3], y)] : [x, y, x, y]; };
    for (const g of list) {
      if (isRound(g)) { add(g.p[0] - g.p[2], g.p[1] - g.p[2]); add(g.p[0] + g.p[2], g.p[1] + g.p[2]); }
      else if (g.kind === "curve") g.p.forEach((p) => add(p[0], p[1]));
      else for (const x of points(g)) add(x.at[0], x.at[1]);
    }
    for (const l of lines) for (const p of l) add(p[0], p[1]);
    return box;
  }

  /** What a selection box picks: curves wholly inside it, or with `crossing_` also those it touches. */
  function inBox(list, a, b, crossing_) {
    const [x0, x1] = [Math.min(a[0], b[0]), Math.max(a[0], b[0])];
    const [y0, y1] = [Math.min(a[1], b[1]), Math.max(a[1], b[1])];
    const inside = (p) => p[0] >= x0 && p[0] <= x1 && p[1] >= y0 && p[1] <= y1;
    return list.filter((g) => {
      const pts = outline(g);
      if (pts.every(inside)) return true;
      if (!crossing_) return false;
      return pts.some((p, k) => inside(p) || (k > 0 && cutsBox(pts[k - 1], p, x0, y0, x1, y1)));
    }).map((g) => g.i);
  }
  function outline(g) {
    if (!isRound(g)) return g.kind === "curve" ? g.p : points(g).map((x) => x.at);
    const from = g.kind === "arc" ? g.p[3] : 0;
    const sweep = g.kind === "arc" ? mod(g.p[4] - g.p[3], TAU) : TAU;
    return Array.from({ length: 49 }, (_, k) => polar(g.p, g.p[2], from + (sweep * k) / 48));
  }
  function cutsBox(a, b, x0, y0, x1, y1) {
    let t0 = 0, t1 = 1;
    for (const [p, d, lo, hi] of [[a[0], b[0] - a[0], x0, x1], [a[1], b[1] - a[1], y0, y1]]) {
      if (Math.abs(d) < 1e-12) { if (p < lo || p > hi) return false; continue; }
      const u = (lo - p) / d, v = (hi - p) / d;
      t0 = Math.max(t0, Math.min(u, v)); t1 = Math.min(t1, Math.max(u, v));
    }
    return t0 <= t1;
  }

  const api = { AXES, LABELS, NEEDS, DIMENSIONS, TAU, angleBetween, arcThrough, bounds, choice, closest, constraint, cornerLine, dimension,
    dist, fmt, gridStep, hit, inBox, leaving, mid, mod, parseValue, pointOf, points, polar, rectangle, smartDimension, snap, straighten, tangentVia };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else window.CopilotSketchMath = api;
})();
