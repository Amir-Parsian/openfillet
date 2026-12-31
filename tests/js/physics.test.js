// Unit tests for openfillet/web/static/physics.js (hands-on mode's rigid-body physics), against answers
// known from mechanics. Run: node --test tests/js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const P = require(path.join(__dirname, "..", "..", "openfillet", "web", "static", "physics.js"));

const G = 9.80665;
const close = (a, b, tol, what = "") => assert.ok(Math.abs(a - b) <= tol, `${what} ${a} != ${b} (±${tol})`);

/** A box of ``size`` (m) with its centre at ``pos``. */
function box(name, size, pos, mass, opts = {}) {
  const [sx, sy, sz] = size;
  const inertia = [[(mass * (sy * sy + sz * sz)) / 12, 0, 0], [0, (mass * (sx * sx + sz * sz)) / 12, 0],
    [0, 0, (mass * (sx * sx + sy * sy)) / 12]];
  const b = new P.Body(name, { mass, inertia, position: pos, ...opts });
  b.addShape(P.boxHull([-sx / 2, -sy / 2, -sz / 2], [sx / 2, sy / 2, sz / 2]));
  return b;
}

/** Advance in frames of 1/60 s until ``seconds`` have passed or everything is at rest. */
function run(world, seconds, each) {
  let t = 0;
  while (t < seconds - 1e-9 && !world.asleep) {
    if (each) each(t);
    world.step(1 / 60);
    t += 1 / 60;
  }
  return t;
}

/** A box as GET .../physics describes it: millimetres, kilograms, kg mm^2, document coordinates. */
function boxData(name, lo, hi, mass, extra = {}) {
  const points = [];
  for (const x of [lo[0], hi[0]]) for (const y of [lo[1], hi[1]]) for (const z of [lo[2], hi[2]]) points.push([x, y, z]);
  const edges = [];
  for (let a = 0; a < 8; a++) for (let b = a + 1; b < 8; b++) if ([1, 2, 4].includes(a ^ b)) edges.push([a, b]);
  const s = [hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]];
  return {
    name, label: name, parts: [name], objects: [name], held: false, mass,
    cog: [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2],
    inertia: [[(mass * (s[1] ** 2 + s[2] ** 2)) / 12, 0, 0], [0, (mass * (s[0] ** 2 + s[2] ** 2)) / 12, 0],
      [0, 0, (mass * (s[0] ** 2 + s[1] ** 2)) / 12]],
    shapes: [{ points, edges, floor: [0, 1, 2, 3, 4, 5, 6, 7],
      planes: [[-1, 0, 0, -lo[0]], [1, 0, 0, hi[0]], [0, -1, 0, -lo[1]], [0, 1, 0, hi[1]], [0, 0, -1, -lo[2]], [0, 0, 1, hi[2]]] }],
    ...extra,
  };
}

test("rotations: a rotation vector and its quaternion", () => {
  for (const r of [[0.3, -0.2, 0.9], [0, 0, 1e-12], [2.5, 0, 0]]) {
    const back = P.qRotvec(P.qFromRotvec(r));
    back.forEach((x, i) => close(x, r[i], 1e-9));
  }
  const m = P.qMatrix(P.qFromRotvec([0, 0, Math.PI / 2])); // a quarter turn about Z takes X to Y
  P.mVec(m, [1, 0, 0]).forEach((x, i) => close(x, [0, 1, 0][i], 1e-12));
  const inv = P.mInverse([2, 0, 0, 0, 4, 0, 0, 0, 5]);
  close(inv[0], 0.5, 1e-12); close(inv[4], 0.25, 1e-12);
  assert.equal(P.mInverse([1, 2, 3, 2, 4, 6, 0, 0, 1]), null);
});

test("a dropped box lands on the floor, comes to rest, and the simulation stops computing", () => {
  const w = new P.World();
  const b = w.addBody(box("box", [0.04, 0.03, 0.01], [0, 0, 0.055], 0.1));
  w.settle();
  const t = run(w, 5);
  assert.ok(w.asleep, "it came to rest");
  assert.ok(t > 0.1 && t < 1.5, `after ${t} s`); // the fall alone takes 0.1 s
  close(b.x[2], 0.005, 2e-5, "it lies flat on the floor");
  close(P.mVec(b.R, [0, 0, 1])[2], 1, 1e-6);
  assert.equal(w.step(1 / 60), 0);
  w.wake();
  assert.ok(w.step(1 / 60) > 0);
});

test("a ball that starts sliding ends up rolling at 5/7 of its speed", () => {
  const w = new P.World();
  w.rolling = 0; // no rolling resistance: the textbook's ball
  const m = 0.1;
  const r = 0.01;
  const i = 0.4 * m * r * r;
  const b = w.addBody(new P.Body("ball", { mass: m, inertia: [[i, 0, 0], [0, i, 0], [0, 0, i]], position: [0, 0, r] }));
  b.addShape(P.makeSphere([0, 0, 0], r));
  w.settle();
  b.v = [0.2, 0, 0];
  for (let f = 0; f < 60; f++) w.step(1 / 60);
  close(b.v[0], 0.2 * 5 / 7, 0.003, "speed");
  close(b.w[1] * r, b.v[0], 0.003, "rolling without slipping");
  close(b.x[2], r, 1e-5);
});

test("a rolling ball comes to rest", () => {
  const w = new P.World();
  const m = 0.1;
  const r = 0.01;
  const i = 0.4 * m * r * r;
  const b = w.addBody(new P.Body("ball", { mass: m, inertia: [[i, 0, 0], [0, i, 0], [0, 0, i]], position: [0, 0, r] }));
  b.addShape(P.makeSphere([0, 0, 0], r));
  w.settle();
  b.v = [0.2, 0, 0];
  b.w = [0, 0.2 / r, 0]; // rolling
  const t = run(w, 20);
  assert.ok(w.asleep, "it stopped");
  assert.ok(t > 0.8 && t < 6, `after ${t} s`);
  assert.ok(b.x[0] > 0.03 && b.x[0] < 0.6, `having rolled ${b.x[0]} m`);
  close(b.x[2], r, 1e-5);
});

test("time is taken in whole steps: frames of any length give the same motion and no kick", () => {
  // a lever that lies on its stop, as its weight presses it there, with frames of uneven length
  const build = () => {
    const w = new P.World();
    const base = w.addBody(new P.Body("base"));
    const rod = w.addBody(box("rod", [0.1, 0.02, 0.01], [0.05, 0, 0.5], 0.05));
    const hinge = w.addJoint(new P.Joint("hinge", "revolute", base, rod, [0, 0, 0.5], [0, 1, 0]));
    hinge.axis().lo = -50 * P.DEG;
    hinge.axis().hi = 0;
    w.settle();
    return { w, ax: hinge.axis() };
  };
  const { w, ax } = build();
  const frames = [1 / 60, 0.05, 0.0213, 0.0337, 0.0171, 0.0009];
  let steps = 0;
  let highest = 0;
  for (let k = 0; k < 600; k++) {
    w.wake(); // as a hand that keeps moving does
    steps += w.step(frames[k % frames.length]);
    highest = Math.max(highest, -ax.value);
  }
  close(steps * w.h, w.time, 1e-9);
  close(w.time, 100 * frames.reduce((a, b) => a + b, 0), w.h, "all of the time was taken");
  assert.ok(highest < 0.05 * P.DEG, `the lever stayed on its stop (it rose ${highest / P.DEG}°)`);
  assert.equal(w.step(w.h / 3), 0, "less than a step: later");
  assert.equal(w.step(w.h / 3), 0);
  assert.equal(w.step(w.h / 3), 1);
});

test("a rod on a hinge swings down like a pendulum and the hinge carries it", () => {
  const w = new P.World();
  const base = w.addBody(new P.Body("base")); // no mass: it never moves
  const L = 0.2;
  const rod = w.addBody(box("rod", [L, 0.01, 0.01], [L / 2, 0, 1], 0.5));
  const hinge = w.addJoint(new P.Joint("hinge", "revolute", base, rod, [0, 0, 1], [0, 1, 0]));
  hinge.axes.angle.damping = 0; // the textbook's hinge: nothing slows it
  w.settle();
  assert.equal(base.fixed, true);
  let t = 0;
  while (hinge.axes.angle.value < Math.PI / 2 && t < 1) { w.step(1 / 480); t += 1 / 480; }
  // released level, a rod pivoted at its end reaches the vertical after K(sin 45°) sqrt(I / (m g d)),
  // with I = m (L² + b²) / 12 + m d² about the pivot and d = L / 2
  const expected = 1.854075 * Math.sqrt(((L * L + 1e-4) / 12 + L * L / 4) / (G * L / 2));
  close(t, expected, 0.02 * expected, "time to the vertical");
  // the hinge holds: the rod's end stays at the hinge's point
  P.add(rod.x, P.mVec(rod.R, [-L / 2, 0, 0])).forEach((x, k) => close(x, [0, 0, 1][k], 1e-5, "hinge point"));
});

test("a hinge's stop holds the rod and carries its weight's torque", () => {
  const w = new P.World();
  const base = w.addBody(new P.Body("base"));
  const rod = w.addBody(box("rod", [0.2, 0.01, 0.01], [0.1, 0, 1], 0.5));
  const hinge = w.addJoint(new P.Joint("hinge", "revolute", base, rod, [0, 0, 1], [0, 1, 0]));
  hinge.axes.angle.lo = -30 * P.DEG;
  hinge.axes.angle.hi = 60 * P.DEG;
  w.settle();
  run(w, 5);
  assert.ok(w.asleep);
  const ax = hinge.axes.angle;
  close(ax.value / P.DEG, 60, 0.01, "angle");
  assert.equal(ax.atStop, 1);
  close(Math.abs(ax.effort), 0.5 * G * 0.1 * Math.cos(60 * P.DEG), 0.002, "torque of the stop");
});

test("a lever pulled hard against its stop stays on its pin", () => {
  const w = new P.World(null, { handStrength: 150 });
  const base = w.addBody(new P.Body("base"));
  const lever = w.addBody(box("lever", [0.1, 0.02, 0.01], [0.05, 0, 0.5], 0.05)); // 50 g
  const hinge = w.addJoint(new P.Joint("hinge", "revolute", base, lever, [0, 0, 0.5], [0, 1, 0]));
  const ax = hinge.axis();
  ax.lo = -50 * P.DEG;
  ax.hi = 0;
  w.settle();
  // what moves about the pin is the lever's inertia about the pin, not about its centre of mass
  close(1 / ax.w, 0.05 * (0.1 ** 2 + 0.01 ** 2) / 12 + 0.05 * 0.05 ** 2, 1e-9, "inertia about the pin");
  w.grab(lever, [0.095, 0, 0.505]);
  run(w, 1.5, (t) => w.moveHand([0.095, 0.03, 0.505 - Math.min(0.12, t * 0.4)])); // down and sideways, far past the stop
  assert.ok(w.hand.pull > 100, `the hand pulls hard (${w.hand.pull} N)`);
  close(ax.value, 0, 1e-4, "the stop holds");
  assert.equal(ax.atStop, 1);
  close(P.len(P.sub(lever.world(hinge.pb), base.world(hinge.pa))), 0, 2e-4, "the pin is in its hole");
  lever.x.forEach((x, i) => close(x, [0.05, 0, 0.5][i], 3e-4, "the lever is where the stop has it"));
  assert.ok(Math.abs(ax.effort) > 5, "the stop carries the hand's moment");
  w.release();
  run(w, 3);
  assert.ok(w.asleep);
  close(ax.value, 0, 1e-4);
});

test("a hand has a mass of its own: a part of a gram in a strong hand stays on its hinge", () => {
  // a 40 x 10 x 4 mm lever of 1.6 g, and a hand that can pull 147 N
  const k = 2450;
  const w = new P.World(null, { handStrength: 147, handStiffness: k });
  const base = w.addBody(new P.Body("base"));
  const m = 0.0016;
  const lever = w.addBody(box("lever", [0.04, 0.01, 0.004], [0.02, 0, 0.012], m));
  const hinge = w.addJoint(new P.Joint("hinge", "revolute", base, lever, [0, 0, 0.012], [0, 1, 0]));
  const ax = hinge.axis();
  ax.lo = -60 * P.DEG;
  ax.hi = 0;
  w.settle();
  close(w.handMass(), 24 * k / 480 ** 2, 1e-12, "the hand's mass"); // a quarter of a kilogram
  const off = () => P.len(P.sub(lever.world(hinge.pb), base.world(hinge.pa)));
  const stretch = () => P.len(P.sub(w.hand.target, lever.world(w.hand.local)));

  // held still half-way up: the hand carries the lever's moment about the pin, and no more
  w.grab(lever, [0.036, 0, 0.014]);
  let worst = 0;
  run(w, 2, (t) => {
    const a = Math.min(30, t * 60) * P.DEG; // the grip's own way round the pin
    w.moveHand([0.036 * Math.cos(a) - 0.002 * Math.sin(a), 0, 0.012 + 0.036 * Math.sin(a) + 0.002 * Math.cos(a)]);
    worst = Math.max(worst, off());
  });
  assert.ok(worst < 2e-5, `the pin stays in its hole (${worst} m)`);
  close(ax.value, -30 * P.DEG, 0.01, "half-way up");
  const grip = P.sub(lever.world(w.hand.local), base.world(hinge.pa));
  const arm = P.sub(lever.x, base.world(hinge.pa));
  close(P.cross(grip, w.hand.force)[1], -P.cross(arm, [0, 0, -m * G])[1], 0.02 * m * G * 0.02, "moment about the pin");
  close(w.hand.pull, P.len(w.hand.force), 0.02 * m * G, "what is read is what the part takes");
  assert.equal(lever.heft < 0.01, true); // in the hand it is as hard to move as the hand
  close(lever.im * lever.heft ** -1, 1 / m, 1e-6); // and weighs what it weighs

  // pulled far past its stop: the stop holds, the pin stays in, and the hand pulls as hard as it is stretched
  run(w, 1.5, (t) => { w.moveHand([-0.025 * Math.min(1, t * 2), 0, 0.045]); worst = Math.max(worst, off()); });
  assert.ok(worst < 2e-5, `the pin stays in its hole (${worst} m)`);
  close(ax.value, -60 * P.DEG, 1e-3, "at its stop");
  assert.equal(ax.atStop, -1);
  assert.ok(stretch() > 0.02);
  close(w.hand.pull, Math.min(147, k * stretch()), 0.02 * k * stretch(), "pull");
  assert.equal(base.x[2], 0);

  // let go: it weighs 1.6 g again and falls back onto its other stop
  w.release();
  assert.equal(lever.heft, 1);
  close(lever.im, 1 / m, 1e-9);
  run(w, 3);
  assert.ok(w.asleep);
  close(ax.value, 0, 1e-4);
  assert.ok(off() < 1e-6);
});

test("the pointer says where the hand is, not how deep: a lever is not pulled out of its plane", () => {
  const k = 2450;
  const m = 0.05;
  const make = () => {
    const w = new P.World(null, { handStrength: 147, handStiffness: k });
    const base = w.addBody(new P.Body("base"));
    const lever = w.addBody(box("lever", [0.1, 0.02, 0.01], [0.05, 0, 0.5], m));
    const hinge = w.addJoint(new P.Joint("hinge", "revolute", base, lever, [0, 0, 0.5], [0, 1, 0]));
    hinge.axis().lo = -50 * P.DEG;
    hinge.axis().hi = 0;
    w.settle();
    w.grab(lever, [0.09, 0, 0.5]);
    return { w, lever, hinge };
  };
  // the hand is seen where the grip is at 30 degrees up, but 20 mm deeper, looking along Y
  const a = 30 * P.DEG;
  const seen = [0.09 * Math.cos(a), 0.02, 0.5 + 0.09 * Math.sin(a)];
  const { w, lever, hinge } = make();
  assert.equal(w.hand.carried, m);
  run(w, 2, () => w.moveHand(seen, [0, 1, 0]));
  close(hinge.axis().value, -a, 0.02, "the lever is where the hand is seen");
  // about half the lever's weight to hold it there, and across the hinge no more than 1.5 times its weight
  assert.ok(w.hand.pull < 2 * m * G, `the hand only carries (${w.hand.pull} N)`);
  close(w.hand.deep, 0.02, 2e-3, "the hand has given way in depth");
  assert.ok(Math.abs(lever.x[1]) < 1e-5);
  // without the line of sight the hand is at that point, and pulls across the hinge with all 20 mm of its spring
  const blind = make();
  run(blind.w, 2, () => blind.w.moveHand(seen));
  close(blind.w.hand.pull, k * 0.02, 0.05 * k * 0.02, "pull");

  // a loose part is carried as before, whichever way one looks
  const free = new P.World(null, { handStrength: 147, handStiffness: k });
  const cube = free.addBody(box("cube", [0.02, 0.02, 0.02], [0, 0, 0.01], 0.5));
  free.settle();
  free.grab(cube, [0, 0, 0.02]);
  for (const sight of [[0, 0, -1], [0.6, 0, -0.8], [1, 0, 0]]) {
    // up by 100 mm in a fifth of a second (also straight towards the eye), then still
    run(free, 1.5, (t) => free.moveHand([0, 0, 0.02 + 0.1 * Math.min(1, t * 5)], sight));
    close(free.hand.pull, 0.5 * G, 0.01 * 0.5 * G, `its weight (looking along ${sight})`);
    close(0.12 - (cube.x[2] + 0.01), (0.5 * G) / k, 4e-3, `it came along (looking along ${sight})`);
    free.moveHand([0, 0, 0.02], sight);
    run(free, 1);
  }
});

test("a light part follows the hand closely and is not thrown about", () => {
  const w = new P.World(null, { handStrength: 147, handStiffness: 2450 });
  const m = 0.001;
  const cube = w.addBody(box("cube", [0.01, 0.01, 0.01], [0, 0, 0.005], m));
  w.settle();
  w.grab(cube, [0, 0, 0.01]);
  let far = 0;
  let fast = 0;
  // up by 100 mm and sideways by 50 mm in a quarter of a second, then still
  run(w, 2, (t) => {
    const s = Math.min(1, t * 4);
    w.moveHand([0.05 * s, 0, 0.01 + 0.1 * s]);
    far = Math.max(far, P.len(P.sub(w.hand.target, cube.world(w.hand.local))));
    fast = Math.max(fast, P.len(cube.v));
  });
  assert.ok(far < 0.02, `it stays near the hand (${far} m)`);
  assert.ok(fast < 1.0, `it moves about as fast as the hand does (${fast} m/s)`); // the hand: 0.45 m/s
  close(w.hand.pull, m * G, 0.02 * m * G, "at rest in the hand, its weight");
  close(0.11 - (cube.x[2] + 0.005), (m * G) / 2450, 2e-5, "sag");
  w.release();
  run(w, 3);
  assert.ok(w.asleep);
  close(cube.x[2], 0.005, 5e-5);
});

/** A cylinder standing at ``centre`` (the middle of its lower end), as GET .../physics describes it. */
function cylinderData(name, centre, r, h, mass, n = 24) {
  const points = [];
  const planes = [[0, 0, -1, -centre[2]], [0, 0, 1, centre[2] + h]];
  const edges = [];
  for (const [level, z] of [[0, centre[2]], [1, centre[2] + h]]) {
    for (let i = 0; i < n; i++) {
      const a = (2 * Math.PI * i) / n;
      points.push([centre[0] + r * Math.cos(a), centre[1] + r * Math.sin(a), z]);
      edges.push([level * n + i, level * n + ((i + 1) % n)]);
    }
  }
  for (let i = 0; i < n; i++) {
    const a = (2 * Math.PI * (i + 0.5)) / n;
    const normal = [Math.cos(a), Math.sin(a), 0];
    planes.push([...normal, normal[0] * centre[0] + normal[1] * centre[1] + r * Math.cos(Math.PI / n)]);
    edges.push([i, n + i]);
  }
  const across = (mass * (3 * r * r + h * h)) / 12;
  return { name, label: name, parts: [name], objects: [name], held: false, mass, cog: [centre[0], centre[1], centre[2] + h / 2],
    inertia: [[across, 0, 0], [0, across, 0], [0, 0, (mass * r * r) / 2]],
    shapes: [{ points, planes, edges, floor: [] }, { rim: [centre, [0, 0, 1], r] }, { rim: [[centre[0], centre[1], centre[2] + h], [0, 0, 1], r] }] };
}

test("a cylinder set down a little tilted settles on its end and stays where it is", () => {
  for (const tilt of [[0.002, 0.002, 0], [0.03, 0, 0], [0, -0.0004, 0]]) {
    const w = new P.World({ floor: 0, bodies: [cylinderData("pin", [60, 15, 0], 5, 10, 0.00617)], joints: [] });
    const pin = w.bodies[0];
    pin.turn(tilt);
    run(w, 4);
    assert.ok(w.asleep, `at rest (tilted by ${tilt})`);
    close(pin.x[2], 0.005, 2e-5, "on its end");
    close(P.mVec(pin.R, [0, 0, 1])[2], 1, 1e-6, "upright");
    assert.ok(Math.hypot(pin.x[0] - 0.06, pin.x[1] - 0.015) < 3e-4, `it has not wandered off (${pin.x})`);
  }
  // on its side it rolls when it is pushed, and comes to rest
  const w = new P.World({ floor: 0, bodies: [cylinderData("pin", [0, 0, 0], 5, 10, 0.00617)], joints: [] });
  const pin = w.bodies[0];
  pin.turn([Math.PI / 2, 0, 0]); // its axis along Y
  run(w, 3);
  assert.ok(w.asleep);
  close(pin.x[2], 0.005, 2e-5, "on its side");
  const x0 = pin.x[0];
  pin.v = [0.2, 0, 0];
  pin.w = [0, 0.2 / 0.005, 0];
  w.wake();
  run(w, 0.2);
  assert.ok(pin.x[0] - x0 > 0.02 && pin.w[1] > 5, "it rolls");
  run(w, 20);
  assert.ok(w.asleep, "and comes to rest");
  close(pin.x[2], 0.005, 2e-5);
});

test("a slider drops to its lower limit and hangs there", () => {
  const w = new P.World();
  const rail = w.addBody(new P.Body("rail"));
  const m = 0.3;
  const carriage = w.addBody(box("carriage", [0.03, 0.03, 0.02], [0, 0, 0.5], m));
  const slide = w.addJoint(new P.Joint("slide", "slider", rail, carriage, [0, 0, 0.5], [0, 0, 1]));
  slide.axes.slide.lo = -0.04;
  slide.axes.slide.hi = 0.05;
  w.settle();
  run(w, 5);
  assert.ok(w.asleep);
  close(slide.axes.slide.value, -0.04, 2e-5, "travel");
  close(carriage.x[2], 0.46, 2e-5);
  close(carriage.x[0], 0, 1e-6); // it only slides
  close(P.mVec(carriage.R, [0, 0, 1])[2], 1, 1e-9); // and does not turn
  close(Math.abs(slide.axes.slide.effort), m * G, 0.01 * m * G, "force of the stop");
});

test("the hand lifts a box: it pulls with the box's weight and gives like a hand", () => {
  const w = new P.World();
  const m = 2;
  const b = w.addBody(box("box", [0.04, 0.03, 0.01], [0, 0, 0.005], m));
  w.settle();
  run(w, 2);
  assert.ok(w.asleep);
  w.grab(b, [0, 0, 0.01]);
  assert.equal(w.asleep, false);
  run(w, 2, (t) => w.moveHand([0, 0, 0.01 + Math.min(0.1, t * 0.12)]));
  close(w.hand.pull, m * G, 0.01 * m * G, "pull");
  close(P.len(w.hand.force), m * G, 0.02 * m * G);
  // it hangs below the hand by its weight over the hand's stiffness
  close(0.11 - (b.x[2] + 0.005), (m * G) / P.HAND_STIFFNESS, 3e-4, "sag");
  assert.equal(w.asleep, false, "what is held does not go to rest");
  w.release();
  run(w, 5);
  assert.ok(w.asleep);
  close(b.x[2], 0.005, 5e-5, "let go, it lies on the floor again");
});

test("a hand cannot lift what is heavier than it is strong", () => {
  const w = new P.World(null, { handStrength: 150 });
  const b = w.addBody(box("anvil", [0.3, 0.2, 0.2], [0, 0, 0.1], 40)); // 392 N
  w.settle();
  w.grab(b, [0, 0, 0.2]);
  run(w, 1.5, (t) => w.moveHand([0, 0, 0.2 + Math.min(0.3, t * 0.5)]));
  assert.equal(w.hand.limited, true);
  close(w.hand.pull, 150, 1.5, "pull at the hand's strength");
  close(b.x[2], 0.1, 1e-4, "it stays on the floor");
});

test("a sprung joint goes back where it started; a joint with friction stays where it is put", () => {
  const w = new P.World();
  const base = w.addBody(new P.Body("base"));
  const handle = w.addBody(box("handle", [0.1, 0.02, 0.01], [0.05, 0, 0.5], 0.15));
  const hinge = w.addJoint(new P.Joint("hinge", "revolute", base, handle, [0, 0, 0.5], [0, 1, 0]));
  const ax = hinge.axis();
  ax.lo = 0;
  ax.hi = 40 * P.DEG;
  w.settle();
  assert.ok(ax.stiffness > 0 && ax.preload > 0 && ax.friction > 0, "defaults from what the joint carries");
  ax.mode = "spring";
  run(w, 3);
  close(ax.value, 0, 1e-4, "the spring's preload carries the handle's weight");
  w.wake();
  w.grab(handle, [0.09, 0, 0.5]);
  run(w, 1, (t) => w.moveHand([0.09, 0, 0.5 - Math.min(0.12, t * 0.3)]));
  close(ax.value / P.DEG, 40, 0.05, "pressed down onto its stop");
  assert.ok(w.hand.pull > 1, "against the spring and the stop");
  w.release();
  run(w, 3);
  assert.ok(w.asleep);
  close(ax.value, 0, 1e-4, "let go, it springs back");

  ax.mode = "hold";
  w.grab(handle, [0.09, 0, 0.5]);
  run(w, 1, (t) => w.moveHand([0.09, 0, 0.5 - Math.min(0.03, t * 0.2)]));
  const put = ax.value;
  assert.ok(put > 10 * P.DEG);
  w.release();
  run(w, 3);
  assert.ok(w.asleep);
  close(ax.value, put, 0.5 * P.DEG, "it stays where it was put");

  ax.mode = "free";
  w.wake();
  run(w, 10);
  close(ax.value / P.DEG, 40, 0.05, "free, it falls onto its stop");
});

test("a stack of boxes comes to rest without sinking", () => {
  const w = new P.World();
  const boxes = [];
  for (let i = 0; i < 4; i++) boxes.push(w.addBody(box(`b${i}`, [0.05, 0.05, 0.02], [0.002 * i, 0, 0.01 + 0.0201 * i], 0.2)));
  w.settle();
  assert.equal(w.pairs.length, 6);
  const t = run(w, 5);
  assert.ok(w.asleep, `at rest after ${t} s`);
  boxes.forEach((b, i) => {
    close(b.x[2], 0.01 + 0.02 * i, 2e-4, `box ${i}`);
    close(b.x[0], 0.002 * i, 5e-4, `box ${i} did not slide`);
  });
});

test("a model as the server describes it: millimetres in, the base held, joints with their limits", () => {
  const data = {
    floor: 0, gravity: [0, 0, -G], notes: ["a note"],
    bodies: [
      boxData("Base", [0, 0, 0], [100, 60, 20], 0.9, { held: true }),
      boxData("Lid", [0, 0, 20], [100, 60, 26], 0.2, { label: "The lid", objects: ["Lid", "Knob"] }),
      boxData("Loose", [200, 0, 30], [220, 20, 50], 0.05),
      { name: "Sketch", label: "Sketch", held: false, mass: null, cog: [0, 0, 0], shapes: [] },
    ],
    joints: [{ name: "Joint", label: "Hinge", kind: "revolute", a: 0, b: 1, point: [0, 0, 20], axis: [0, 1, 0],
      angle: 0, min_angle: -110, max_angle: 0 }],
  };
  const w = new P.World(data);
  const [base, lid, loose, sketch] = w.bodies;
  assert.deepEqual(w.notes, ["a note"]);
  assert.deepEqual(lid.objects, ["Lid", "Knob"]);
  assert.equal(lid.label, "The lid");
  lid.x.forEach((x, i) => close(x, [0.05, 0.03, 0.023][i], 1e-12));
  close(lid.I[0], 0.2 * (0.06 ** 2 + 0.006 ** 2) / 12, 1e-12);
  assert.equal(base.im, 0, "the grounded part is held");
  assert.equal(sketch.fixed, true);
  assert.ok(lid.im > 0 && loose.im > 0);
  const ax = w.joints[0].axis();
  assert.equal(w.joints[0].label, "Hinge");
  close(ax.lo, -110 * P.DEG, 1e-12);
  close(ax.hi, 0, 1e-12);
  // the hinged pair does not collide (its shapes meet at the joint); the loose box collides with both
  assert.equal(w.pairs.length, 2);
  run(w, 5);
  assert.ok(w.asleep);
  close(ax.value, 0, 1e-4, "the lid rests on its stop");
  close(loose.x[2], 0.01, 5e-5, "the loose box fell to the floor");
  // open the lid by hand: it turns about its hinge and stops at 110 degrees
  w.grab(lid, [0.1, 0.03, 0.023]);
  run(w, 2, (t) => w.moveHand([0.1 - Math.min(0.3, t * 0.4), 0.03, 0.023 + Math.min(0.2, t * 0.4)]));
  w.release();
  run(w, 5);
  close(ax.value / P.DEG, -110, 0.05, "open against its stop");
  const m = P.bodyMatrix(lid); // column-major: where the lid's free corner (100, 0, 20) mm is now
  const corner = [m[0] * 100 + m[8] * 20 + m[12], m[1] * 100 + m[9] * 20 + m[13], m[2] * 100 + m[10] * 20 + m[14]];
  const a = -110 * P.DEG; // a turn about +Y by a takes X to (cos a, 0, -sin a)
  [100 * Math.cos(a), 0, 20 - 100 * Math.sin(a)].forEach((x, i) => close(corner[i], x, 0.1, "corner"));
  // let go of the base: now the whole model can fall over or be carried
  w.setHoldBase(false);
  assert.ok(base.im > 0);
  w.grab(base, [0.05, 0.03, 0.02]);
  run(w, 2, (t) => w.moveHand([0.05, 0.03, 0.02 + Math.min(0.1, t * 0.2)]));
  assert.ok(base.x[2] > 0.08, "the base is lifted");
  close(w.hand.pull, 1.1 * G, 0.03 * 1.1 * G, "with the lid: the weight of both");
  w.reset();
  assert.equal(w.hand, null);
  base.x.forEach((x, i) => close(x, [0.05, 0.03, 0.01][i], 1e-12));
  close(ax.value, 0, 1e-12);
  w.setHoldBase(true);
  assert.equal(base.im, 0);
});

test("an assembly laid on its back rests there: on its lever, through the hinge and its stop", () => {
  for (const stop of [true, false]) {
    const hinge = { name: "hinge", label: "Hinge", kind: "revolute", a: 0, b: 1, point: [0, 15, 12], axis: [0, 1, 0], angle: 0,
      min_angle: stop ? -60 : null, max_angle: stop ? 0 : null };
    const w = new P.World({ floor: 0, joints: [hinge],
      bodies: [boxData("block", [0, 0, 0], [40, 30, 10], 0.012), boxData("lever", [0, 10, 10], [40, 20, 14], 0.0016)] });
    const [block, lever] = w.bodies;
    // upside down: the lever (1.6 g) lies on the floor and the block (12 g) on top of it
    const flip = P.qFromRotvec([Math.PI, 0, 0]);
    for (const b of [block, lever]) {
      b.x = P.add([0, 0.015, 0.007], P.mVec(P.qMatrix(flip), P.sub(b.x, [0, 0.015, 0.007])));
      b.turn([Math.PI, 0, 0]);
    }
    close(lever.x[2], 0.002, 1e-9);
    run(w, 6);
    assert.ok(w.asleep, `at rest (${stop ? "with" : "without"} the stop)`);
    close(lever.x[2], 0.002, 5e-5, "the lever lies on the floor");
    if (stop) {
      close(block.x[2], 0.009, 3e-4, "the block lies on the lever");
      assert.ok(Math.hypot(block.x[0] - 0.02, block.x[1] - 0.015) < 2e-4, `it has not crept away (${block.x})`);
    } else { // the block's far end has come down to the floor: the hinge is open by the angle that takes
      close(w.joints[0].axis().value / P.DEG, Math.asin(4 / 40) / P.DEG, 0.6, "open");
      assert.ok(Math.hypot(block.x[0] - 0.02, block.x[1] - 0.015) < 1.5e-3, `it has not crept away (${block.x})`);
    }
  }
});

test("outlines that overlap at the start pass through each other; others collide", () => {
  const w = new P.World({
    floor: 0,
    bodies: [boxData("Plate", [0, 0, 0], [100, 100, 10], 0.5), boxData("Pin", [40, 40, 5], [60, 60, 40], 0.1),
      boxData("Block", [0, 0, 10], [30, 30, 40], 0.2)],
    joints: [],
  });
  assert.deepEqual(w.apart, [["Plate", "Pin"]]);
  assert.equal(w.pairs.length, 2);
  run(w, 5);
  assert.ok(w.asleep);
  close(w.bodies[1].x[2], 0.0175, 5e-5, "the pin fell through the plate onto the floor");
  close(w.bodies[2].x[2], 0.025, 5e-5, "the block rests on the plate");
});

test("fixed, ball and cylindrical joints hold what they should", () => {
  const w = new P.World();
  w.gravity = [0, 0, 0];
  const base = w.addBody(new P.Body("base"));
  const a = w.addBody(box("a", [0.04, 0.04, 0.04], [0.1, 0, 1], 0.3));
  const b = w.addBody(box("b", [0.04, 0.04, 0.04], [0.2, 0, 1], 0.3));
  const c = w.addBody(box("c", [0.04, 0.04, 0.04], [0, 0.1, 1], 0.3));
  w.addJoint(new P.Joint("ball", "ball", base, a, [0, 0, 1], [0, 0, 1]));
  w.addJoint(new P.Joint("fixed", "fixed", a, b, [0.15, 0, 1], [1, 0, 0]));
  const cyl = w.addJoint(new P.Joint("cyl", "cylindrical", base, c, [0, 0, 1], [0, 1, 0]));
  w.settle();
  a.w = [0.5, 3, -2];
  c.v = [0.3, 0.1, 0.2];
  c.w = [1, 2, 3];
  for (let f = 0; f < 60; f++) w.step(1 / 60);
  close(P.len(P.sub(a.x, [0, 0, 1])), 0.1, 1e-5, "the ball joint keeps its distance");
  close(P.len(P.sub(b.x, a.x)), 0.1, 1e-5, "fixed: the same distance");
  P.qMul(b.q, P.qConj(a.q)).slice(0, 3).forEach((x) => close(x, 0, 1e-5, "fixed: the same orientation"));
  close(c.x[0], 0, 1e-5, "cylindrical: on its axis"); close(c.x[2], 1, 1e-5);
  P.mVec(c.R, [0, 1, 0]).forEach((x, i) => close(x, [0, 1, 0][i], 1e-5, "cylindrical: along its axis"));
  assert.ok(Math.abs(cyl.axes.slide.value) > 0.01 && Math.abs(cyl.axes.angle.value) > 0.1, "it slid and turned");
});

test("a four-bar linkage stays together while the hand drags it about", () => {
  const w = new P.World();
  const ground = w.addBody(new P.Body("ground"));
  const crank = w.addBody(box("crank", [0.01, 0.01, 0.05], [0, 0, 0.525], 0.05));
  const coupler = w.addBody(box("coupler", [0.1, 0.01, 0.01], [0.05, 0, 0.55], 0.1));
  const rocker = w.addBody(box("rocker", [0.01, 0.01, 0.05], [0.1, 0, 0.525], 0.05));
  const y = [0, 1, 0];
  w.addJoint(new P.Joint("A", "revolute", ground, crank, [0, 0, 0.5], y));
  w.addJoint(new P.Joint("B", "revolute", crank, coupler, [0, 0, 0.55], y));
  w.addJoint(new P.Joint("C", "revolute", coupler, rocker, [0.1, 0, 0.55], y));
  w.addJoint(new P.Joint("D", "revolute", rocker, ground, [0.1, 0, 0.5], y));
  w.settle();
  assert.equal(w.iterations, 4, "a closed loop gets more rounds");
  w.grab(coupler, [0.05, 0, 0.55]);
  let seed = 7;
  const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 - 0.5; };
  run(w, 3, () => w.moveHand([0.05 + rnd() * 0.3, rnd() * 0.3, 0.55 + rnd() * 0.3]));
  w.release();
  run(w, 10);
  // every pin is still in its hole, and the bars kept their lengths
  for (const j of w.joints) close(P.len(P.sub(j.a.world(j.pa), j.b.world(j.pb))), 0, 2e-4, `joint ${j.name}`);
  close(P.len(P.sub(crank.x, [0, 0, 0.5])), 0.025, 2e-4);
  close(coupler.x[1], 0, 2e-4, "it stays in its plane");
});

test("whatever the hand does, the numbers stay finite, and a part thrown out of sight comes back", () => {
  const w = new P.World();
  const a = w.addBody(box("a", [0.04, 0.03, 0.01], [0, 0, 0.005], 0.3));
  const b = w.addBody(box("b", [0.04, 0.03, 0.03], [0.06, 0, 0.015], 0.3));
  w.settle();
  w.grab(a, [0.02, 0.015, 0.01]);
  let seed = 1;
  const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 - 0.5; };
  run(w, 3, () => w.moveHand([rnd() * 5, rnd() * 5, rnd() * 5]));
  w.release();
  run(w, 30);
  for (const body of [a, b]) for (const x of [...body.x, ...body.q, ...body.v]) assert.ok(Number.isFinite(x));
  assert.ok(a.x[2] > 0 && b.x[2] > 0, "nothing is under the floor");
  a.x = [1e4, 0, 1];
  w.wake();
  w.step(1 / 60);
  a.x.forEach((x, i) => close(x, a.x0[i], 1e-3, "put back where it started"));
});
