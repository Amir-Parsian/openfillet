// Unit tests for openfillet/web/static/viewmath.js (the 3D view's geometry). Run: node --test tests/js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const VM = require(path.join(__dirname, "..", "..", "openfillet", "web", "static", "viewmath.js"));

const close = (a, b, tol = 1e-6) => {
  if (Array.isArray(a)) { a.forEach((x, i) => close(x, b[i], tol)); return; }
  assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
};
const circle = (c, r, n, from = 0, to = 2 * Math.PI, z = 0) => {
  const pts = [];
  for (let i = 0; i <= n; i++) {
    const t = from + ((to - from) * i) / n;
    pts.push([c[0] + r * Math.cos(t), c[1] + r * Math.sin(t), z]);
  }
  return pts;
};

test("numbers for people", () => {
  assert.equal(VM.num(42.42640687), "42.426");
  assert.equal(VM.num(40), "40");
  assert.equal(VM.num(-0.0000001), "0");
  assert.equal(VM.num(89.99999, 2), "90");
  assert.equal(VM.num(NaN), "–");
});

test("grid spacing follows 1-2-5 steps with major lines every 5 or 10", () => {
  assert.deepEqual(VM.gridSpacing(0.1, 16), { minor: 2, major: 10 }); // 1.6 mm -> 2
  assert.deepEqual(VM.gridSpacing(0.05, 16), { minor: 1, major: 10 }); // 0.8 mm -> 1
  assert.deepEqual(VM.gridSpacing(0.2, 16), { minor: 5, major: 50 }); // 3.2 mm -> 5
  assert.deepEqual(VM.gridSpacing(0.5, 16), { minor: 10, major: 100 });
  assert.deepEqual(VM.gridSpacing(0.001, 16), { minor: 0.02, major: 0.1 });
  assert.deepEqual(VM.gridSpacing(0.625, 16), { minor: 10, major: 100 }); // exactly 10 mm
  assert.deepEqual(VM.gridSpacing(0, 16), { minor: 1, major: 10 });
  for (const mm of [0.003, 0.07, 0.4, 3, 47]) {
    const g = VM.gridSpacing(mm, 16);
    assert.ok(g.minor >= mm * 16 * (1 - 1e-9), `minor ${g.minor} too small for ${mm}`);
    assert.ok(g.minor < mm * 16 * 2.5 + 1e-12, `minor ${g.minor} too big for ${mm}`);
    const lead = g.major / 10 ** Math.floor(Math.log10(g.major) + 1e-9);
    assert.ok(Math.abs(lead - 1) < 1e-9 || Math.abs(lead - 5) < 1e-9, `major ${g.major}`);
  }
});

test("a straight edge: exact length and midpoint", () => {
  const e = VM.analyseEdge([[0, 0, 0], [10, 0, 0], [40, 0, 0]]);
  assert.equal(e.straight, true);
  assert.equal(e.lengthApprox, false);
  close(e.length, 40);
  close(e.mid, [20, 0, 0]);
  close(e.direction, [1, 0, 0]);
  assert.equal(e.circle, null);
});

test("a full circle: centre and radius from its polyline, no midpoint", () => {
  const e = VM.analyseEdge(circle([20, 15, 0], 5, 36));
  assert.equal(e.closed, true);
  assert.ok(e.circle);
  close(e.circle.center, [20, 15, 0], 1e-9);
  close(e.circle.radius, 5, 1e-9);
  close(e.length, 2 * Math.PI * 5, 1e-9);
  close(Math.abs(e.circle.normal[2]), 1, 1e-9);
  assert.equal(e.mid, null);
});

test("an arc: sweep, true length and the midpoint on the arc", () => {
  const e = VM.analyseEdge(circle([0, 0, 3], 10, 9, 0, Math.PI / 2, 3));
  assert.ok(e.circle && !e.closed);
  close(e.circle.radius, 10, 1e-9);
  close(Math.abs(e.circle.sweep), Math.PI / 2, 1e-9);
  close(e.length, 5 * Math.PI, 1e-9);
  close(e.mid, [10 * Math.SQRT1_2, 10 * Math.SQRT1_2, 3], 1e-9);
  assert.equal(e.midApprox, false);
  // the other way round
  const back = VM.analyseEdge(circle([0, 0, 3], 10, 9, 0, Math.PI / 2, 3).reverse());
  close(back.mid, [10 * Math.SQRT1_2, 10 * Math.SQRT1_2, 3], 1e-9);
});

test("a spline: polyline length and midpoint, marked approximate", () => {
  const pts = [[0, 0, 0], [1, 1, 0], [2, 0, 0], [3, 2, 0], [5, 1, 0]];
  const e = VM.analyseEdge(pts);
  assert.equal(e.straight, false);
  assert.equal(e.circle, null);
  assert.equal(e.lengthApprox, true);
  assert.equal(e.midApprox, true);
  assert.ok(e.mid);
});

test("closest points of segments and of a polyline to a line of sight", () => {
  const s = VM.segmentSegment([0, 0, 0], [10, 0, 0], [5, -5, 3], [5, 5, 3]);
  close(s.d, 3);
  close(s.pa, [5, 0, 0]);
  close(s.pb, [5, 0, 3]);
  const p = VM.closestOnPolylineToRay([[0, 0, 0], [10, 0, 0], [10, 10, 0]], [8, -1, 50], [0, 0, -1], 200);
  close(p, [8, 0, 0]);
  close(VM.closestOnSegment([20, 5, 0], [0, 0, 0], [10, 0, 0]), [10, 0, 0]);
});

const vertex = (p, element = "Edge1") => ({ kind: "vertex", object: "Box", label: "Box", element, point: p, approx: false });
const box = (n, c) => ({ planar: true, normal: n, center: c, area: 100 });

test("measuring two vertices: distance and deltas, from vertex positions", () => {
  const r = VM.measure([vertex([40, 0, 10]), vertex([40, 30, 10])]);
  const rows = Object.fromEntries(r.rows.map((x) => [x.label, x.value]));
  close(rows.Distance, 30);
  close(rows["ΔX"], 0);
  close(rows["ΔY"], 30);
  close(rows["ΔZ"], 0);
  assert.equal(r.text, "30 mm");
  assert.equal(r.source, "vertices");
  assert.equal(r.query, null); // points are not references FreeCAD can measure
  close(r.dim.from, [40, 0, 10]);
});

test("measuring an approximate point says so", () => {
  const r = VM.measure([vertex([0, 0, 0]), { kind: "point", object: "M", label: "Mesh", point: [3, 4, 0], approx: true }]);
  assert.equal(r.text, "≈ 5 mm");
  assert.equal(r.source, "mesh");
  assert.ok(r.rows.every((x) => x.approx));
});

test("measuring faces: angle, and the gap between parallel planes", () => {
  const top = { kind: "face", object: "Box", label: "Box", element: "Face6", face: box([0, 0, 1], [20, 15, 10]), point: [1, 1, 10] };
  const front = { kind: "face", object: "Box", label: "Box", element: "Face3", face: box([0, -1, 0], [20, 0, 5]), point: [1, 0, 1] };
  const bottom = { kind: "face", object: "Box", label: "Box", element: "Face5", face: box([0, 0, -1], [20, 15, 0]), point: [1, 1, 0] };
  const a = VM.measure([top, front]);
  assert.equal(a.rows[0].label, "Angle");
  close(a.rows[0].value, 90);
  assert.deepEqual(a.query, { a: "Box:Face6", b: "Box:Face3" });
  const g = VM.measure([top, bottom]);
  assert.equal(g.rows[0].label, "Distance");
  close(g.rows[0].value, 10);
  assert.equal(g.text, "10 mm");
  // a point and a flat face: the perpendicular distance
  const p = VM.measure([vertex([5, 5, 25]), top]);
  close(p.rows[0].value, 15);
});

test("measuring one edge or face, then FreeCAD's exact values replace the estimates", () => {
  const ring = VM.analyseEdge(circle([0, 0, 0], 5, 24));
  const one = VM.measure([{ kind: "edge", object: "Cyl", label: "Cylinder", element: "Edge1", edge: ring, point: [5, 0, 0] }]);
  assert.equal(one.text, "R 5 mm");
  assert.deepEqual(one.query, { a: "Cyl:Edge1" });
  const exact = VM.withExact(one, { reference: "Cyl:Edge1", length: 31.4159, radius: 5 });
  assert.equal(exact.source, "exact");
  close(exact.rows.find((x) => x.label === "Length").value, 31.4159);
  close(exact.rows.find((x) => x.label === "Diameter").value, 10);

  const spline = VM.analyseEdge([[0, 0, 0], [1, 1, 0], [2, 0, 0], [3, 2, 0]]);
  const s = VM.measure([{ kind: "edge", object: "S", label: "S", element: "Edge2", edge: spline, point: [0, 0, 0] }]);
  assert.ok(s.text.startsWith("≈ "));
  const sx = VM.withExact(s, { length: 4.5 });
  assert.equal(sx.text, "4.5 mm");
  assert.equal(sx.rows[0].approx, false);

  const pair = VM.measure([
    { kind: "edge", object: "S", label: "S", element: "Edge2", edge: spline, samples: [[0, 0, 0], [3, 2, 0]], point: [0, 0, 0] },
    { kind: "face", object: "B", label: "B", element: "Face1", face: { planar: false, normal: [0, 0, 1], center: [0, 0, 9], area: 3 },
      samples: [[0, 0, 7], [1, 1, 9]], point: [0, 0, 7] }]);
  assert.equal(pair.rows[0].label, "Minimum distance");
  assert.ok(pair.rows[0].approx);
  const px = VM.withExact(pair, { min_distance: 6.5, closest_points: [[0, 0, 0], [0, 0, 6.5]] });
  close(px.rows[0].value, 6.5);
  assert.equal(px.text, "6.5 mm");
  close(px.dim.to, [0, 0, 6.5]);
});

test("view cube regions: names, standard views and the camera for each", () => {
  assert.equal(VM.regionName("0,-1,0"), "Front");
  assert.equal(VM.regionName("0,-1,1"), "Top front edge");
  assert.equal(VM.regionName("1,-1,1"), "Top front right corner");
  assert.deepEqual(VM.regionView("0,0,1"), { direction: [0, 0, 1], up: [0, 1, 0], view: "top" });
  assert.equal(VM.regionView("1,-1,1").view, "iso");
  const edge = VM.regionView("1,0,-1");
  close(edge.direction, [Math.SQRT1_2, 0, -Math.SQRT1_2]);
  assert.deepEqual(edge.up, [0, 0, 1]);
  assert.equal(edge.view, null);
});

test("the cube from the front shows the front face's 9 cells and its label upright", () => {
  // front view: right = +X, up = +Z, towards the eye = -Y
  const g = VM.cubeGeometry([1, 0, 0], [0, 0, 1], [0, -1, 0], 30, 50, 50);
  assert.equal(g.cells.length, 9);
  const keys = new Set(g.cells.map((c) => c.key));
  for (const k of ["0,-1,0", "0,-1,1", "1,-1,1", "-1,-1,-1", "1,-1,0"]) assert.ok(keys.has(k), k);
  const face = g.cells.find((c) => c.kind === "face");
  // the face cell is the middle square, centred on the cube's centre
  const xs = face.points.map((p) => p[0]);
  close((Math.min(...xs) + Math.max(...xs)) / 2, 50);
  assert.equal(g.labels.length, 1);
  assert.equal(g.labels[0].text, "Front");
  close(g.labels[0].matrix, [0.3, 0, 0, 0.3, 50, 50]); // not mirrored, not rotated
  // the top cell of the front face is above the centre on screen (y down)
  const topEdge = g.cells.find((c) => c.key === "0,-1,1");
  assert.ok(Math.max(...topEdge.points.map((p) => p[1])) <= 50);
});

test("an iso view shows three faces; every cube region can be reached", () => {
  const d = VM.norm([1, -1, 1]);
  const up = VM.norm([-1, 1, 2]);
  const right = VM.cross(VM.scale(d, -1), up);
  const g = VM.cubeGeometry(right, up, d, 30, 50, 50);
  assert.equal(g.cells.length, 27);
  assert.deepEqual(g.labels.map((l) => l.text).sort(), ["Front", "Right", "Top"]);
  const all = new Set();
  for (const sx of [-1, 1]) for (const sy of [-1, 1]) for (const sz of [-1, 1]) {
    const dir = VM.norm([sx, sy, sz]);
    const u = Math.abs(dir[2]) > 0.99 ? [0, 1, 0] : VM.norm(VM.sub([0, 0, 1], VM.scale(dir, dir[2])));
    const r = VM.cross(VM.scale(dir, -1), u);
    for (const c of VM.cubeGeometry(r, u, dir, 30, 50, 50).cells) all.add(c.key);
  }
  assert.equal(all.size, 26);
});

test("section plane helpers", () => {
  const bounds = { min: [0, 0, 0], max: [40, 30, 10] };
  assert.deepEqual(VM.planeRange([0, 0, 1], bounds), [0, 10]);
  close(VM.planeRange(VM.norm([1, 1, 0]), bounds), [0, 70 / Math.SQRT2]);
  assert.deepEqual(VM.clipPlane([0, 0, 2], 5, false), [0, 0, 1, 5]);
  assert.deepEqual(VM.clipPlane([0, 0, 1], 5, true), [-0, -0, -1, -5]);
  const [a, b] = VM.planeAxes([0, 0, 1]);
  close(VM.dot(a, b), 0);
  close(VM.dot(a, [0, 0, 1]), 0);
  close(VM.len(VM.cross(a, b)), 1);
});

test("the noise of surface patterns is the one of openfillet/scene/shading.py", () => {
  // tests/test_appearance.py pins noise_table() to the same bytes
  const t = VM.noiseTable();
  assert.equal(t.length, 65536);
  assert.equal(Buffer.from(t.slice(0, 8)).toString("hex"), "62410c640fcc9562");
  assert.equal(Buffer.from(t.slice(65528)).toString("hex"), "63634760c29e2ffe");
});
