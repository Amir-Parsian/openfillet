// Unit tests for openfillet/web/static/sketchmath.js (snapping and constraints of the sketch editor). Run: node --test tests/js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const M = require(path.join(__dirname, "..", "..", "openfillet", "web", "static", "sketchmath.js"));

const close = (a, b, tol = 1e-9) => {
  if (Array.isArray(a)) { assert.equal(a.length, b.length); a.forEach((x, i) => close(x, b[i], tol)); return; }
  assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
};
const line = (i, ...p) => ({ i, kind: "line", p });
const circle = (i, ...p) => ({ i, kind: "circle", p });
const arc = (i, cx, cy, r, a, b) => ({ i, kind: "arc", p: [cx, cy, r, (a * Math.PI) / 180, (b * Math.PI) / 180] });
const LIST = [line(0, 10, 10, 50, 10), circle(1, 30, 40, 8), arc(2, 0, 30, 10, -90, 90), line(3, 50, 10, 50, 40), line(4, 10, 20, 50, 20)];
const get = (i) => LIST.find((g) => g.i === i) || M.AXES.find((g) => g.i === i);
const at = (g, pos = 0) => ({ g, pos });

test("the pointer finds points before curves, and the axes last", () => {
  assert.deepEqual(M.hit(LIST, [10.3, 10.2], 1), at(0, 1));
  assert.deepEqual(M.hit(LIST, [20, 10.5], 1), at(0));
  assert.deepEqual(M.hit(LIST, [30, 40.2], 1), at(1, 3));
  assert.deepEqual(M.hit(LIST, [22.4, 40], 1), at(1));
  assert.deepEqual(M.hit(LIST, [0.2, 0.1], 1), at(-1, 1));
  assert.deepEqual(M.hit(LIST, [80, 0.5], 1), at(-1));
  assert.equal(M.hit(LIST, [80, 30], 1), null);
  assert.equal(M.hit(LIST, [-9.9, 30], 1), null, "the open side of an arc");
});

test("snapping: points, midpoints, curves, then the grid", () => {
  const s = (x, y, o = {}) => M.snap(LIST, [x, y], { tol: 1.5, grid: 5, ...o });
  let r = s(10.5, 9.6);
  assert.equal(r.kind, "point");
  assert.deepEqual(M.constraint(r.bind, 9, 2), { type: "Coincident", args: [9, 2, 0, 1] });
  r = s(30.6, 10.4);
  assert.deepEqual(r.at, [30, 10]);
  assert.deepEqual(M.constraint(r.bind, 9, 2), { type: "Symmetric", args: [0, 1, 0, 2, 9, 2] });
  r = s(22.2, 10.9);
  assert.deepEqual([r.kind, r.at], ["curve", [22.2, 10]]);
  assert.deepEqual(M.constraint(r.bind, 9, 1), { type: "PointOnObject", args: [9, 1, 0] });
  r = s(23.4, 27.2);
  assert.deepEqual([r.kind, r.at, r.bind], ["grid", [25, 25], null]);
  r = s(71, 0.7);
  assert.deepEqual([r.kind, r.at, r.bind.g], ["curve", [70, 0], -1]);
  assert.equal(s(10.5, 9.6, { off: true }).kind, "");
  assert.notEqual(s(10.5, 9.6, { skip: (g) => g === 0 }).kind, "point");
  assert.equal(s(61, 61, { passive: [[61.5, 61]] }).kind, "edge-point");
  assert.equal(s(61, 61, { passive: [[61.5, 61]] }).bind, null);
});

test("lines straighten to horizontal, vertical, tangent and perpendicular", () => {
  const free = (x, y) => ({ at: [x, y], kind: "grid", bind: null });
  let r = M.straighten([0, 0], free(40, 1));
  assert.equal(r.rule, "Horizontal");
  close(r.at, [40, 0]);
  assert.equal(M.straighten([0, 0], free(-1, -40)).rule, "Vertical");
  assert.equal(M.straighten([0, 0], free(40, 9)).rule, null);
  // on from the arc's end, which points to -x there
  r = M.straighten([0, 40], free(-20, 40.5), { start: { g: LIST[2], pos: 2 } });
  assert.equal(r.rule, "Tangent", "smooth rather than merely horizontal");
  const tilted = arc(7, 0, 0, 10, 0, 45);
  const end = M.pointOf(tilted, 2);
  r = M.straighten(end, free(end[0] - 10, end[1] + 10.3), { start: { g: tilted, pos: 2 } });
  assert.equal(r.rule, "Tangent");
  close(r.at[0] - end[0], -(r.at[1] - end[1]));
  const slope = line(8, 0, 0, 10, 10);
  r = M.straighten([10, 10], free(20, 0.2), { start: { g: slope, pos: 2 } });
  assert.equal(r.rule, "Perpendicular");
  // onto a curve: to where the straight line meets it; onto a point: only if it already is straight
  r = M.straighten([0, 30], { at: [50, 31], kind: "curve", bind: { on: "curve", g: 3 } }, { list: LIST });
  assert.equal(r.rule, "Horizontal");
  close(r.at, [50, 30]);
  assert.equal(M.straighten([0, 0], { at: [50, 1], kind: "point", bind: {} }).rule, null);
  assert.equal(M.straighten([0, 1], { at: [50, 1], kind: "point", bind: {} }).rule, "Horizontal");
});

test("arcs through three points, and tangent to where they start", () => {
  let a = M.arcThrough([10, 0], [-10, 0], [0, 10]);
  close(a.center, [0, 0]);
  assert.equal(a.swapped, false);
  close([a.radius, a.start_angle, a.end_angle], [10, 0, 180]);
  a = M.arcThrough([10, 0], [-10, 0], [0, -10]);
  assert.equal(a.swapped, true);
  close(Math.abs(a.start_angle), 180);
  assert.equal(M.arcThrough([0, 0], [10, 0], [5, 0]), null);
  const via = M.tangentVia([0, 0], [10, 10], [1, 0]);
  a = M.arcThrough([0, 0], [10, 10], via);
  close(a.center, [0, 10], 1e-9);
  close(a.radius, 10);
  const down = M.arcThrough([0, 0], [10, -10], M.tangentVia([0, 0], [10, -10], [1, 0]));
  close(down.center, [0, -10], 1e-9);
  assert.equal(M.tangentVia([0, 0], [10, 0], [1, 0]), null);
});

test("rectangles: which line starts at a corner", () => {
  const r = M.rectangle([40, 30], [0, 0]);
  assert.deepEqual(r, { type: "rectangle", corner: [0, 0], width: 40, height: 30 });
  assert.deepEqual([[0, 0], [40, 0], [40, 30], [0, 30]].map((q) => M.cornerLine(r, q)), [0, 1, 2, 3]);
});

test("constraints that suit a selection, or what to pick instead", () => {
  const c = (type, ...sel) => M.choice(type, sel, get);
  assert.deepEqual(c("Coincident", at(0, 1), at(3, 1)).items, [{ type: "Coincident", args: [3, 1, 0, 1], ok: undefined }]);
  assert.deepEqual(c("Coincident", at(0, 1), at(-1, 1)).items[0].args, [0, 1, -1, 1]);
  assert.deepEqual(c("Coincident", at(0, 1), at(1)).items[0], { type: "PointOnObject", args: [0, 1, 1], ok: undefined });
  assert.match(c("Coincident", at(0)).why, /two points/);
  assert.equal(c("Horizontal", at(0), at(3)).items.length, 2);
  assert.ok(c("Horizontal", at(1)).why);
  assert.ok(c("Horizontal", at(-1)).why, "an axis does not move");
  assert.deepEqual(c("Parallel", at(0), at(3), at(-1)).items.map((x) => x.args), [[0, 3], [0, -1]]);
  assert.deepEqual(c("Tangent", at(0), at(1)).items[0].args, [0, 1]);
  assert.ok(c("Tangent", at(0), at(3)).why);
  assert.deepEqual(c("Equal", at(1), at(2)).items[0].args, [1, 2]);
  assert.ok(c("Equal", at(1), at(0)).why);
  assert.deepEqual(c("Symmetric", at(0, 1), at(0, 2), at(-2)).items[0].args, [0, 1, 0, 2, -2]);
  assert.deepEqual(c("Symmetric", at(0), at(1, 3)).items[0].args, [0, 1, 0, 2, 1, 3]);
  assert.ok(c("Equal").why);
});

test("dimensions measure what is there", () => {
  const c = (type, ...sel) => M.choice(type, sel, get).items;
  assert.deepEqual(c("Distance", at(0))[0].args, [0, 40]);
  assert.deepEqual(c("Distance", at(0, 1), at(3, 2))[0].args.slice(0, 4), [0, 1, 3, 2]);
  close(c("Distance", at(1, 3), at(0))[0].args, [1, 3, 0, 30]);
  close(c("Distance", at(0), at(4))[0].args, [0, 1, 4, 10]);
  assert.match(M.choice("Distance", [at(0), at(3)], get).why, /not parallel/);
  assert.deepEqual(c("DistanceX", at(3, 2), at(0, 1))[0].args, [0, 1, 3, 2, 40], "always positive");
  assert.deepEqual(c("DistanceY", at(-1, 1), at(0, 1))[0].args, [-1, 1, 0, 1, 10]);
  assert.deepEqual(c("Diameter", at(1))[0].args, [1, 16]);
  // the corner at (50, 10): from the line going up to the one going left is 90° counter-clockwise
  assert.deepEqual(c("Angle", at(0), at(3))[0].args, [3, 1, 0, 2, 90]);
  assert.deepEqual(M.smartDimension([at(1)], get), "Diameter");
  assert.deepEqual(M.smartDimension([at(2)], get), "Radius");
  assert.deepEqual(M.smartDimension([at(0), at(3)], get), "Angle");
  assert.deepEqual(M.smartDimension([at(0), at(4)], get), "Distance");
  assert.equal(M.smartDimension([at(0, 2), at(3, 1)], get), null, "joined points have no distance");
});

test("dimensions are drawn beside what they measure", () => {
  const d = M.dimension({ type: "Distance", g: [0, 0, -2000, 0, -2000, 0], value: 40 }, get, 0.1);
  close(d.at, [30, 7.8]);
  assert.equal(d.lines.length, 3);
  const a = M.dimension({ type: "Angle", g: [3, 1, 0, 2, -2000, 0], value: 90 }, get, 0.1);
  close(a.arc.c, [50, 10]);
  close([a.arc.from, a.arc.to], [Math.PI / 2, Math.PI]);
  assert.ok(M.dimension({ type: "Radius", g: [1, 0, -2000, 0, -2000, 0], value: 8 }, get, 0.1));
  assert.equal(M.dimension({ type: "Distance", g: [99, 0, -2000, 0, -2000, 0], value: 1 }, get, 0.1), null);
});

test("typed values", () => {
  close([M.parseValue("12"), M.parseValue("12,5 mm"), M.parseValue("1.5cm"), M.parseValue("1/4 in"), M.parseValue('1 1/2"')],
    [12, 12.5, 15, 6.35, 38.1]);
  close([M.parseValue("30", true), M.parseValue("30°", true), M.parseValue("-45 deg", true)], [30, 30, -45]);
  for (const bad of ["", "abc", "5 kg", "1 2"]) assert.ok(Number.isNaN(M.parseValue(bad)), bad);
  assert.ok(Number.isNaN(M.parseValue("5 mm", true)));
  assert.deepEqual([M.fmt(40), M.fmt(40.5), M.fmt(-0.001), M.fmt(1 / 3)], ["40", "40.5", "0", "0.33"]);
});

test("the grid follows the zoom, and boxes select", () => {
  assert.deepEqual([10, 1, 3, 0.1].map((s) => M.gridStep(s)), [1, 10, 5, 100]);
  assert.deepEqual(M.inBox(LIST, [5, 5], [55, 15], false), [0]);
  assert.deepEqual(M.inBox(LIST, [5, 5], [55, 15], true), [0, 3]);
  assert.deepEqual(M.inBox(LIST, [20, 5], [25, 45], true), [0, 1, 4], "lines that only cross the box");
  close(M.bounds([LIST[1]], [[[0, 0], [5, 5]]]), [0, 0, 38, 48]);
});
