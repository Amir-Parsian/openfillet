// Unit tests for openfillet/web/static/simmath.js (playing a dynamics run and charting it). Run: node --test tests/js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const SM = require(path.join(__dirname, "..", "..", "openfillet", "web", "static", "simmath.js"));

const close = (a, b, tol = 1e-9) => {
  if (Array.isArray(a) || ArrayBuffer.isView(a)) {
    assert.equal(a.length, b.length);
    Array.from(a).forEach((x, i) => close(x, b[i], tol));
    return;
  }
  assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);
};
const aboutZ = (deg) => [0, 0, Math.sin((deg * Math.PI) / 360), Math.cos((deg * Math.PI) / 360)];
const aboutY = (deg) => [0, Math.sin((deg * Math.PI) / 360), 0, Math.cos((deg * Math.PI) / 360)];

test("slerp turns at a steady rate, the short way round", () => {
  close(SM.slerp(aboutZ(0), aboutZ(90), 0), aboutZ(0));
  close(SM.slerp(aboutZ(0), aboutZ(90), 1), aboutZ(90));
  close(SM.slerp(aboutZ(0), aboutZ(90), 0.5), aboutZ(45));
  close(SM.slerp(aboutZ(0), aboutZ(90), 1 / 3), aboutZ(30));
  close(SM.slerp(aboutZ(10), aboutZ(170), 0.25), aboutZ(50));
  // the same rotation with the other sign: still the short way (20°, not 340°)
  const far = aboutZ(20).map((x) => -x);
  const mid = SM.slerp(aboutZ(0), far, 0.5);
  close(Math.abs(mid[3]), Math.cos((10 * Math.PI) / 360));
  close(Math.abs(mid[2]), Math.sin((10 * Math.PI) / 360));
  // nearly equal quaternions: no division by a vanishing sine, and still a unit quaternion
  const near = SM.slerp(aboutZ(30), aboutZ(30.0001), 0.5);
  close(Math.hypot(...near), 1);
  close(near, aboutZ(30.00005), 1e-9);
  close(SM.slerp(aboutZ(30), aboutZ(30), 0.7), aboutZ(30));
});

test("locate finds the samples around a time", () => {
  const times = [0, 0.1, 0.2, 0.5, 1];
  assert.deepEqual(SM.locate(times, 0), { i: 0, f: 0 });
  assert.deepEqual(SM.locate(times, -3), { i: 0, f: 0 });
  assert.deepEqual(SM.locate(times, 7), { i: 3, f: 1 });
  assert.deepEqual(SM.locate(times, 1), { i: 3, f: 1 });
  const at = SM.locate(times, 0.35);
  assert.equal(at.i, 2);
  close(at.f, 0.5);
  assert.equal(SM.locate(times, 0.2).i, 2);
  close(SM.locate(times, 0.2).f, 0);
  assert.deepEqual(SM.locate([], 1), { i: 0, f: 0 });
  assert.deepEqual(SM.locate([2], 1), { i: 0, f: 0 });
  assert.deepEqual(SM.locate([1, 1], NaN), { i: 0, f: 0 });
  // a long run: every sample is found
  const many = Array.from({ length: 1000 }, (_, i) => i * 0.01);
  for (const k of [0, 1, 17, 500, 998]) assert.equal(SM.locate(many, many[k] + 0.004).i, k);
});

test("values between samples lie on the straight line", () => {
  const times = [0, 1, 3];
  const values = [10, 20, 0];
  close(SM.valueAt(times, values, 0.25), 12.5);
  close(SM.valueAt(times, values, 2), 10);
  close(SM.valueAt(times, values, -1), 10);
  close(SM.valueAt(times, values, 9), 0);
  assert.ok(Number.isNaN(SM.valueAt(times, [], 1)));
  assert.equal(SM.valueAt([0], [4], 5), 4);
});

test("a pose puts the part's points where the run had them", () => {
  // a 200 mm arm hinged at the origin about Y, centre of gravity at x = 100, turned 90° (tip down)
  const q = aboutY(90);
  const m = SM.poseMatrix(q, [100, 0, 0], [0, 0, -100]);
  close(SM.applyPose(m, [100, 0, 0]), [0, 0, -100], 1e-5);
  close(SM.applyPose(m, [200, 0, 0]), [0, 0, -200], 1e-5);
  close(SM.applyPose(m, [0, 0, 0]), [0, 0, 0], 1e-5);
  close(SM.applyPose(m, [100, 5, 3]), [3, 5, -100], 1e-5);
  // column-major with a 1 in the corner, as WebGL takes it
  assert.ok(m instanceof Float32Array);
  assert.equal(m.length, 16);
  close([m[3], m[7], m[11], m[15]], [0, 0, 0, 1]);
  // no turn, no move: the identity
  close(SM.poseMatrix([0, 0, 0, 1], [5, 6, 7], [5, 6, 7]), [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
});

test("between samples a part moves straight and turns evenly", () => {
  const times = [0, 1, 2];
  const part = {
    origin: [100, 0, 0],
    positions: [100, 0, 0, 100, 0, -50, 0, 0, -100],
    rotations: [...aboutY(0), ...aboutY(0), ...aboutY(90)],
  };
  let at = SM.partAt(part, times, 0.5);
  close(at.position, [100, 0, -25]);
  close(at.q, aboutY(0));
  at = SM.partAt(part, times, 1.5);
  close(at.position, [50, 0, -75]);
  close(at.q, aboutY(45));
  close(SM.partAt(part, times, 99).position, [0, 0, -100]);
  close(SM.partAt(part, times, 99).q, aboutY(90));
  close(SM.partAt(part, times, -1).position, [100, 0, 0]);
  // the matrix at a sample is that sample's pose
  close(SM.applyPose(SM.poseAt(part, times, 2), [200, 0, 0]), [0, 0, -200], 1e-4);
  close(SM.applyPose(SM.poseAt(part, times, 0), [200, 3, 4]), [200, 3, 4], 1e-5);
  // a part with one sample stays there
  const still = { origin: [1, 2, 3], positions: [1, 2, 3], rotations: [0, 0, 0, 1] };
  close(SM.partAt(still, [0], 5).position, [1, 2, 3]);
});

test("the space a run takes up", () => {
  const parts = [
    { positions: [0, 0, 0, 10, 0, -40], reach: 5 },
    { positions: [100, 20, 0], reach: 1 },
  ];
  assert.deepEqual(SM.motionExtent(parts, (p) => p.reach), { min: [-5, -5, -45], max: [101, 21, 5] });
  assert.equal(SM.motionExtent([], () => 1), null);
  // a part that falls for ever does not stretch the view without end
  const fall = [{ positions: [0, 0, 0, 0, 0, -1e7] }];
  const limit = { min: [-500, -500, -500], max: [500, 500, 500] };
  assert.deepEqual(SM.motionExtent(fall, () => 10, limit), { min: [-10, -10, -500], max: [10, 10, 10] });
});

test("playing: speed, the end, looping", () => {
  assert.deepEqual(SM.advance(0.5, 0.1, 1, 0, 2, false), { t: 0.6, playing: true });
  close(SM.advance(0.5, 0.1, 0.25, 0, 2, false).t, 0.525);
  assert.deepEqual(SM.advance(1.95, 0.1, 1, 0, 2, false), { t: 2, playing: false });
  const again = SM.advance(1.95, 0.1, 1, 0, 2, true);
  close(again.t, 0.05);
  assert.equal(again.playing, true);
  // a run that does not start at zero, and a long pause between frames
  close(SM.advance(3.9, 0.5, 1, 3, 4, true).t, 3.4);
  close(SM.advance(3.9, 10.3, 1, 3, 4, true).t, 3.2, 1e-9);
  assert.deepEqual(SM.advance(1, 0.1, 1, 1, 1, true), { t: 1, playing: false });
});

test("events become ticks on the bar", () => {
  const events = [{ t_s: 1.0, text: "Hinge reached its upper limit (60 deg)" }, { t_s: 0.25, text: "first contact Arm – floor" },
    { t_s: 1.004, text: "Arm came to rest" }, { t_s: NaN, text: "x" }];
  const ticks = SM.eventTicks(events, 0, 2);
  assert.equal(ticks.length, 2);
  assert.deepEqual([ticks[0].at, ticks[0].count, ticks[0].text], [0.125, 1, "0.25 s: first contact Arm – floor"]);
  assert.equal(ticks[1].count, 2);
  assert.equal(ticks[1].text, "1.00 s: Hinge reached its upper limit (60 deg)\n1.00 s: Arm came to rest");
  assert.deepEqual(SM.eventTicks(null, 0, 1), []);
  // many events at one moment: a few lines, then an ellipsis
  const burst = Array.from({ length: 12 }, (_, i) => ({ t_s: 0.5, text: `e${i}` }));
  const one = SM.eventTicks(burst, 0, 1);
  assert.equal(one.length, 1);
  assert.equal(one[0].count, 12);
  assert.equal(one[0].text.split("\n").length, 7);
  assert.ok(one[0].text.endsWith("…"));
});

test("times and values for people", () => {
  assert.equal(SM.formatTime(0.5, 2), "0.50");
  assert.equal(SM.formatTime(0.0123, 0.02), "0.0123");
  assert.equal(SM.formatTime(12.34, 120), "12.3");
  assert.equal(SM.formatTime(-0.0000001, 2), "0.00");
  assert.equal(SM.formatValue(0), "0");
  assert.equal(SM.formatValue(-12.5), "-12.5");
  assert.equal(SM.formatValue(1234.5678), "1235");
  assert.equal(SM.formatValue(0.012345), "0.01235");
  assert.equal(SM.formatValue(1234567), "1.235e6");
  assert.equal(SM.formatValue(0.00012), "1.2e-4");
  assert.equal(SM.formatValue(NaN), "–");
  assert.equal(SM.formatValue(1e-12), "0");
});

test("scales have round numbers and cover the data", () => {
  assert.deepEqual(SM.niceScale(0, 60), { lo: 0, hi: 60, step: 20, ticks: [0, 20, 40, 60] });
  assert.deepEqual(SM.niceScale(-173.2, 12.9).ticks, [-200, -150, -100, -50, 0, 50]);
  assert.deepEqual(SM.niceScale(0.012, 0.047).ticks, [0.01, 0.02, 0.03, 0.04, 0.05]);
  assert.deepEqual(SM.niceScale(5, 5).ticks, [4.5, 5, 5.5]); // a flat series gets room
  assert.deepEqual(SM.niceScale(0, 0).ticks, [-1, -0.5, 0, 0.5, 1]);
  assert.deepEqual(SM.niceScale(9, 1).ticks, [0, 2, 4, 6, 8, 10]);
  assert.deepEqual(SM.niceScale(NaN, 3).ticks, [0, 0.5, 1]); // nothing to show: 0 to 1
  for (const [lo, hi] of [[0.3, 0.31], [-1e6, 3e6], [17, 4300], [1e-7, 9e-7]]) {
    const s = SM.niceScale(lo, hi);
    assert.ok(s.lo <= lo && s.hi >= hi, `${s.lo}..${s.hi} covers ${lo}..${hi}`);
    assert.ok(s.ticks.length >= 3 && s.ticks.length <= 7, String(s.ticks));
  }
});

test("series with the same unit share a scale; other units get their own", () => {
  const series = [
    { name: "Hinge_deg", unit: "deg", min: 0, max: 60, values: [] },
    { name: "Hinge_drive_Nm", unit: "N·m", min: -0.4, max: 1.3, values: [] },
    { name: "Elbow_deg", unit: "deg", min: -95, max: 10, values: [] },
    { name: "raw", unit: "", values: [3, 9, 4] }, // no min/max sent: taken from the values
  ];
  const scales = SM.unitScales(series);
  assert.deepEqual(scales.map((s) => s.unit), ["deg", "N·m", ""]);
  assert.deepEqual(scales[0].series, ["Hinge_deg", "Elbow_deg"]);
  assert.deepEqual([scales[0].lo, scales[0].hi], [-100, 100]);
  assert.deepEqual([scales[1].lo, scales[1].hi], [-0.5, 1.5]);
  assert.deepEqual([scales[2].lo, scales[2].hi], [2, 10]);
  assert.deepEqual(SM.unitScales([]), []);
  const y = SM.linear(scales[0].lo, scales[0].hi, 120, 0); // pixels grow downwards
  assert.equal(y(-100), 120);
  assert.equal(y(100), 0);
  assert.equal(y(0), 60);
  assert.equal(SM.linear(3, 3, 0, 10)(3), 5);
});

test("a long series is thinned to what the pixels can show, keeping its peaks", () => {
  const n = 5000;
  const times = Array.from({ length: n }, (_, i) => i / (n - 1));
  const values = times.map((t) => Math.sin(t * 40));
  values[3210] = 9; // one sample of contact force
  values[1234] = -7;
  const kept = SM.thin(times, values, 200);
  assert.ok(kept.length <= 800 && kept.length >= 200, String(kept.length));
  assert.ok(kept.includes(3210) && kept.includes(1234) && kept[0] === 0 && kept[kept.length - 1] === n - 1);
  assert.deepEqual(kept, [...kept].sort((a, b) => a - b));
  assert.equal(new Set(kept).size, kept.length);
  // few points: all of them
  assert.deepEqual(SM.thin([0, 1, 2], [5, 6, 7], 300), [0, 1, 2]);
  assert.deepEqual(SM.thin([], [], 300), []);
  // unevenly spaced samples (the run keeps extra ones at events)
  const uneven = [0, 0.001, 0.002, 0.003, 0.004, 0.005, 0.5, 1];
  const picked = SM.thin(uneven, [0, 5, 1, -3, 2, 0, 1, 2], 2);
  assert.deepEqual(picked, [0, 1, 3, 5, 6, 7]);
});

test("a series becomes an SVG path", () => {
  const x = SM.linear(0, 2, 40, 240);
  const y = SM.linear(0, 10, 100, 0);
  assert.equal(SM.linePath([0, 1, 2], [0, 10, 5], x, y, 200), "M40.0 100.0L140.0 0.0L240.0 50.0");
  assert.equal(SM.linePath([0, 1, 2], [0, NaN, 5], x, y, 200), "M40.0 100.0L240.0 50.0");
  assert.equal(SM.linePath([], [], x, y, 200), "");
  const n = 3000;
  const times = Array.from({ length: n }, (_, i) => (2 * i) / (n - 1));
  const d = SM.linePath(times, times.map((t) => t * t), x, y, 200);
  assert.ok(d.split("L").length <= 801, "thinned");
});

test("the pointer's place in the chart is a time", () => {
  assert.equal(SM.timeAtPixel(140, 40, 240, 0, 2), 1);
  assert.equal(SM.timeAtPixel(10, 40, 240, 0, 2), 0);
  assert.equal(SM.timeAtPixel(900, 40, 240, 0.5, 2), 2);
  assert.equal(SM.timeAtPixel(50, 40, 40, 0.5, 2), 0.5);
});

test("the series a chart starts with", () => {
  const series = [{ name: "a" }, { name: "b", default: true }, { name: "c", default: true }];
  assert.deepEqual(SM.defaultSeries(series), ["b", "c"]);
  assert.deepEqual(SM.defaultSeries([{ name: "a" }, { name: "b" }]), ["a"]);
  assert.deepEqual(SM.defaultSeries([]), []);
  const many = Array.from({ length: 9 }, (_, i) => ({ name: `s${i}`, default: true }));
  assert.equal(SM.defaultSeries(many).length, 4);
});
