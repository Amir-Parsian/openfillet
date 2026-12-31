/* Geometry for the 3D view's tools: the view cube, the grid, the section plane and on-screen measuring.
 *
 * Pure functions on plain arrays, no DOM or WebGL: the page loads this file as window.CopilotViewMath
 * (before viewer.js), and the tests in tests/js load it with require().
 *
 * Model coordinates are millimetres. A camera "direction" points from the model towards the eye (as in
 * viewer.js and openfillet/scene/raster.py).
 */
"use strict";

((root, factory) => {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CopilotViewMath = api;
})(typeof self !== "undefined" ? self : this, () => {
  // ------------------------------------------------------------------ vectors
  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
  const scale = (a, s) => [a[0] * s, a[1] * s, a[2] * s];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const len = (a) => Math.hypot(a[0], a[1], a[2]);
  const norm = (a) => { const l = len(a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
  const dist = (a, b) => len(sub(a, b));
  const lerp = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];

  // ------------------------------------------------------------------ numbers
  /** A length or angle for people: at most ``digits`` decimals, no trailing zeros, no "-0". */
  function num(x, digits = 3) {
    if (!Number.isFinite(x)) return "–";
    const s = Number(x.toFixed(digits));
    return String(Object.is(s, -0) ? 0 : s);
  }

  /** Grid spacing for a scale (mm per screen pixel): the smallest of 1, 2, 5 × 10^n mm whose cells are at
   *  least ``minPixels`` wide, and the major spacing (every 5th or 10th line, always 1 or 5 × 10^n). */
  function gridSpacing(mmPerPixel, minPixels = 14) {
    const target = mmPerPixel * minPixels;
    if (!(target > 0) || !Number.isFinite(target)) return { minor: 1, major: 10 };
    const p = 10 ** Math.floor(Math.log10(target));
    let lead = 10;
    for (const m of [1, 2, 5, 10]) if (m * p >= target * (1 - 1e-9)) { lead = m; break; }
    const minor = Number((lead * p).toPrecision(6));
    const major = Number((minor * (lead === 2 ? 5 : 10)).toPrecision(6));
    return lead === 10 ? { minor, major: Number((minor * 10).toPrecision(6)) } : { minor, major };
  }

  // ------------------------------------------------------------------ edges
  function circumcenter(p0, p1, p2) {
    const a = sub(p1, p0);
    const b = sub(p2, p0);
    const axb = cross(a, b);
    const d = 2 * dot(axb, axb);
    if (d < 1e-18) return null;
    const t = cross(sub(scale(b, dot(a, a)), scale(a, dot(b, b))), axb);
    return add(p0, scale(t, 1 / d));
  }

  /** What a polyline edge (points on the true curve, as FreeCAD's discretize() gives them) is:
   *  {start, end, closed, length, lengthApprox, straight, direction, mid, midApprox, circle}.
   *  ``circle`` is {center, radius, normal, sweep (radians)} when every point lies on one circle. */
  function analyseEdge(points) {
    const n = points.length;
    if (!n) return null;
    const start = points[0];
    const end = points[n - 1];
    let poly = 0;
    for (let i = 1; i < n; i++) poly += dist(points[i - 1], points[i]);
    const size = Math.max(poly, 1e-9);
    const tol = 1e-5 * size + 1e-7;
    const closed = n > 2 && dist(start, end) <= tol;
    const out = { start, end, closed, length: poly, lengthApprox: true, straight: false, direction: null,
      mid: null, midApprox: true, circle: null, points: n };
    // straight: every point on the line from start to end
    const chord = sub(end, start);
    const chordLen = len(chord);
    if (!closed && chordLen > tol) {
      const d = scale(chord, 1 / chordLen);
      let straight = true;
      for (const p of points) {
        const v = sub(p, start);
        if (len(sub(v, scale(d, dot(v, d)))) > tol) { straight = false; break; }
      }
      if (straight) {
        return { ...out, straight: true, direction: d, length: chordLen, lengthApprox: false,
          mid: lerp(start, end, 0.5), midApprox: false };
      }
    }
    // a circle or an arc of one
    if (n >= 3) {
      const i1 = Math.floor(n / 3);
      const i2 = Math.floor((2 * n) / 3);
      const c = circumcenter(points[0], points[i1], points[i2 === i1 ? n - 1 : i2]);
      if (c) {
        const r = dist(points[0], c);
        const rtol = Math.max(1e-4 * r, 1e-6);
        let round = r > 1e-9;
        for (const p of points) if (Math.abs(dist(p, c) - r) > rtol) { round = false; break; }
        const normal = round ? norm(cross(sub(points[0], c), sub(points[i1], c))) : null;
        if (round && normal && len(normal) > 0.5) {
          // planar? and how far round it goes, with the polyline's sense
          let planar = true;
          for (const p of points) if (Math.abs(dot(sub(p, c), normal)) > rtol) { planar = false; break; }
          if (planar) {
            const u = norm(sub(start, c));
            const v = cross(normal, u);
            let sweep = 0;
            let prev = 0;
            for (let i = 1; i < n; i++) {
              const w = sub(points[i], c);
              const ang = Math.atan2(dot(w, v), dot(w, u));
              let step = ang - prev;
              while (step > Math.PI) step -= 2 * Math.PI;
              while (step < -Math.PI) step += 2 * Math.PI;
              sweep += step;
              prev = ang;
            }
            if (closed) sweep = 2 * Math.PI * Math.sign(sweep || 1);
            const half = sweep / 2;
            const mid = closed ? null : add(c, add(scale(u, r * Math.cos(half)), scale(v, r * Math.sin(half))));
            return { ...out, circle: { center: c, radius: r, normal, sweep }, length: r * Math.abs(sweep),
              lengthApprox: false, mid, midApprox: false };
          }
        }
      }
    }
    // anything else: the point half way along the polyline
    if (!closed) {
      let acc = 0;
      for (let i = 1; i < n; i++) {
        const s = dist(points[i - 1], points[i]);
        if (acc + s >= poly / 2 && s > 0) { out.mid = lerp(points[i - 1], points[i], (poly / 2 - acc) / s); break; }
        acc += s;
      }
    }
    return out;
  }

  // ------------------------------------------------------------------ closest points
  function closestOnSegment(p, a, b) {
    const ab = sub(b, a);
    const l2 = dot(ab, ab);
    const t = l2 > 0 ? Math.max(0, Math.min(1, dot(sub(p, a), ab) / l2)) : 0;
    return add(a, scale(ab, t));
  }

  /** Closest points of two segments (Ericson, Real-Time Collision Detection 5.1.9): {pa, pb, d}. */
  function segmentSegment(p1, q1, p2, q2) {
    const d1 = sub(q1, p1);
    const d2 = sub(q2, p2);
    const r = sub(p1, p2);
    const a = dot(d1, d1);
    const e = dot(d2, d2);
    const f = dot(d2, r);
    let s = 0;
    let t = 0;
    const eps = 1e-18;
    if (a <= eps && e <= eps) {
      s = 0; t = 0;
    } else if (a <= eps) {
      t = Math.max(0, Math.min(1, f / e));
    } else {
      const c = dot(d1, r);
      if (e <= eps) {
        s = Math.max(0, Math.min(1, -c / a));
      } else {
        const b = dot(d1, d2);
        const denom = a * e - b * b;
        s = denom > eps ? Math.max(0, Math.min(1, (b * f - c * e) / denom)) : 0;
        t = (b * s + f) / e;
        if (t < 0) { t = 0; s = Math.max(0, Math.min(1, -c / a)); } else if (t > 1) { t = 1; s = Math.max(0, Math.min(1, (b - c) / a)); }
      }
    }
    const pa = add(p1, scale(d1, s));
    const pb = add(p2, scale(d2, t));
    return { pa, pb, d: dist(pa, pb) };
  }

  /** The point of a polyline nearest a line of sight (origin, unit direction). */
  function closestOnPolylineToRay(points, origin, dir, reach) {
    const far = add(origin, scale(dir, reach));
    let best = null;
    for (let i = 1; i < points.length; i++) {
      const hit = segmentSegment(points[i - 1], points[i], origin, far);
      if (!best || hit.d < best.d) best = hit;
    }
    if (!best && points.length === 1) return points[0];
    return best ? best.pa : null;
  }

  /** Smallest distance between two point sets (a coarse stand-in for curved shapes): {d, pa, pb}. */
  function minDistance(as, bs) {
    let best = null;
    for (const a of as) {
      for (const b of bs) {
        const d = dist(a, b);
        if (!best || d < best.d) best = { d, pa: a, pb: b };
      }
    }
    return best;
  }

  // ------------------------------------------------------------------ measuring
  const POINT_KINDS = new Set(["vertex", "mid", "centre", "point"]);
  const KIND_NAMES = { vertex: "Vertex", mid: "Midpoint", centre: "Centre", point: "Point" };

  /** What a pick refers to, for people: "Box · Edge3 · Midpoint". */
  function pickName(p) {
    const what = p.kind === "edge" || p.kind === "face" ? p.element : `${p.element ? `${p.element} · ` : ""}${KIND_NAMES[p.kind]}`;
    return `${p.label} · ${what}`;
  }

  const row = (label, value, unit, approx) => ({ label, value, unit, approx: !!approx });
  const angleBetween = (a, b) => (Math.acos(Math.max(-1, Math.min(1, dot(norm(a), norm(b))))) * 180) / Math.PI;

  /** A measurement from one or two picks. A pick is {kind: vertex|mid|centre|point|edge|face, object, label,
   *  element, point, approx, edge (analyseEdge), face ({planar, normal, center, area}), samples (points)}.
   *
   *  Returns {title, rows: [{label, value, unit, approx}], dim: {from, to} | null, anchor, text, query, source}:
   *  ``query`` is what to ask FreeCAD for exact values ({a, b} references), ``source`` says where the
   *  numbers come from ("vertices": B-rep vertex positions; "mesh": the 3D view's triangles). */
  function measure(picks) {
    const [a, b] = picks;
    const ref = (p) => (p && (p.kind === "edge" || p.kind === "face") && p.element ? `${p.object}:${p.element}` : null);
    if (!b) return measureOne(a, ref(a));
    const out = { title: `${pickName(a)} → ${pickName(b)}`, rows: [], dim: null, anchor: null, text: "", query: null,
      source: "mesh" };
    const pa = POINT_KINDS.has(a.kind);
    const pb = POINT_KINDS.has(b.kind);
    if (ref(a) && ref(b)) out.query = { a: ref(a), b: ref(b) };
    if (pa && pb) {
      const d = sub(b.point, a.point);
      const approx = a.approx || b.approx;
      out.rows.push(row("Distance", len(d), "mm", approx), row("ΔX", Math.abs(d[0]), "mm", approx),
        row("ΔY", Math.abs(d[1]), "mm", approx), row("ΔZ", Math.abs(d[2]), "mm", approx));
      out.dim = { from: a.point, to: b.point };
      out.text = `${approx ? "≈ " : ""}${num(len(d))} mm`;
      out.source = approx ? "mesh" : "vertices";
      return out;
    }
    const plane = (p) => (p.kind === "face" && p.face && p.face.planar ? p.face : null);
    const line = (p) => (p.kind === "edge" && p.edge && p.edge.straight ? p.edge : null);
    // two faces: angle; parallel planes: their distance
    if (a.kind === "face" && b.kind === "face") {
      const fa = a.face;
      const fb = b.face;
      if (plane(a) && plane(b)) {
        const ang = angleBetween(fa.normal, fb.normal);
        const parallel = ang < 0.01 || ang > 179.99;
        if (parallel) {
          const gap = Math.abs(dot(sub(fb.center, fa.center), fa.normal));
          const foot = sub(fb.center, scale(fa.normal, dot(sub(fb.center, fa.center), fa.normal)));
          out.rows.push(row("Distance", gap, "mm", false), row("Angle", ang > 90 ? 180 : 0, "°", false));
          out.dim = { from: foot, to: fb.center };
          out.text = `${num(gap)} mm`;
        } else {
          out.rows.push(row("Angle", ang, "°", false), row("Angle between planes", Math.min(ang, 180 - ang), "°", false));
          out.anchor = lerp(fa.center, fb.center, 0.5);
          out.text = `${num(ang, 2)}°`;
        }
        out.source = "vertices";
        return out;
      }
    }
    // two edges: angle between straight ones, closest points
    if (a.kind === "edge" && b.kind === "edge" && line(a) && line(b)) {
      const s = segmentSegment(a.edge.start, a.edge.end, b.edge.start, b.edge.end);
      const ang = angleBetween(a.edge.direction, b.edge.direction);
      out.rows.push(row("Distance", s.d, "mm", false), row("Angle", Math.min(ang, 180 - ang), "°", false));
      out.dim = s.d > 1e-9 ? { from: s.pa, to: s.pb } : null;
      out.anchor = s.d > 1e-9 ? null : s.pa;
      out.text = s.d > 1e-9 ? `${num(s.d)} mm` : `${num(Math.min(ang, 180 - ang), 2)}°`;
      out.source = "vertices";
      return out;
    }
    // a point and a flat face or a straight edge: the perpendicular distance
    const [pt, other] = pa ? [a, b] : pb ? [b, a] : [null, null];
    if (pt && plane(other)) {
      const f = other.face;
      const h = dot(sub(pt.point, f.center), f.normal);
      const foot = sub(pt.point, scale(f.normal, h));
      out.rows.push(row("Distance", Math.abs(h), "mm", pt.approx), row("Distance (along the normal)", h, "mm", pt.approx));
      out.dim = { from: pt.point, to: foot };
      out.text = `${pt.approx ? "≈ " : ""}${num(Math.abs(h))} mm`;
      out.source = pt.approx ? "mesh" : "vertices";
      return out;
    }
    if (pt && line(other)) {
      const foot = closestOnSegment(pt.point, other.edge.start, other.edge.end);
      const d = dist(pt.point, foot);
      out.rows.push(row("Distance", d, "mm", pt.approx));
      out.dim = { from: pt.point, to: foot };
      out.text = `${pt.approx ? "≈ " : ""}${num(d)} mm`;
      out.source = pt.approx ? "mesh" : "vertices";
      return out;
    }
    // anything else: the nearest of the shown points (FreeCAD gives the exact value when it can)
    const samples = (p) => (POINT_KINDS.has(p.kind) ? [p.point] : p.samples || [p.point]);
    const m = minDistance(samples(a), samples(b));
    if (m) {
      out.rows.push(row("Minimum distance", m.d, "mm", true));
      out.dim = m.d > 1e-9 ? { from: m.pa, to: m.pb } : null;
      out.anchor = m.d > 1e-9 ? null : m.pa;
      out.text = `≈ ${num(m.d)} mm`;
    }
    if (a.kind === "edge" && b.kind === "face" && line(a) && plane(b)) {
      out.rows.push(row("Angle", 90 - angleBetween(a.edge.direction, b.face.normal), "°", false));
    } else if (b.kind === "edge" && a.kind === "face" && line(b) && plane(a)) {
      out.rows.push(row("Angle", 90 - angleBetween(b.edge.direction, a.face.normal), "°", false));
    }
    return out;
  }

  function measureOne(p, reference) {
    const out = { title: pickName(p), rows: [], dim: null, anchor: p.point, text: "", query: reference ? { a: reference } : null,
      source: "mesh" };
    if (p.kind === "edge" && p.edge) {
      const e = p.edge;
      out.rows.push(row("Length", e.length, "mm", e.lengthApprox));
      if (e.circle) {
        out.rows.push(row("Radius", e.circle.radius, "mm", false), row("Diameter", e.circle.radius * 2, "mm", false));
        if (!e.closed) out.rows.push(row("Arc angle", (Math.abs(e.circle.sweep) * 180) / Math.PI, "°", false));
      }
      out.anchor = e.mid || (e.circle ? add(e.circle.center, scale(norm(sub(e.start, e.circle.center)), e.circle.radius)) : e.start);
      out.text = e.circle ? `R ${num(e.circle.radius)} mm` : `${e.lengthApprox ? "≈ " : ""}${num(e.length)} mm`;
      out.source = e.lengthApprox ? "mesh" : "vertices";
      return out;
    }
    if (p.kind === "face" && p.face) {
      const f = p.face;
      out.rows.push(row("Area", f.area, "mm²", !f.planar));
      if (f.planar) out.rows.push(row("Normal", f.normal, "", false));
      out.anchor = f.center;
      out.text = `${f.planar ? "" : "≈ "}${num(f.area, 2)} mm²`;
      out.source = f.planar ? "vertices" : "mesh";
      return out;
    }
    out.rows.push(row("X", p.point[0], "mm", p.approx), row("Y", p.point[1], "mm", p.approx), row("Z", p.point[2], "mm", p.approx));
    out.text = `${KIND_NAMES[p.kind]}`;
    out.source = p.approx ? "mesh" : "vertices";
    return out;
  }

  /** Put FreeCAD's exact answer (the measure tool's result) into a measurement from measure(). */
  function withExact(result, exact) {
    if (!result || !exact) return result;
    const out = { ...result, rows: result.rows.map((r) => ({ ...r })), source: "exact" };
    const set = (label, value, unit) => {
      if (value === undefined || value === null || !Number.isFinite(Number(value))) return;
      const r = out.rows.find((x) => x.label === label);
      if (r) { r.value = Number(value); r.approx = false; r.exact = true; } else out.rows.push({ label, value: Number(value), unit, approx: false, exact: true });
    };
    if (exact.min_distance !== undefined) {
      const label = out.rows.some((r) => r.label === "Distance") ? "Distance" : "Minimum distance";
      set(label, exact.min_distance, "mm");
      if (exact.closest_points && exact.closest_points.length === 2 && Number(exact.min_distance) > 1e-9) {
        out.dim = { from: exact.closest_points[0], to: exact.closest_points[1] };
        out.anchor = null;
      }
      if (exact.angle_deg !== undefined && !out.rows.some((r) => r.label === "Angle between planes")) {
        const line = out.rows.find((r) => r.label === "Angle");
        // straight edges: the angle between the lines, as measure() shows it
        set("Angle", line && line.value <= 90 && exact.angle_between_lines_deg !== undefined
          ? exact.angle_between_lines_deg : exact.angle_deg, "°");
      } else if (exact.angle_deg !== undefined) {
        set("Angle", exact.angle_deg, "°");
        set("Angle between planes", exact.angle_between_lines_deg, "°");
      }
      const d = out.rows.find((r) => r.label === label);
      out.text = d.value < 1e-9 && exact.angle_deg !== undefined ? `${num(Number(exact.angle_deg), 2)}°` : `${num(d.value)} mm`;
      return out;
    }
    set("Length", exact.length, "mm");
    if (exact.radius !== undefined) {
      set("Radius", exact.radius, "mm");
      set("Diameter", Number(exact.radius) * 2, "mm");
    }
    set("Area", exact.area, "mm²");
    const first = out.rows[0];
    if (first && first.label === "Length") out.text = exact.radius !== undefined ? `R ${num(Number(exact.radius))} mm` : `${num(first.value)} mm`;
    else if (first && first.label === "Area") out.text = exact.radius !== undefined ? `R ${num(Number(exact.radius))} mm` : `${num(first.value, 2)} mm²`;
    return out;
  }

  // ------------------------------------------------------------------ view cube
  // Each face of the cube with the axes its label is written along (right, up), as seen from outside in
  // the matching standard view (viewer.js VIEWS: top and bottom have +Y up).
  const CUBE_FACES = [
    { name: "Front", normal: [0, -1, 0], right: [1, 0, 0], up: [0, 0, 1] },
    { name: "Back", normal: [0, 1, 0], right: [-1, 0, 0], up: [0, 0, 1] },
    { name: "Right", normal: [1, 0, 0], right: [0, 1, 0], up: [0, 0, 1] },
    { name: "Left", normal: [-1, 0, 0], right: [0, -1, 0], up: [0, 0, 1] },
    { name: "Top", normal: [0, 0, 1], right: [1, 0, 0], up: [0, 1, 0] },
    { name: "Bottom", normal: [0, 0, -1], right: [-1, 0, 0], up: [0, 1, 0] },
  ];
  const CUBE_INSET = 0.62; // where a face's own square ends and its edge strips begin (the cube is ±1)
  const STANDARD = { "0,-1,0": "front", "0,1,0": "back", "0,0,1": "top", "0,0,-1": "bottom", "1,0,0": "right",
    "-1,0,0": "left", "1,-1,1": "iso" };

  const regionKey = (v) => v.map((c) => (c > 0.5 ? 1 : c < -0.5 ? -1 : 0)).join(",");

  /** "Front", "Top front edge", "Top front right corner", from a cube region's key ("0,-1,1"). */
  function regionName(key) {
    const [x, y, z] = key.split(",").map(Number);
    const words = [z > 0 ? "top" : z < 0 ? "bottom" : "", y < 0 ? "front" : y > 0 ? "back" : "", x > 0 ? "right" : x < 0 ? "left" : ""]
      .filter(Boolean);
    const text = words.join(" ");
    const name = text.charAt(0).toUpperCase() + text.slice(1);
    return words.length === 3 ? `${name} corner` : words.length === 2 ? `${name} edge` : name;
  }

  /** The camera for a cube region: {direction, up, view (a standard view's name or null)}. */
  function regionView(key) {
    const dir = key.split(",").map(Number);
    const vertical = dir[0] === 0 && dir[1] === 0;
    return { direction: norm(dir), up: vertical ? [0, 1, 0] : [0, 0, 1], view: STANDARD[key] || null };
  }

  /** The cube as seen with camera axes (right, up, direction towards the eye), ``size`` pixels from the
   *  centre to a face, centred on (cx, cy): {cells: [{key, kind, points, shade}], labels: [{text, matrix,
   *  facing}]} with only the cells facing the camera; a label's ``matrix`` is an SVG transform. */
  function cubeGeometry(right, up, direction, size, cx, cy) {
    const proj = (p) => [cx + dot(p, right) * size, cy - dot(p, up) * size];
    const cells = [];
    const labels = [];
    const K = CUBE_INSET;
    const span = { "-1": [-1, -K], 0: [-K, K], 1: [K, 1] };
    for (const f of CUBE_FACES) {
      const facing = dot(f.normal, direction);
      if (facing <= 1e-4) continue;
      const shade = 0.5 + 0.5 * facing;
      for (const i of [-1, 0, 1]) {
        for (const j of [-1, 0, 1]) {
          const [a0, a1] = span[i];
          const [b0, b1] = span[j];
          const at = (s, t) => add(f.normal, add(scale(f.right, s), scale(f.up, t)));
          const points = [at(a0, b0), at(a1, b0), at(a1, b1), at(a0, b1)].map(proj);
          const dirv = add(f.normal, add(scale(f.right, i), scale(f.up, j)));
          const kind = i === 0 && j === 0 ? "face" : i !== 0 && j !== 0 ? "corner" : "edge";
          cells.push({ key: regionKey(dirv), kind, points, shade });
        }
      }
      // the label: text coordinates in units of the cube's half size / 100, y down
      const k = size / 100;
      const c = proj(f.normal);
      labels.push({
        text: f.name, facing,
        matrix: [dot(f.right, right) * k, -dot(f.right, up) * k, -dot(f.up, right) * k, dot(f.up, up) * k, c[0], c[1]],
      });
    }
    return { cells, labels };
  }

  // ------------------------------------------------------------------ section plane
  /** Where a plane with this normal can cut a box (bounds {min, max}): [lowest, highest] offset. */
  function planeRange(normal, bounds) {
    let lo = Infinity;
    let hi = -Infinity;
    for (const x of [bounds.min[0], bounds.max[0]]) {
      for (const y of [bounds.min[1], bounds.max[1]]) {
        for (const z of [bounds.min[2], bounds.max[2]]) {
          const d = dot(normal, [x, y, z]);
          if (d < lo) lo = d;
          if (d > hi) hi = d;
        }
      }
    }
    return [lo, hi];
  }

  /** The clipping plane [nx, ny, nz, d]: points p with n·p > d are cut away. ``flip`` keeps the other side. */
  function clipPlane(normal, offset, flip) {
    const n = norm(normal);
    return flip ? [-n[0], -n[1], -n[2], -offset] : [n[0], n[1], n[2], offset];
  }

  /** Two unit vectors spanning the plane with this normal. */
  function planeAxes(normal) {
    const n = norm(normal);
    const helper = Math.abs(n[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
    const a = norm(cross(helper, n));
    return [a, cross(n, a)];
  }

  // ------------------------------------------------------------------ the noise of surface patterns
  /** 256 x 256 bytes of noise, row by row: the same numbers as noise_table() in openfillet/scene/shading.py
   *  (a linear congruential generator), so that the 3D view draws wood, marble and the others as a rendered
   *  picture does. */
  function noiseTable() {
    const out = new Uint8Array(256 * 256);
    let x = 20240229;
    for (let i = 0; i < out.length; i++) {
      x = (Math.imul(x, 1664525) + 1013904223) >>> 0;
      out[i] = x >>> 24;
    }
    return out;
  }

  return {
    noiseTable,
    sub, add, scale, dot, cross, len, norm, dist, lerp, num, gridSpacing, circumcenter, analyseEdge,
    closestOnSegment, segmentSegment, closestOnPolylineToRay, minDistance, measure, withExact, pickName,
    CUBE_FACES, regionKey, regionName, regionView, cubeGeometry, planeRange, clipPlane, planeAxes,
  };
});
