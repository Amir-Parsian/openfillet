/* Rigid-body physics for the 3D view's hands-on mode: the model's parts with their weight, on a floor,
 * held together by the assembly's joints, and a hand that takes hold of one of them.
 *
 * It simulates what GET /api/projects/<id>/physics describes (openfillet/dynamics/handson.py): bodies
 * with mass, centre of gravity and inertia, their convex outlines, and joints. The method is that of
 * openfillet/dynamics/engine.py, cut down to what handling a model needs and fast enough to run while
 * the user drags: in each small step the bodies first move freely, then joints, the hand and contacts
 * move them back to where they may be, and the velocities follow from where they ended up. That cannot
 * blow up, whatever the mouse does. simulate_dynamics is the tool for numbers; this is for the feel.
 *
 * Pure functions and classes on plain arrays, no DOM: the page loads this file as window.CopilotPhysics
 * (before handson.js), and the tests in tests/js load it with require().
 *
 * The description is in millimetres, kilograms, kg mm^2 and degrees; inside, everything is SI (m, kg, s,
 * N, rad). Vectors are [x, y, z], quaternions [x, y, z, w], matrices nine numbers in row order.
 */
"use strict";

((root, factory) => {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CopilotPhysics = api;
})(typeof self !== "undefined" ? self : this, () => {
  const MM = 1e-3;
  const DEG = Math.PI / 180;
  const TWO_PI = 2 * Math.PI;
  const ZERO = [0, 0, 0];
  const IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1];
  const ZERO_M = [0, 0, 0, 0, 0, 0, 0, 0, 0];
  const AXES = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];

  const STEP = 1 / 480; // seconds: the longest step
  const EDGE_SAMPLES = 3; // points along each edge of a hull's shell, between its two corners
  const MAX_PAIR_CONTACTS = 8;
  const OVERLAP = 1e-5; // m: outlines that overlap by more than this at the start do not collide
  const FRICTION = 0.5;
  const RESTITUTION = 0.1;
  const ROLLING = 0.02; // rolling resistance: what rolls comes to rest, like a ball on a tablecloth
  const HAND_STIFFNESS = 2500; // N/m: how firmly a hand holds what it has hold of
  const HAND_SPIN = 6; // 1/s: how fast a held part stops turning
  // A hand has a mass of its own, which what it holds has to move along: this many times its stiffness
  // times the step squared. (A third of a kilogram for one hand. Without it, a hand that can pull 150 N
  // would throw a part of a gram about, and tear it off its hinge.)
  const HAND_MASS = 24;
  // The pointer says where the hand is on the screen, not how deep. So along the line of sight the hand
  // gives way when what it holds does not come: it slips (at HAND_SLIP of the excess per second) until it
  // pulls with no more than HAND_DEPTH times the weight it carries. A lever that cannot leave its plane is
  // then not pulled out of it with all the hand's strength, and a loose part still goes where it is taken.
  const HAND_DEPTH = 1.5;
  const HAND_SLIP = 10;
  const RIM_FLAT = 0.05; // rad: a round edge that is tilted less than this touches the floor all round
  const FREE_DAMPING = 0.8; // 1/s: a joint that moves freely still comes to rest
  const HOLD_DAMPING = 4;
  const SPRING_HZ = 8; // "springs back": the spring a joint gets unless one is given
  const REST_TIME = 0.5; // s of stillness before the simulation stops computing
  const FAR = 200; // m: a part that gets this far away is put back

  // ------------------------------------------------------------------ vectors, quaternions, matrices
  const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const scale = (a, s) => [a[0] * s, a[1] * s, a[2] * s];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const len = (a) => Math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2]);
  const unit = (a) => { const l = len(a); return l < 1e-300 ? [0, 0, 0] : [a[0] / l, a[1] / l, a[2] / l]; };

  /** Two unit vectors that make a right-handed frame (u, v, a) with the unit vector ``a``. */
  function perpendicular(a) {
    const u = unit(cross(Math.abs(a[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0], a));
    return [u, cross(a, u)];
  }

  /** The rotation ``b`` followed by ``a``. */
  function qMul(a, b) {
    return [a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
      a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
      a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
      a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2]];
  }
  const qConj = (q) => [-q[0], -q[1], -q[2], q[3]];
  function qNormalize(q) {
    const n = Math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
    return n < 1e-300 ? [0, 0, 0, 1] : [q[0] / n, q[1] / n, q[2] / n, q[3] / n];
  }
  function qMatrix(q) {
    const [x, y, z, w] = q;
    return [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y),
      2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x),
      2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)];
  }
  /** The rotation about ``r`` by its length (radians). */
  function qFromRotvec(r) {
    const a = len(r);
    if (a < 1e-9) return qNormalize([0.5 * r[0], 0.5 * r[1], 0.5 * r[2], 1]);
    const s = Math.sin(0.5 * a) / a;
    return [r[0] * s, r[1] * s, r[2] * s, Math.cos(0.5 * a)];
  }
  /** The rotation vector (axis times angle, the angle within -pi..pi) of a unit quaternion. */
  function qRotvec(q) {
    let [x, y, z, w] = q;
    if (w < 0) { x = -x; y = -y; z = -z; w = -w; }
    const s = Math.sqrt(x * x + y * y + z * z);
    if (s < 1e-9) return [2 * x, 2 * y, 2 * z];
    const k = (2 * Math.atan2(s, w)) / s;
    return [x * k, y * k, z * k];
  }

  const mVec = (m, v) => [m[0] * v[0] + m[1] * v[1] + m[2] * v[2], m[3] * v[0] + m[4] * v[1] + m[5] * v[2],
    m[6] * v[0] + m[7] * v[1] + m[8] * v[2]];
  /** The transpose of ``m`` times ``v``. */
  const mtVec = (m, v) => [m[0] * v[0] + m[3] * v[1] + m[6] * v[2], m[1] * v[0] + m[4] * v[1] + m[7] * v[2],
    m[2] * v[0] + m[5] * v[1] + m[8] * v[2]];
  function mMul(a, b) {
    const o = new Array(9);
    for (let i = 0; i < 3; i++) {
      for (let j = 0; j < 3; j++) o[3 * i + j] = a[3 * i] * b[j] + a[3 * i + 1] * b[3 + j] + a[3 * i + 2] * b[6 + j];
    }
    return o;
  }
  const mTranspose = (m) => [m[0], m[3], m[6], m[1], m[4], m[7], m[2], m[5], m[8]];
  /** The inverse of a 3 x 3 matrix, or null when it has none. */
  function mInverse(m) {
    const [a, b, c, d, e, f, g, h, i] = m;
    const co0 = e * i - f * h;
    const co1 = f * g - d * i;
    const co2 = d * h - e * g;
    const det = a * co0 + b * co1 + c * co2;
    const size = Math.max(...m.map(Math.abs));
    if (!(Math.abs(det) > 1e-14 * size ** 3)) return null;
    const k = 1 / det;
    return [co0 * k, (c * h - b * i) * k, (b * f - c * e) * k, co1 * k, (a * i - c * g) * k, (c * d - a * f) * k,
      co2 * k, (b * g - a * h) * k, (a * e - b * d) * k];
  }
  /** R M R^T: a tensor given in a body's axes, in the axes the rotation matrix ``r`` turns them to. */
  const rotateInertia = (r, m) => mMul(mMul(r, m), mTranspose(r));
  /** The solution of [[a, b], [c, d]] s = (x, y); (0, 0) if the matrix is singular. */
  /** The inverse of a small symmetric positive definite matrix (an array of rows), or null if it has none. */
  function invert(m) {
    const n = m.length;
    const a = m.map((row, i) => [...row, ...row.map((_, j) => (i === j ? 1 : 0))]);
    for (let c = 0; c < n; c++) {
      const d = a[c][c];
      if (!(d > 1e-10 * m[c][c])) return null;
      for (let k = c; k < 2 * n; k++) a[c][k] /= d;
      for (let r = 0; r < n; r++) {
        const f = a[r][c];
        if (r === c || f === 0) continue;
        for (let k = c; k < 2 * n; k++) a[r][k] -= f * a[c][k];
      }
    }
    return a.map((row) => row.slice(n));
  }

  // ------------------------------------------------------------------ shapes (in their body's coordinates)
  /** A convex outline: corners, faces as planes [nx, ny, nz, d] (inside where n.p <= d), and edges as
   *  pairs of corners. ``floor`` lists the corners tested against the floor (default: all of them). */
  function makeHull(points, planes, edges, floor) {
    const center = scale(points.reduce(add, [0, 0, 0]), 1 / points.length);
    let radius = 0;
    for (const p of points) radius = Math.max(radius, len(sub(p, center)));
    const shell = points.slice();
    for (const [a, b] of edges) {
      for (let k = 1; k <= EDGE_SAMPLES; k++) {
        const f = k / (EDGE_SAMPLES + 1);
        shell.push(add(scale(points[a], 1 - f), scale(points[b], f)));
      }
    }
    return { kind: "hull", points, planes, edges, shell, floor: floor ? floor.map((i) => points[i]) : points,
      center, radius, hints: new Map() };
  }

  /** The hull of a box between two corners (for tests, and for bodies described without an outline). */
  function boxHull(lo, hi) {
    const points = [];
    for (const x of [lo[0], hi[0]]) for (const y of [lo[1], hi[1]]) for (const z of [lo[2], hi[2]]) points.push([x, y, z]);
    const planes = [[-1, 0, 0, -lo[0]], [1, 0, 0, hi[0]], [0, -1, 0, -lo[1]], [0, 1, 0, hi[1]], [0, 0, -1, -lo[2]], [0, 0, 1, hi[2]]];
    const edges = [];
    for (let a = 0; a < 8; a++) for (let b = a + 1; b < 8; b++) if ([1, 2, 4].includes(a ^ b)) edges.push([a, b]);
    return makeHull(points, planes, edges);
  }

  const makeSphere = (center, radius) => ({ kind: "sphere", center, radius });

  /** A full circle on a part's outside (the edge of a cylinder's end): on the floor its lowest point
   *  touches, wherever on the circle that is, so round parts roll instead of bumping along as polygons. */
  function makeRim(center, axis, radius) {
    const n = unit(axis);
    const [u, v] = perpendicular(n);
    const flat = [];
    for (let k = 0; k < 8; k++) {
      const a = (k * Math.PI) / 4;
      flat.push(add(center, add(scale(u, radius * Math.cos(a)), scale(v, radius * Math.sin(a)))));
    }
    return { kind: "rim", center, axis: n, radius, flat };
  }

  /** How far a point is inside a hull (negative: outside), and the face it is closest to. */
  function hullDepth(hull, p) {
    let best = -Infinity;
    let face = 0;
    for (let i = 0; i < hull.planes.length; i++) {
      const n = hull.planes[i];
      const d = n[0] * p[0] + n[1] * p[1] + n[2] * p[2] - n[3];
      if (d > best) { best = d; face = i; if (d > 0) break; }
    }
    return [-best, face];
  }

  /** The point of a hull closest to an outside point, and its distance. */
  function hullClosest(hull, p) {
    let dist = -Infinity;
    let face = 0;
    for (let i = 0; i < hull.planes.length; i++) {
      const n = hull.planes[i];
      const d = n[0] * p[0] + n[1] * p[1] + n[2] * p[2] - n[3];
      if (d > dist) { dist = d; face = i; }
    }
    const n = hull.planes[face];
    const q = [p[0] - n[0] * dist, p[1] - n[1] * dist, p[2] - n[2] * dist];
    const tol = 1e-9 * (hull.radius || 1);
    if (hull.planes.every((m) => m[0] * q[0] + m[1] * q[1] + m[2] * q[2] - m[3] <= tol)) return [q, dist];
    let best = hull.points[0];
    let bestD = Infinity;
    for (const [a, b] of hull.edges) {
      const pa = hull.points[a];
      const ab = sub(hull.points[b], pa);
      const t = Math.max(0, Math.min(1, dot(sub(p, pa), ab) / (dot(ab, ab) || 1)));
      const c = add(pa, scale(ab, t));
      const d = len(sub(p, c));
      if (d < bestD) { best = c; bestD = d; }
    }
    return [best, bestD];
  }

  /** The points of a shape that are below the plane n.p = offset, each with its height above it
   *  (negative): [[point in the body's coordinates, height]]. */
  function floorPoints(shape, body, normal, offset) {
    const out = [];
    if (shape.kind === "sphere") {
      const c = body.world(shape.center);
      const h = dot(normal, c) - offset - shape.radius;
      if (h < 0) out.push([body.local(sub(c, scale(normal, shape.radius))), h]);
      return out;
    }
    if (shape.kind === "rim") {
      const down = mtVec(body.R, scale(normal, -1));
      const d = sub(down, scale(shape.axis, dot(down, shape.axis)));
      const size = len(d);
      // Its lowest point touches. Lying flat, every point is as low as the others; and nearly flat, all that
      // are under the floor count, or the part would rock from one side to the other with every step.
      const lowest = size < 1e-4 ? [] : [add(shape.center, scale(d, shape.radius / size))];
      if (size < RIM_FLAT) lowest.push(...shape.flat);
      for (const p of lowest) {
        const h = dot(normal, body.world(p)) - offset;
        if (h < 0) out.push([p, h]);
      }
      return out;
    }
    if (dot(normal, body.world(shape.center)) - offset > shape.radius) return out;
    const n = mtVec(body.R, normal); // the plane in the body's coordinates
    const d = offset - dot(normal, body.x);
    for (const p of shape.floor) {
      const h = n[0] * p[0] + n[1] * p[1] + n[2] * p[2] - d;
      if (h < 0) out.push([p, h]);
    }
    return out;
  }

  /** Where two shapes overlap: [[point on a, point on b, normal from b towards a, depth]], the points in
   *  each body's coordinates and the normal in the world's. Rims only meet the floor. */
  function pairContacts(a, A, b, B) {
    if (a.kind === "rim" || b.kind === "rim") return [];
    const ca = A.world(a.center);
    const cb = B.world(b.center);
    const reach = a.radius + b.radius;
    const gap = sub(ca, cb);
    if (dot(gap, gap) > reach * reach) return [];
    if (a.kind === "sphere" && b.kind === "sphere") {
      const dist = len(gap);
      const n = dist > 1e-12 ? scale(gap, 1 / dist) : [0, 0, 1];
      return [[A.local(sub(ca, scale(n, a.radius))), B.local(add(cb, scale(n, b.radius))), n, reach - dist]];
    }
    if (a.kind === "sphere") return sphereHull(a, A, b, B, 1);
    if (b.kind === "sphere") return sphereHull(b, B, a, A, -1).map(([ps, ph, n, d]) => [ph, ps, n, d]);
    const found = shellInHull(a, A, b, B, 1);
    for (const [pb, pa, n, d] of shellInHull(b, B, a, A, -1)) found.push([pa, pb, n, d]);
    return thin(found, A);
  }

  /** [[point on the sphere, point on the hull, normal from the hull to the sphere times sign, depth]]. */
  function sphereHull(s, S, h, H, sign) {
    const centre = S.world(s.center);
    const c = H.local(centre);
    let [depth, face] = hullDepth(h, c);
    let n;
    let onHull;
    if (depth >= 0) { // the centre is inside the hull: out through the nearest face
      n = h.planes[face].slice(0, 3);
      onHull = add(c, scale(n, depth));
      depth += s.radius;
    } else {
      let dist;
      [onHull, dist] = hullClosest(h, c);
      if (dist >= s.radius) return [];
      n = unit(sub(c, onHull));
      depth = s.radius - dist;
    }
    const worldN = mVec(H.R, n);
    return [[S.local(sub(centre, scale(worldN, s.radius))), onHull, scale(worldN, sign), depth]];
  }

  /** The shell points of hull ``a`` that are inside hull ``b``: [[point on a, point on b, b's face normal
   *  times sign, depth]]. All of them are pushed out through one face of ``b``: the one ``a`` as a whole
   *  is least far behind (the face it rests on). A face per point would send the corners of a box that
   *  sits flush on an equal one out sideways, since they are exactly on its side faces. */
  function shellInHull(a, A, b, B, sign) {
    const t = mtVec(B.R, sub(A.x, B.x));
    const r = mMul(mTranspose(B.R), A.R); // from a's coordinates to b's
    const into = (p) => [r[0] * p[0] + r[1] * p[1] + r[2] * p[2] + t[0], r[3] * p[0] + r[4] * p[1] + r[5] * p[2] + t[1],
      r[6] * p[0] + r[7] * p[1] + r[8] * p[2] + t[2]];
    const corners = a.points.map(into);
    const c = into(a.center);
    const planes = b.planes;
    // The face found for this pair last time is tried first, and a face that a's centre is farther
    // behind than the best so far cannot be it.
    const hint = b.hints.get(a) || 0;
    let best = -Infinity;
    let face = -1;
    for (let k = -1; k < planes.length; k++) {
      const i = k < 0 ? hint : k;
      if (k === hint || i >= planes.length) continue;
      const n = planes[i];
      if (n[0] * c[0] + n[1] * c[1] + n[2] * c[2] - n[3] <= best) continue;
      let behind = Infinity;
      for (const x of corners) {
        const d = n[0] * x[0] + n[1] * x[1] + n[2] * x[2];
        if (d < behind) behind = d;
      }
      behind -= n[3];
      if (behind > best) { best = behind; face = i; if (behind >= 0) break; }
    }
    if (face >= 0) b.hints.set(a, face);
    if (best >= 0 || face < 0) return [];
    const n = planes[face];
    const tol = 1e-3 * b.radius; // points on the edge of the face count as on it
    const out = [];
    const count = corners.length;
    for (let k = 0; k < a.shell.length; k++) { // the corners come first in the shell
      const x = k < count ? corners[k] : into(a.shell[k]);
      const d = n[0] * x[0] + n[1] * x[1] + n[2] * x[2] - n[3];
      if (d >= 0) continue;
      let inside = true;
      for (const o of planes) if (o[0] * x[0] + o[1] * x[1] + o[2] * x[2] - o[3] > tol) { inside = false; break; }
      if (!inside) continue;
      out.push([a.shell[k], [x[0] - n[0] * d, x[1] - n[1] * d, x[2] - n[2] * d], scale(mVec(B.R, n), sign), -d]);
    }
    return out;
  }

  /** At most MAX_PAIR_CONTACTS of the contacts: the deepest, then those farthest from the ones kept. */
  function thin(found, A) {
    if (found.length <= MAX_PAIR_CONTACTS) return found;
    const where = found.map((f) => A.world(f[0]));
    let first = 0;
    for (let i = 1; i < found.length; i++) if (found[i][3] > found[first][3]) first = i;
    const keep = [first];
    const far = where.map((p) => len(sub(p, where[first])));
    while (keep.length < MAX_PAIR_CONTACTS) {
      let k = 0;
      for (let i = 1; i < far.length; i++) if (far[i] > far[k]) k = i;
      if (far[k] <= 0) break;
      keep.push(k);
      for (let i = 0; i < far.length; i++) far[i] = Math.min(far[i], len(sub(where[i], where[k])));
    }
    return keep.map((i) => found[i]);
  }

  // ------------------------------------------------------------------ bodies
  /** A rigid body. Its coordinates have their origin at the centre of mass and are parallel to the
   *  world's at the start; ``inertia`` is the tensor about the centre of mass in those axes (rows). */
  class Body {
    constructor(name, opts = {}) {
      this.name = name;
      this.label = opts.label || name;
      this.held = !!opts.held; // grounded in the assembly: in place while the world holds the base
      this.mass = opts.mass > 0 ? opts.mass : 0;
      this.I = ZERO_M;
      this.invI = ZERO_M;
      if (this.mass) {
        this.I = [].concat(...opts.inertia);
        this.invI = mInverse(this.I);
        if (!this.invI) this.mass = 0;
      }
      this.fixed = !this.mass; // nothing to weigh: it never moves
      this.x0 = (opts.position || ZERO).slice();
      this.shapes = [];
      this.radius = 0; // of the ball around the centre of mass that holds every shape
      this.im = 0; // 1 / mass while it can move, 0 while it is held
      this.Iw = ZERO_M; // the inverse inertia in the world's axes, likewise
      this.heft = 1; // below 1 in a hand: the part's share of the mass that has to be moved (see HAND_MASS)
      this.reset();
    }

    reset() {
      this.x = this.x0;
      this.q = [0, 0, 0, 1];
      this.R = IDENTITY;
      this.v = ZERO;
      this.w = ZERO;
      this.xn = this.x; this.qn = this.q; this.Rn = this.R;
      this.vp = ZERO; this.wp = ZERO;
    }

    addShape(shape) {
      this.shapes.push(shape);
      if (shape.kind !== "rim") this.radius = Math.max(this.radius, len(shape.center) + shape.radius);
    }

    world(local) { return add(this.x, mVec(this.R, local)); }

    local(point) { return mtVec(this.R, sub(point, this.x)); }

    /** The velocity of the point of the body at ``r`` from its centre of mass (world axes). */
    velocityAt(r) { return add(this.v, cross(this.w, r)); }

    turn(rotvec) {
      this.q = qNormalize(qMul(qFromRotvec(rotvec), this.q));
      this.R = qMatrix(this.q);
    }

    /** Move by what the impulse-like ``lin`` (through the centre of mass) and ``ang`` (a moment) do. */
    push(lin, ang) {
      const m = this.im;
      if (m === 0) return;
      this.x = [this.x[0] + lin[0] * m, this.x[1] + lin[1] * m, this.x[2] + lin[2] * m];
      this.turn(mVec(this.Iw, ang));
    }

    /** Change the velocities by an impulse through the centre of mass and an angular impulse. */
    kick(lin, ang) {
      const m = this.im;
      if (m === 0) return;
      this.v = [this.v[0] + lin[0] * m, this.v[1] + lin[1] * m, this.v[2] + lin[2] * m];
      this.w = add(this.w, mVec(this.Iw, ang));
    }

    /** How the body answers a force along ``lin`` with the moment ``ang``: how far that moves it along them. */
    mobility(lin, ang) {
      if (this.im === 0) return 0;
      return this.im * dot(lin, lin) + dot(ang, mVec(this.Iw, ang));
    }

    kineticEnergy() {
      if (this.im === 0) return 0;
      const wb = mtVec(this.R, this.w);
      return 0.5 * this.mass * dot(this.v, this.v) + 0.5 * dot(wb, mVec(this.I, wb));
    }
  }

  // ------------------------------------------------------------------ joints
  /** One coordinate of a joint: the angle of a revolute or cylindrical joint (radians), or the travel of
   *  a slider or cylindrical joint (m). It has stops (``lo``, ``hi``) and one of three ways to behave:
   *  "free"; "spring": a return spring of rate ``stiffness`` takes it back to ``rest``, preloaded with
   *  ``preload`` so that it gets there against the weight it carries; or "hold": it stays where it is put
   *  until more than ``friction`` moves it. */
  class Axis {
    constructor(joint, kind, start) {
      this.joint = joint;
      this.kind = kind; // "angle" or "slide"
      this.start = start;
      this.lo = null;
      this.hi = null;
      this.mode = "free";
      this.stiffness = 0; // N m/rad or N/m
      this.preload = 0; // N m or N: what the return spring still pushes with at rest
      this.friction = 0; // N m or N
      this.damping = FREE_DAMPING; // 1/s: how fast it comes to rest by itself
      this.natural = null; // {stiffness, preload, friction} that suit what the joint carries (World.feel)
      this.firmness = 1; // the spring and the friction as a multiple of those
      this.rest = start;
      this.reset();
      this.w = 0;
      this.lin = ZERO; this.angA = ZERO; this.angB = ZERO; // what a push along the coordinate is, by itself
      this.pLin = ZERO; this.pAngA = ZERO; this.pAngB = ZERO; // and with what the joint answers it with
    }

    raw() {
      const j = this.joint;
      const { a, b } = j;
      if (this.kind === "angle") {
        const x2 = mVec(b.R, j.xb);
        return Math.atan2(dot(x2, mVec(a.R, j.ya)), dot(x2, mVec(a.R, j.xa)));
      }
      return dot(sub(b.world(j.pb), a.world(j.pa)), mVec(a.R, j.za));
    }

    reset() {
      this.value = this.start;
      this.rate = 0;
      this.last = this.raw();
      this.base = this.kind === "slide" ? this.value - this.last : 0;
      this.vn = this.value;
      this.spring = 0; this.rub = 0; this.stopHi = 0; this.stopLo = 0;
      this.effort = 0; // the torque or force of its stop, spring and friction in the last step
      this.atStop = 0; // -1 at the lower stop, 1 at the upper one
    }

    /** Where the joint is now. Angles are followed through whole turns. */
    measure() {
      const raw = this.raw();
      if (this.kind === "angle") this.value += ((((raw - this.last + Math.PI) % TWO_PI) + TWO_PI) % TWO_PI) - Math.PI;
      else this.value = this.base + raw;
      this.last = raw;
      return this.value;
    }

    prepare() {
      const j = this.joint;
      const { a, b } = j;
      if (this.kind === "angle") {
        this.lin = ZERO; this.angA = j.z; this.angB = j.z;
      } else {
        this.lin = j.z; this.angA = cross(j.raLine, j.z); this.angB = cross(j.rb, j.z);
      }
      // A push along the coordinate must not pull the joint apart: the joint answers it with pushes of its
      // own (a lever turns about its pin, not about its centre of mass), and what moves is the heavier for it.
      const ia = mVec(a.Iw, this.angA);
      const ib = mVec(b.Iw, this.angB);
      const im = a.im + b.im;
      const alone = im * dot(this.lin, this.lin) + dot(this.angA, ia) + dot(this.angB, ib);
      let w = alone;
      let lin = this.lin;
      let angA = this.angA;
      let angB = this.angB;
      if (j.kinv) {
        const { rows, kinv } = j;
        const c = rows.map((r) => im * dot(r.lin, this.lin) + dot(r.angA, ia) + dot(r.angB, ib));
        for (let i = 0; i < rows.length; i++) {
          let mu = 0;
          for (let k = 0; k < rows.length; k++) mu -= kinv[i][k] * c[k];
          w += c[i] * mu;
          lin = add(lin, scale(rows[i].lin, mu));
          angA = add(angA, scale(rows[i].angA, mu));
          angB = add(angB, scale(rows[i].angB, mu));
        }
      }
      this.w = w > 1e-9 * alone ? w : 0;
      this.pLin = lin; this.pAngA = angA; this.pAngB = angB;
      this.vn = this.value;
      this.spring = 0; this.rub = 0; this.stopHi = 0; this.stopLo = 0;
    }

    apply(lam) {
      if (!lam) return;
      const { a, b } = this.joint;
      b.push(scale(this.pLin, lam), scale(this.pAngB, lam));
      a.push(scale(this.pLin, -lam), scale(this.pAngA, -lam));
    }

    solve(h) {
      const w = this.w;
      if (!(w > 0)) return;
      let q = this.measure();
      if (this.mode === "spring") {
        // back to rest, with no more than the spring has there: its preload and its rate times how far
        // the joint was from rest at the start of the step
        const limit = (this.preload + this.stiffness * Math.abs(this.vn - this.rest)) * h * h;
        const total = Math.max(-limit, Math.min(limit, this.spring - (q - this.rest) / w));
        this.apply(total - this.spring);
        q += (total - this.spring) * w;
        this.spring = total;
      } else if (this.mode === "hold" && this.friction > 0) {
        // back to where it was at the start of the step, as far as the friction can
        const limit = this.friction * h * h;
        const total = Math.max(-limit, Math.min(limit, this.rub - (q - this.vn) / w));
        this.apply(total - this.rub);
        q += (total - this.rub) * w;
        this.rub = total;
      }
      // The stops come last and only push back. What a stop has pushed in this step is kept, so that it
      // eases off again when a later round finds that the spring or a hand carries part of the load.
      if (this.hi !== null) {
        const total = Math.min(0, this.stopHi - (q - this.hi) / w);
        this.apply(total - this.stopHi);
        q += (total - this.stopHi) * w;
        this.stopHi = total;
      }
      if (this.lo !== null) {
        const total = Math.max(0, this.stopLo - (q - this.lo) / w);
        this.apply(total - this.stopLo);
        this.stopLo = total;
      }
    }

    speed() {
      const { a, b } = this.joint;
      return dot(this.lin, sub(b.v, a.v)) + dot(this.angB, b.w) - dot(this.angA, a.w);
    }

    finish(h) {
      const before = this.vn;
      this.measure();
      this.rate = (this.value - before) / h;
      this.effort = (this.stopHi + this.stopLo + this.spring + this.rub) / (h * h);
      this.atStop = this.stopHi < 0 ? 1 : this.stopLo > 0 ? -1 : 0;
      if (!(this.w > 0)) return;
      // a damper, so that the joint comes to rest: light when free, as the spring needs when sprung
      let c = this.damping;
      if (this.mode === "spring") c = Math.max(c, 1.2 * Math.sqrt(this.stiffness * this.w), HOLD_DAMPING);
      else if (this.mode === "hold") c = HOLD_DAMPING;
      const p = (-this.speed() * Math.min(1, c * h)) / this.w;
      const { a, b } = this.joint;
      b.kick(scale(this.pLin, p), scale(this.pAngB, p));
      a.kick(scale(this.pLin, -p), scale(this.pAngA, -p));
    }

    /** A softer (below 1) or firmer (above 1) spring and friction than suit what the joint carries. */
    setFirmness(k) {
      this.firmness = k > 0 ? k : 1;
      const n = this.natural;
      if (!n) return;
      this.stiffness = n.stiffness * this.firmness;
      this.preload = n.preload * this.firmness;
      this.friction = n.friction * this.firmness;
    }

    /** The spring and the friction this axis gets when none is given: a spring that swings what the
     *  joint carries at SPRING_HZ, and a preload and a friction that hold it against its own weight
     *  twice over. */
    defaults(gravity) {
      const inertia = this.w > 0 ? 1 / this.w : 0;
      const { a, b } = this.joint;
      const mass = Math.min(a.im > 0 ? a.mass : Infinity, b.im > 0 ? b.mass : Infinity);
      const g = len(gravity) || 9.80665;
      const weight = Number.isFinite(mass) ? 2 * g * (this.kind === "angle" ? Math.sqrt(inertia * mass) : mass) : 0;
      return { stiffness: inertia * (TWO_PI * SPRING_HZ) ** 2, preload: weight, friction: weight };
    }
  }

  /** A joint between two bodies. ``point`` and ``axis`` are in world coordinates as the bodies are now:
   *  the joint keeps the two bodies' points there together, and the axis is what a revolute or
   *  cylindrical joint turns about and a slider or cylindrical joint slides along. Angles are those of
   *  body ``b`` about the axis relative to body ``a``, travel is ``b``'s along it. */
  class Joint {
    constructor(name, kind, a, b, point, axis, start = 0, startSlide = 0) {
      this.name = name;
      this.label = name;
      this.kind = kind;
      this.a = a;
      this.b = b;
      const z = unit(axis);
      const [x, y] = perpendicular(z);
      this.pa = a.local(point); this.pb = b.local(point);
      this.za = mtVec(a.R, z); this.xa = mtVec(a.R, x); this.ya = mtVec(a.R, y);
      this.zb = mtVec(b.R, z); this.xb = mtVec(b.R, x);
      this.qa = qConj(a.q); this.qb = qConj(b.q); // frames that coincide now
      this.z = z; this.u = x; this.vdir = y;
      this.ra = ZERO; this.rb = ZERO; this.raLine = ZERO;
      this.axes = {};
      if (kind === "revolute" || kind === "cylindrical") this.axes.angle = new Axis(this, "angle", start);
      if (kind === "slider") this.axes.slide = new Axis(this, "slide", start);
      if (kind === "cylindrical") this.axes.slide = new Axis(this, "slide", startSlide);
      this.list = Object.values(this.axes);
      this.rows = []; // what the joint holds: its point, and the directions that must stay together
      this.kinv = null;
      this.force = ZERO; // what the joint did to body b in the last step (N)
      this.lamF = ZERO;
    }

    /** The coordinate the user works: the angle of a turning joint, the travel of a sliding one. */
    axis() { return this.axes.angle || this.axes.slide || null; }

    reset() { for (const ax of this.list) ax.reset(); }

    prepare() {
      const { a, b, kind } = this;
      this.ra = mVec(a.R, this.pa); this.rb = mVec(b.R, this.pb);
      this.z = mVec(a.R, this.za); this.u = mVec(a.R, this.xa); this.vdir = mVec(a.R, this.ya);
      this.raLine = sub(add(b.x, this.rb), a.x); // the point of a that is where b's point is now
      this.lamF = ZERO;
      // What the joint holds, as rows: the two points together (across the axis only, for a joint that
      // slides), and the directions that must not turn against each other. A push along row i moves b by
      // (lin, angB) and a by the opposite of (lin, angA); k says how each row answers each push.
      const sliding = kind === "slider" || kind === "cylindrical";
      const across = [this.u, this.vdir];
      const rows = [];
      for (const d of sliding ? across : AXES) rows.push({ turn: false, lin: d, angA: cross(this.raLine, d), angB: cross(this.rb, d) });
      const turns = kind === "fixed" || kind === "slider" ? AXES : kind === "ball" ? [] : across;
      for (const d of turns) rows.push({ turn: true, lin: ZERO, angA: d, angB: d });
      for (const r of rows) { r.ia = mVec(a.Iw, r.angA); r.ib = mVec(b.Iw, r.angB); }
      const im = a.im + b.im;
      this.rows = rows;
      this.kinv = invert(rows.map((r) => rows.map((s) => im * dot(r.lin, s.lin) + dot(s.angA, r.ia) + dot(s.angB, r.ib))));
      for (const ax of this.list) ax.prepare();
    }

    /** Bring the joint's point and its directions together, all at once. */
    plain() {
      const { a, b, kind, rows, kinv } = this;
      if (!kinv) return;
      const apart = sub(b.world(this.pb), a.world(this.pa));
      let turned = ZERO;
      if (kind === "fixed" || kind === "slider") turned = qRotvec(qMul(qMul(b.q, this.qb), qConj(qMul(a.q, this.qa))));
      else if (kind !== "ball") turned = cross(mVec(a.R, this.za), mVec(b.R, this.zb));
      const off = rows.map((r) => (r.turn ? dot(turned, r.angB) : dot(apart, r.lin)));
      let lin = ZERO;
      let angA = ZERO;
      let angB = ZERO;
      for (let i = 0; i < rows.length; i++) {
        let lam = 0;
        for (let k = 0; k < rows.length; k++) lam -= kinv[i][k] * off[k];
        if (lam === 0) continue;
        lin = add(lin, scale(rows[i].lin, lam));
        angA = add(angA, scale(rows[i].angA, lam));
        angB = add(angB, scale(rows[i].angB, lam));
      }
      b.push(lin, angB);
      a.push(scale(lin, -1), scale(angA, -1));
      this.lamF = add(this.lamF, lin);
    }

    solve(h) {
      this.plain();
      if (!this.list.length) return;
      for (const ax of this.list) ax.solve(h);
      this.plain(); // a stop turns the part straight on, not round the pin: put it back on the pin
    }

    finish(h) {
      this.force = scale(this.lamF, 1 / (h * h));
      for (const ax of this.list) ax.finish(h);
    }
  }

  // ------------------------------------------------------------------ contacts
  class Contact {
    constructor(a, la, b, lb, n, rolling) {
      this.a = a; this.la = la; this.b = b; this.lb = lb; this.n = n;
      this.ra = mVec(a.Rn, la); this.rb = mVec(b.Rn, lb);
      this.pa0 = add(a.xn, this.ra); this.pb0 = add(b.xn, this.rb); // where the two points were before the step
      this.rolling = !!rolling;
      if (rolling) {
        // a round shape touches with a different point every step: the force acts where it touches now
        this.ra = mVec(a.R, la); this.rb = mVec(b.R, lb);
      }
      this.w = a.mobility(n, cross(this.ra, n)) + b.mobility(n, cross(this.rb, n));
      this.acc = 0;
      this.fric = ZERO;
      this.pre = dot(sub(add(a.vp, cross(a.wp, this.ra)), add(b.vp, cross(b.wp, this.rb))), n);
    }
  }

  /** Push the touching points apart, then hold them against sliding. The pushes come first and go round
   *  several times, back and forth: one body's contacts affect each other, and friction must only see
   *  the sliding that is left when they agree (a box that lands flat must not be kicked sideways). */
  function solveContacts(contacts, mu) {
    const many = contacts.length > 1;
    for (let sweep = 0; sweep < (many ? 4 : 1); sweep++) {
      for (let k = 0; k < contacts.length; k++) {
        const c = contacts[sweep % 2 ? contacts.length - 1 - k : k];
        if (!(c.w > 0)) continue;
        const { a, b } = c;
        const gap = dot(sub(a.world(c.la), b.world(c.lb)), c.n);
        const total = Math.max(0, c.acc - gap / c.w);
        const lam = total - c.acc;
        if (lam !== 0) {
          const fn = scale(c.n, lam);
          a.push(fn, cross(c.ra, fn));
          b.push(scale(fn, -1), cross(fn, c.rb));
          c.acc = total;
        }
      }
    }
    if (!(mu > 0)) return;
    for (let sweep = 0; sweep < (many ? 4 : 1); sweep++) {
      for (let k = 0; k < contacts.length; k++) {
        const c = contacts[sweep % 2 ? contacts.length - 1 - k : k];
        if (!(c.acc > 0)) continue;
        // friction: hold the two points where they were against each other, as far as mu times the
        // normal force can
        const { a, b, n } = c;
        let slip = sub(sub(a.world(c.la), c.pa0), sub(b.world(c.lb), c.pb0));
        slip = sub(slip, scale(n, dot(slip, n)));
        const dist = len(slip);
        if (dist < 1e-15) continue;
        const t = scale(slip, 1 / dist);
        const wt = a.mobility(t, cross(c.ra, t)) + b.mobility(t, cross(c.rb, t));
        if (!(wt > 0)) continue;
        let want = add(c.fric, scale(t, -dist / wt));
        const size = len(want);
        const limit = mu * c.acc;
        if (size > limit) want = scale(want, limit / size);
        const d = sub(want, c.fric);
        a.push(d, cross(c.ra, d));
        b.push(scale(d, -1), cross(d, c.rb));
        c.fric = want;
      }
    }
  }

  // ------------------------------------------------------------------ the world
  class World {
    /** ``data``: what GET .../physics answers (see the top of this file), or nothing for an empty world
     *  that tests fill with addBody and addJoint. */
    constructor(data, options = {}) {
      this.gravity = [0, 0, -9.80665];
      this.floor = 0; // the height (m) of the floor that bodies rest on
      this.ground = new Body("floor");
      this.bodies = [];
      this.joints = [];
      this.pairs = []; // bodies that collide with each other
      this.friction = FRICTION;
      this.restitution = RESTITUTION;
      this.rolling = ROLLING;
      this.h = options.step || STEP;
      this.pending = 0; // time asked for that is less than a step: it is taken with the next call
      this.iterations = 2;
      this.holdBase = options.holdBase !== false;
      this.hand = null; // what the user has hold of: {body, local, target, force, pull, limit}
      this.handStrength = options.handStrength === undefined ? Infinity : options.handStrength; // N
      this.handStiffness = options.handStiffness || HAND_STIFFNESS; // N/m
      this.time = 0;
      this.asleep = false;
      this.calm = 0;
      this.notes = [];
      if (data) this.load(data);
    }

    load(data) {
      if (data.gravity) this.gravity = data.gravity.slice();
      this.floor = (data.floor || 0) * MM;
      this.notes = (data.notes || []).slice();
      for (const src of data.bodies || []) {
        const cog = src.cog || [0, 0, 0];
        const body = new Body(src.name, {
          label: src.label, held: src.held, mass: src.mass, position: scale(cog, MM),
          inertia: src.inertia ? src.inertia.map((row) => row.map((x) => x * MM * MM)) : null,
        });
        body.parts = src.parts || [src.label || src.name];
        body.objects = src.objects || [src.name];
        const here = (p) => scale(sub(p, cog), MM);
        for (const s of src.shapes || []) {
          if (s.sphere) body.addShape(makeSphere(here(s.sphere[0]), s.sphere[1] * MM));
          else if (s.rim) body.addShape(makeRim(here(s.rim[0]), s.rim[1], s.rim[2] * MM));
          else if (s.points && s.planes) {
            body.addShape(makeHull(s.points.map(here), s.planes.map((n) => [n[0], n[1], n[2], (n[3] - dot(n, cog)) * MM]),
              s.edges || [], s.floor));
          }
        }
        if (!body.shapes.length) body.fixed = true; // nothing it could rest on: it stays where it is
        this.addBody(body);
      }
      for (const src of data.joints || []) {
        const a = this.bodies[src.a];
        const b = this.bodies[src.b];
        if (!a || !b || a === b) continue;
        const turning = src.kind === "revolute" || src.kind === "cylindrical";
        const joint = new Joint(src.name, src.kind, a, b, scale(src.point, MM), src.axis,
          turning ? (src.angle || 0) * DEG : (src.length || 0) * MM, (src.length || 0) * MM);
        joint.label = src.label || src.name;
        const limit = (value, k) => (value === null || value === undefined ? null : value * k);
        if (joint.axes.angle) { joint.axes.angle.lo = limit(src.min_angle, DEG); joint.axes.angle.hi = limit(src.max_angle, DEG); }
        if (joint.axes.slide) { joint.axes.slide.lo = limit(src.min_length, MM); joint.axes.slide.hi = limit(src.max_length, MM); }
        this.addJoint(joint);
      }
      this.settle();
    }

    addBody(body) { this.bodies.push(body); return body; }

    addJoint(joint) { this.joints.push(joint); return joint; }

    /** Call after the bodies and joints are in: decides what is held, which bodies can collide, and how
     *  many rounds the joints need. */
    settle() {
      this.applyHold();
      const jointed = new Set(this.joints.map((j) => pairKey(j.a, j.b)));
      this.pairs = [];
      this.apart = []; // [label, label] of bodies whose outlines overlap at the start
      const all = this.bodies.filter((b) => b.shapes.length);
      for (let i = 0; i < all.length; i++) {
        for (let k = i + 1; k < all.length; k++) {
          const a = all[i];
          const b = all[k];
          if ((a.fixed && b.fixed) || jointed.has(pairKey(a, b))) continue; // their shapes meet at the joint
          let deepest = 0;
          for (const sa of a.shapes) for (const sb of b.shapes) for (const c of pairContacts(sa, a, sb, b)) deepest = Math.max(deepest, c[3]);
          if (deepest > OVERLAP) this.apart.push([a.label, b.label]);
          else this.pairs.push([a, b]);
        }
      }
      // joints in a closed loop (a four-bar, a slider-crank) pull on each other
      this.iterations = this.joints.length > this.bodies.filter((b) => !b.fixed).length ? 4 : 2;
      this.feel();
    }

    /** Give every joint the spring and the friction that suit what it carries now (times its firmness). */
    feel() {
      this.prepare();
      for (const j of this.joints) {
        for (const ax of j.list) {
          const d = ax.defaults(this.gravity);
          if (!(d.stiffness > 0)) continue; // both sides are held: it keeps what it had
          ax.natural = d;
          ax.setFirmness(ax.firmness);
        }
      }
    }

    applyHold() {
      for (const b of this.bodies) {
        const moves = !b.fixed && !(b.held && this.holdBase);
        b.im = moves ? b.heft / b.mass : 0;
        if (!moves) { b.Iw = ZERO_M; b.v = ZERO; b.w = ZERO; }
      }
    }

    /** Hold the grounded parts in place (true), or let go of them so the whole model can be handled. */
    setHoldBase(on) {
      this.holdBase = !!on;
      this.applyHold();
      if (this.hand) this.hand.carried = this.carried(this.hand.body);
      this.feel(); // what the joints carry has changed
      this.wake();
    }

    /** Everything back where it started, at rest. */
    reset() {
      for (const b of this.bodies) b.reset();
      for (const j of this.joints) j.reset();
      this.release();
      this.time = 0;
      this.pending = 0;
      this.wake();
    }

    wake() {
      this.asleep = false;
      this.calm = 0;
      for (const b of this.bodies) b.seen = null;
    }

    moving() { return this.bodies.filter((b) => b.im > 0); }

    // -- the hand -------------------------------------------------------------
    /** Take hold of a body at a point (world coordinates, m). */
    grab(body, point) {
      this.release();
      this.hand = { body, local: body.local(point), target: point.slice(), sight: null, deep: 0, carried: this.carried(body),
        force: [0, 0, 0], felt: [0, 0, 0], pull: 0, acc: 0, limited: false };
      this.wake();
      return this.hand;
    }

    /** Move the hand to a point (m): what it holds follows as far as the hand's strength allows. With
     *  ``sight`` (the direction the user looks along), the point is where the hand is seen, and how deep it
     *  is matters less: along that direction the hand gives way to what does not come (see HAND_DEPTH). */
    moveHand(target, sight = null) {
      if (!this.hand) return;
      this.hand.target = target.slice();
      this.hand.sight = sight ? unit(sight) : null;
      if (!sight) this.hand.deep = 0;
      this.wake();
    }

    /** The mass (kg) that hangs on a body when it is lifted: its own and that of what joints tie to it. */
    carried(body) {
      const seen = new Set([body]);
      const queue = [body];
      let mass = 0;
      while (queue.length) {
        const b = queue.pop();
        if (b.im === 0) continue; // held: it carries, it is not carried
        mass += b.mass;
        for (const j of this.joints) {
          const other = j.a === b ? j.b : j.b === b ? j.a : null;
          if (other && !seen.has(other)) { seen.add(other); queue.push(other); }
        }
      }
      return mass;
    }

    release() {
      if (this.hand) {
        const b = this.hand.body;
        b.heft = 1;
        if (b.im > 0) b.im = 1 / b.mass;
      }
      this.hand = null;
      this.wake();
    }

    /** The mass of the hand itself (kg), which moves with what it holds. */
    handMass() { return HAND_MASS * this.handStiffness * this.h * this.h; }

    solveHand(h) {
      const hand = this.hand;
      const b = hand.body;
      if (b.im === 0) return;
      const r = mVec(b.R, hand.local);
      let d = sub(hand.target, add(b.x, r));
      if (hand.sight) d = sub(d, scale(hand.sight, hand.deep));
      const dist = len(d);
      if (dist < 1e-12) return;
      const n = scale(d, 1 / dist);
      const ang = cross(r, n);
      const w = b.mobility(n, ang);
      if (!(w > 0)) return;
      const soft = 1 / (this.handStiffness * h * h);
      let total = hand.acc + (dist - soft * hand.acc) / (w + soft);
      const limit = this.handStrength * h * h;
      hand.limited = total > limit;
      total = Math.max(0, Math.min(limit, total));
      const lam = total - hand.acc;
      b.push(scale(n, lam), scale(ang, lam));
      hand.acc = total;
      hand.dir = n;
    }

    // -- stepping -------------------------------------------------------------
    prepare() {
      const held = this.hand && this.hand.body;
      for (const b of this.bodies) {
        b.xn = b.x; b.qn = b.q; b.Rn = b.R;
        if (b.im === 0) continue;
        if (b === held) { // as hard to move as the part and the hand together; its weight stays its own
          b.heft = b.mass / (b.mass + this.handMass());
          b.im = b.heft / b.mass;
        }
        b.Iw = rotateInertia(b.R, b.invI);
        if (b.heft !== 1) b.Iw = b.Iw.map((x) => x * b.heft);
      }
      for (const j of this.joints) j.prepare();
    }

    /** Advance by ``dt`` seconds; returns the number of steps taken (0 while everything is at rest and
     *  nothing is held). Every step is ``h`` long, and what is left of ``dt`` waits for the next call: a
     *  short step would turn the little that a stop or a contact is still off by into a large speed. */
    step(dt) {
      if (this.asleep || !(dt > 0)) return 0;
      const h = this.h;
      this.pending += dt;
      let n = 0;
      while (this.pending > h * (1 - 1e-9)) {
        this.substep(h);
        this.pending = Math.max(0, this.pending - h);
        n += 1;
      }
      // At rest when nothing has moved for a while. Speeds alone would never say so: bodies that rest on
      // each other tremble by a micrometre from step to step.
      let still = !this.hand;
      for (const b of this.bodies) {
        if (b.im === 0) continue;
        if (!(Math.abs(b.x[0]) + Math.abs(b.x[1]) + Math.abs(b.x[2]) < FAR) || b.q[3] !== b.q[3]) {
          b.reset(); // thrown out of sight, or lost to arithmetic: back where it started
          still = false;
          continue;
        }
        if (!b.seen) { still = false; continue; }
        const dq = qMul(b.q, qConj(b.seen[1]));
        if (len(sub(b.x, b.seen[0])) > Math.max(2e-5, 1e-3 * b.radius) || Math.hypot(dq[0], dq[1], dq[2]) > 1e-3) still = false;
      }
      if (still) {
        this.calm += dt;
      } else {
        this.calm = 0;
        for (const b of this.bodies) b.seen = [b.x, b.q];
      }
      if (this.calm >= REST_TIME) {
        this.asleep = true;
        for (const b of this.bodies) { b.v = ZERO; b.w = ZERO; }
      }
      return n;
    }

    substep(h) {
      const g = this.gravity;
      this.prepare();
      for (const b of this.bodies) {
        if (b.im === 0) continue;
        const gh = h * b.heft;
        b.v0 = b.v;
        const v = [b.v[0] + gh * g[0], b.v[1] + gh * g[1], b.v[2] + gh * g[2]];
        b.v = v; b.vp = v; b.wp = b.w;
        b.x = [b.x[0] + h * v[0], b.x[1] + h * v[1], b.x[2] + h * v[2]];
        b.turn(scale(b.w, h));
      }
      const hand = this.hand;
      if (hand) hand.acc = 0;
      const contacts = this.contacts();
      // In each round the hand first, then the joints (a handle pulled hard against its stop gives in the
      // hand, not at the hinge), and what touches last: nothing may be left inside the floor at the end of
      // a step (it would be thrown out of it in the next), and friction must have the last word, or
      // things that lie on each other creep.
      for (let i = 0; i < this.iterations; i++) {
        if (hand) this.solveHand(h);
        for (const j of this.joints) j.solve(h);
        if (contacts.length) solveContacts(contacts, this.friction);
      }
      const invH = 1 / h;
      for (const b of this.bodies) {
        if (b.im === 0) continue;
        b.v = scale(sub(b.x, b.xn), invH);
        b.w = scale(qRotvec(qMul(b.q, qConj(b.qn))), invH);
      }
      for (const j of this.joints) j.finish(h);
      if (hand && hand.body.im > 0) this.finishHand(h);
      // after an impact the two points part at the speed they met at times the restitution (not at all
      // when they met slowly: resting contact); a few rounds, as one body's contacts affect each other
      const live = contacts.filter((c) => c.acc > 0 && c.w > 0);
      const slow = 2 * len(g) * h;
      for (let round = 0; round < (live.length ? 4 : 0); round++) {
        for (const c of live) {
          const { a, b } = c;
          const now = dot(sub(a.velocityAt(c.ra), b.velocityAt(c.rb)), c.n);
          const want = c.pre < -slow ? -this.restitution * c.pre : 0;
          const fn = scale(c.n, (Math.max(want, 0) - now) / c.w);
          a.kick(fn, cross(c.ra, fn));
          b.kick(scale(fn, -1), cross(fn, c.rb));
        }
      }
      // rolling resistance: a moment against the turning of what touches with a round shape, in proportion
      // to the force it presses with and to how far from its centre it touches
      if (this.rolling > 0) {
        for (const c of live) {
          if (!c.rolling) continue;
          const press = (this.rolling * c.acc) / h; // times the arm: the angular impulse of this step
          for (const [body, r] of [[c.a, c.ra], [c.b, c.rb]]) {
            if (body.im === 0) continue;
            const speed = len(body.w);
            if (speed < 1e-12) continue;
            const d = scale(body.w, 1 / speed);
            const k = dot(d, mVec(body.Iw, d));
            if (!(k > 0)) continue;
            body.kick(ZERO, scale(d, -Math.min(press * Math.abs(dot(r, c.n)), speed / k)));
          }
        }
      }
      this.touching = live.length;
      this.time += h;
    }

    /** The hand's force, and the damping a hand adds: what it holds does not swing or spin for long. */
    finishHand(h) {
      const hand = this.hand;
      const b = hand.body;
      const f = hand.acc / (h * h);
      hand.force = hand.dir ? scale(hand.dir, f) : [0, 0, 0];
      // what the part takes of it: the rest moves the hand itself
      const own = (b.mass * (1 - b.heft)) / b.heft;
      const part = sub(hand.force, scale(sub(b.v, b.v0 || b.v), own / h));
      hand.felt = add(hand.felt, scale(sub(part, hand.felt), Math.min(1, 30 * h))); // steadied for reading
      hand.pull = len(hand.felt);
      const r = mVec(b.R, hand.local);
      const vp = b.velocityAt(r);
      if (hand.sight) { // the hand slips in depth by what the part did not come towards it
        const off = dot(sub(hand.target, add(b.x, r)), hand.sight) - hand.deep;
        const most = (HAND_DEPTH * hand.carried * len(this.gravity)) / this.handStiffness;
        const excess = off - Math.max(-most, Math.min(most, off));
        const came = dot(vp, hand.sight) * h;
        const slip = excess * Math.min(1, HAND_SLIP * h);
        hand.deep += excess > 0 ? Math.max(0, slip - Math.max(0, came)) : Math.min(0, slip - Math.min(0, came));
      }
      const speed = len(vp);
      if (speed > 1e-9) {
        const n = scale(vp, 1 / speed);
        const ang = cross(r, n);
        const w = b.mobility(n, ang);
        if (w > 0) {
          const c = 2 * Math.sqrt(this.handStiffness / w);
          const p = (-speed * Math.min(1, c * h * w)) / w;
          b.kick(scale(n, p), scale(ang, p));
        }
      }
      b.w = scale(b.w, 1 - Math.min(1, HAND_SPIN * h));
    }

    contacts() {
      const out = [];
      const up = [0, 0, 1];
      const ground = this.ground;
      for (const b of this.bodies) {
        if (b.im === 0 || b.x[2] - b.radius > this.floor) continue;
        for (const shape of b.shapes) {
          for (const [p, height] of floorPoints(shape, b, up, this.floor)) {
            out.push(new Contact(b, p, ground, sub(b.world(p), scale(up, height)), up, shape.kind !== "hull"));
          }
        }
      }
      for (const [a, b] of this.pairs) {
        if (a.im === 0 && b.im === 0) continue;
        const reach = a.radius + b.radius;
        const gap = sub(a.x, b.x);
        if (dot(gap, gap) > reach * reach) continue;
        for (const sa of a.shapes) {
          for (const sb of b.shapes) {
            const rolling = sa.kind !== "hull" || sb.kind !== "hull";
            for (const [pa, pb, n] of pairContacts(sa, a, sb, b)) out.push(new Contact(a, pa, b, pb, n, rolling));
          }
        }
      }
      return out;
    }

    kineticEnergy() { return this.bodies.reduce((e, b) => e + b.kineticEnergy(), 0); }
  }

  const pairKey = (a, b) => (a.name < b.name ? `${a.name}\u0000${b.name}` : `${b.name}\u0000${a.name}`);

  /** The 4 x 4 matrix (column-major, as WebGL takes it) that moves a body's triangles, given in
   *  millimetres where the body started, to where the body is now. */
  function bodyMatrix(body) {
    const R = body.R;
    const from = scale(body.x0, 1 / MM);
    const to = scale(body.x, 1 / MM);
    const t = sub(to, mVec(R, from));
    return new Float32Array([R[0], R[3], R[6], 0, R[1], R[4], R[7], 0, R[2], R[5], R[8], 0, t[0], t[1], t[2], 1]);
  }

  return {
    MM, DEG, STEP, HAND_STIFFNESS, OVERLAP,
    add, sub, scale, dot, cross, len, unit, perpendicular, qMul, qConj, qNormalize, qMatrix, qFromRotvec, qRotvec,
    mVec, mtVec, mMul, mTranspose, mInverse, rotateInertia,
    makeHull, boxHull, makeSphere, makeRim, hullDepth, hullClosest, floorPoints, pairContacts,
    Body, Joint, Axis, World, bodyMatrix,
  };
});
