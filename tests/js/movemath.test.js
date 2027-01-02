// Unit tests of the move tool's geometry (openfillet/web/static/movemath.js).
// Run: node --test tests/js/movemath.test.js   (tests/test_build_ui.py runs it too when Node is installed)
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const M = require(path.join(__dirname, "..", "..", "openfillet", "web", "static", "movemath.js"));

const close = (a, b, tol = 1e-6) => a.flat().forEach((x, i) => assert.ok(Math.abs(x - b.flat()[i]) < tol, `${a} is not ${b}`));
const unit = (v) => { const l = Math.hypot(...v); return v.map((x) => x / l); };

test("turns about X, then Y, then Z, and back", () => {
  close(M.turn(M.fromTurns([90, 0, 0]), [0, 1, 0]), [0, 0, 1]);
  close(M.turn(M.fromTurns([0, 90, 0]), [0, 0, 1]), [1, 0, 0]);
  close(M.turn(M.fromTurns([0, 0, 90]), [1, 0, 0]), [0, 1, 0]);
  close(M.turn(M.fromTurns([90, 0, 90]), [0, 1, 0]), [0, 0, 1]); // X first
  for (const t of [[10, 20, 30], [-170, 45, 90], [0, 0, 180], [33, -80, 5]]) close(M.toTurns(M.fromTurns(t)), t);
  for (const t of [[25, 90, 0], [0, -90, 40], [120, 50, -60]]) close(M.fromTurns(M.toTurns(M.fromTurns(t))), M.fromTurns(t));
});

test("a rotation as an axis and an angle", () => {
  assert.equal(M.axisAngle(M.IDENTITY).angle, 0);
  const quarter = M.axisAngle(M.about(1, 90));
  close(quarter.axis, [0, 1, 0]);
  assert.ok(Math.abs(quarter.angle - 90) < 1e-9);
  const half = M.axisAngle(M.about(0, 180));
  close(half.axis.map(Math.abs), [1, 0, 0]);
  assert.ok(Math.abs(half.angle - 180) < 1e-6);
  // three turns of 90 degrees: about the diagonal
  const { axis, angle } = M.axisAngle(M.fromTurns([90, 0, 90]));
  close(axis, unit([1, 1, 1]));
  assert.ok(Math.abs(angle - 120) < 1e-6);
});

test("the pose turns about the moved middle", () => {
  const m = M.matrix([5, 0, 0], M.about(2, 90), [10, 5, 5]);
  const at = (p) => [0, 1, 2].map((k) => m[k] * p[0] + m[4 + k] * p[1] + m[8 + k] * p[2] + m[12 + k]);
  close(at([10, 5, 5]), [15, 5, 5]);
  close(at([0, 5, 5]), [15, -5, 5]);
});

test("the pointer on an axis and on a plane", () => {
  const ray = { origin: [7, -100, 3], dir: [0, 1, 0] };
  assert.ok(Math.abs(M.alongAxis(ray, [2, 0, 0], [1, 0, 0]) - 5) < 1e-9);
  assert.equal(M.alongAxis(ray, [0, 0, 0], [0, 1, 0]), null); // looking along it
  close(M.onPlane({ origin: [1, 2, 50], dir: unit([0, 1, -1]) }, [0, 0, 10], [0, 0, 1]), [1, 42, 10]);
  assert.equal(M.onPlane(ray, [0, 0, 0], [0, 0, 1]), null);
  assert.ok(Math.abs(M.angleAbout(2, [1, 1, 0], [1, 5, 9]) - 90) < 1e-9);
});

test("whole steps that suit the zoom", () => {
  assert.equal(M.moveStep(0.1), 1);
  assert.equal(M.moveStep(0.02), 0.2);
  assert.equal(M.moveStep(0.5), 5);
  assert.equal(M.moveStep(0), 1);
  assert.equal(M.snap(0.3000001, 0.1), 0.3);
  assert.equal(M.snap(-0.04, 0.1), 0);
  assert.equal(M.wrap(190), -170);
  assert.equal(M.wrap(-180), 180);
});

test("which handle is under the pointer", () => {
  // looking down: x to the right, y up
  const list = M.handles([0, 0, 0], 100).map((h) => ({ ...h, screen: h.points.map((p) => [p[0], -p[1]]) }));
  const at = (x, y) => { const h = M.handleAt(list, [x, y]); return h && `${h.kind}${h.axis}`; };
  assert.equal(at(90, 2), "move0");
  assert.equal(at(-1, -90), "move1");
  assert.equal(at(32, -32), "plane2");
  assert.equal(at(-74 * Math.SQRT1_2, 74 * Math.SQRT1_2), "turn2");
  assert.equal(at(300, 300), null);
  assert.equal(M.handleAt([{ kind: "move", axis: 0, screen: [[0, 0], null] }], [0, 0]), null); // behind the eye
});
