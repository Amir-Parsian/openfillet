/* Geometry for the handles that move a part (movetool.js): where the pointer takes an arrow, a square or
 * a ring, snapping, and turns about X, Y and Z.
 *
 * Pure functions on plain arrays, no DOM: the page loads this file as window.CopilotMoveMath, the tests
 * in tests/js load it with require(). A rotation is three rows of a 3 x 3 matrix; angles are degrees.
 */
"use strict";

((root, factory) => {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CopilotMoveMath = api;
})(typeof self !== "undefined" ? self : this, () => {
  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
  const scale = (a, s) => [a[0] * s, a[1] * s, a[2] * s];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const AXES = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
  const RAD = Math.PI / 180;
  const clean = (x) => (Math.abs(x) < 1e-9 ? 0 : x);

  // ------------------------------------------------------------------ rotations
  const IDENTITY = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
  const turn = (r, p) => [dot(r[0], p), dot(r[1], p), dot(r[2], p)];

  /** a after b */
  function compose(a, b) {
    return a.map((row) => [0, 1, 2].map((c) => row[0] * b[0][c] + row[1] * b[1][c] + row[2] * b[2][c]));
  }

  /** The rotation about coordinate axis k (0, 1, 2) by an angle. */
  function about(k, deg) {
    const c = Math.cos(deg * RAD);
    const s = Math.sin(deg * RAD);
    const [i, j] = [(k + 1) % 3, (k + 2) % 3];
    const r = IDENTITY.map((row) => row.slice());
    r[i][i] = c; r[i][j] = -s; r[j][i] = s; r[j][j] = c;
    return r;
  }

  /** Turned about X, then Y, then Z (the axes of the document, which stay where they are). */
  const fromTurns = ([x, y, z]) => compose(about(2, z), compose(about(1, y), about(0, x)));

  /** The turns about X, then Y, then Z that make a rotation: each in -180..180. */
  function toTurns(r) {
    const sy = Math.max(-1, Math.min(1, -r[2][0]));
    const y = Math.asin(sy) / RAD;
    if (Math.abs(sy) > 1 - 1e-9) return [clean(Math.atan2(-r[1][2], r[1][1]) / RAD), y, 0]; // X and Z turn the same way
    return [clean(Math.atan2(r[2][1], r[2][2]) / RAD), clean(y), clean(Math.atan2(r[1][0], r[0][0]) / RAD)];
  }

  /** A rotation as {axis, angle}, 0 <= angle <= 180; angle 0 about Z for none. */
  function axisAngle(r) {
    const c = Math.max(-1, Math.min(1, (r[0][0] + r[1][1] + r[2][2] - 1) / 2));
    const angle = Math.acos(c);
    if (angle < 1e-9) return { axis: [0, 0, 1], angle: 0 };
    let a = [r[2][1] - r[1][2], r[0][2] - r[2][0], r[1][0] - r[0][1]];
    if (Math.PI - angle < 1e-6) { // half a turn: the axis is the largest column of R + 1
      const k = [0, 1, 2].reduce((best, i) => (r[i][i] > r[best][best] ? i : best), 0);
      a = [0, 1, 2].map((i) => r[i][k] + (i === k ? 1 : 0));
    }
    const l = Math.hypot(...a);
    return { axis: a.map((x) => clean(x / l)), angle: angle / RAD };
  }

  /** Moved by t and turned by r about ``center``, as a column-major 4 x 4 matrix (the viewer's poses). */
  function matrix(t, r, center) {
    const o = add(add(center, t), scale(turn(r, center), -1));
    return [r[0][0], r[1][0], r[2][0], 0, r[0][1], r[1][1], r[2][1], 0, r[0][2], r[1][2], r[2][2], 0, o[0], o[1], o[2], 1];
  }

  // ------------------------------------------------------------------ dragging
  /** How far along an axis through ``origin`` the line of sight passes it closest, or null looking along it. */
  function alongAxis(ray, origin, axis) {
    const b = dot(ray.dir, axis);
    const d = 1 - b * b;
    if (d < 1e-4) return null;
    const w = sub(ray.origin, origin);
    return (dot(w, axis) - b * dot(w, ray.dir)) / d;
  }

  /** Where the line of sight meets the plane through ``origin``, or null when it runs along it. */
  function onPlane(ray, origin, normal) {
    const d = dot(ray.dir, normal);
    if (Math.abs(d) < 0.03) return null;
    return add(ray.origin, scale(ray.dir, dot(sub(origin, ray.origin), normal) / d));
  }

  /** The angle (degrees) of a point about an axis through ``origin``; only differences mean something. */
  function angleAbout(k, origin, p) {
    const w = sub(p, origin);
    return Math.atan2(w[(k + 2) % 3], w[(k + 1) % 3]) / RAD;
  }

  const wrap = (deg) => { const x = ((deg + 180) % 360 + 360) % 360 - 180; return x === -180 ? 180 : x; };

  /** A whole step for dragging at a scale (mm per pixel): 1, 2 or 5 times a power of ten, about 6 pixels. */
  function moveStep(mmPerPixel) {
    const want = mmPerPixel * 6;
    if (!(want > 0) || !Number.isFinite(want)) return 1;
    const p = 10 ** Math.floor(Math.log10(want));
    return [1, 2, 5, 10].map((n) => n * p).find((s) => s >= want * 0.999);
  }

  /** ``x`` at a whole step (without the noise of a binary fraction). */
  const snap = (x, step) => clean(Number((Math.round(x / step) * step).toPrecision(12)));

  // ------------------------------------------------------------------ the handles on the screen
  function segmentDistance(p, a, b) {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const t = Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy || 1)));
    return Math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy);
  }

  function inside(p, poly) {
    let odd = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const [a, b] = [poly[i], poly[j]];
      if ((a[1] > p[1]) !== (b[1] > p[1]) && p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]) odd = !odd;
    }
    return odd;
  }

  /** The handles of a part at ``center`` in model coordinates, ``size`` mm long: arrows along the axes, a
   *  square in each plane and a ring around each axis. [{kind: "move" | "plane" | "turn", axis, points}] */
  function handles(center, size) {
    const out = [];
    for (let k = 0; k < 3; k++) {
      const [u, w] = [AXES[(k + 1) % 3], AXES[(k + 2) % 3]];
      const at = (a, b) => add(center, add(scale(u, a * size), scale(w, b * size)));
      out.push({ kind: "move", axis: k, points: [add(center, scale(AXES[k], 0.14 * size)), add(center, scale(AXES[k], size))] });
      out.push({ kind: "plane", axis: k, points: [at(0.22, 0.22), at(0.42, 0.22), at(0.42, 0.42), at(0.22, 0.42)] });
      const ring = [];
      for (let i = 0; i <= 64; i++) ring.push(at(0.74 * Math.cos(i * Math.PI / 32), 0.74 * Math.sin(i * Math.PI / 32)));
      out.push({ kind: "turn", axis: k, points: ring });
    }
    return out;
  }

  /** The handle under a point of the screen: arrows before squares before rings. ``list`` has the handles
   *  with ``screen``, their points projected (null: behind the eye). */
  function handleAt(list, p, reach = 7) {
    let best = null;
    let least = Infinity;
    for (const h of list) {
      if (!h.screen || h.screen.some((q) => !q)) continue;
      let d = Infinity;
      if (h.kind === "plane") d = inside(p, h.screen) ? 1 : Infinity;
      else for (let i = 0; i + 1 < h.screen.length; i++) d = Math.min(d, segmentDistance(p, h.screen[i], h.screen[i + 1]));
      if (d > reach) continue;
      d += h.kind === "turn" ? reach / 2 : 0;
      if (d < least) { least = d; best = h; }
    }
    return best;
  }

  return { AXES, IDENTITY, add, sub, scale, dot, cross, turn, compose, about, fromTurns, toTurns, axisAngle, matrix, alongAxis,
    onPlane, angleAbout, wrap, moveStep, snap, handles, handleAt, segmentDistance, inside };
});
