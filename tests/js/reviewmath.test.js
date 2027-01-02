// Unit tests of the rules of a review (openfillet/web/static/reviewmath.js).
// Run: node --test tests/js/reviewmath.test.js   (tests/test_web_viewer.py runs it too when Node is installed)
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const RM = require(path.join(__dirname, "..", "..", "openfillet", "web", "static", "reviewmath.js"));

const V = { id: 1, hash: "a" };
const comment = (id, time = 1) => ({ id, kind: "comment", time, text: id, author: "A", version: V, anchor: {} });
const reply = (id, thread, time = 2) => ({ id, kind: "reply", thread, time, text: id, author: "B" });
const state = (id, thread, resolved, seen, time = 3) => ({ id, kind: "state", thread, resolved, seen, time, author: "C" });
const resolved = (...entries) => RM.threads(entries)[0].resolved;

test("a comment is resolved while nobody disagrees and nothing was said unseen", () => {
  const c = comment("c");
  assert.equal(resolved(c), false);
  assert.equal(resolved(c, state("s", "c", true, [])), true);
  assert.equal(resolved(c, reply("r", "c"), state("s", "c", true, ["r"])), true);
  // a reply after it, or one that crossed with it, whatever the clocks say
  assert.equal(resolved(c, reply("r", "c", 9), state("s", "c", true, [], 3)), false);
  assert.equal(resolved(c, reply("r", "c", 1), state("s", "c", true, [], 3)), false);
});

test("the last word is the one that has seen the others, not the latest time", () => {
  const c = comment("c");
  const done = state("s1", "c", true, [], 100);
  assert.equal(resolved(c, done, state("s2", "c", false, ["s1"], 5)), false);
  assert.equal(resolved(c, done, state("s2", "c", false, ["s1"], 5), state("s3", "c", true, ["s1", "s2"], 1)), true);
  // two people who did not know of each other: open, in both orders
  assert.equal(resolved(c, done, state("s2", "c", false, [], 200)), false);
  assert.equal(resolved(c, state("s2", "c", false, [], 1), done), false);
  assert.equal(resolved(c, done, state("s2", "c", true, [], 200)), true);
});

test("replies to a comment that is not here are still shown", () => {
  const [t] = RM.threads([reply("r", "gone")]);
  assert.equal(t.root, null);
  assert.equal(t.replies.length, 1);
  assert.deepEqual(RM.threads([state("s", "gone", true, [])]), []);
});

test("withdrawn approvals stay on record", () => {
  const list = RM.approvals([{ id: "a", kind: "approval", version: V }, { id: "b", kind: "approval", version: V }, { id: "w", kind: "withdrawal", target: "a", author: "X" }]);
  assert.deepEqual(list.map((a) => a.withdrawn && a.withdrawn.author), ["X", null]);
});

// -- a strip of squares side by side: face n spans x = n..n+1 (one face per entry of ``at``)
function strip(name, at) {
  const pos = [];
  const idx = [];
  const marks = [];
  const lines = [];
  const edgeMarks = [];
  at.forEach((x, n) => {
    pos.push(x, 0, 0, x + 1, 0, 0, x + 1, 1, 0, x, 1, 0);
    idx.push(...[0, 1, 2, 0, 2, 3].map((i) => i + n * 4));
    marks.push(1, x + 0.5, 0.5, 0);
    lines.push(x, 0, 0, x + 1, 0, 0);
    edgeMarks.push(1, x + 0.5, 0, 0);
  });
  const n = at.length;
  const steps = (k) => Uint32Array.from({ length: n + 1 }, (_, i) => i * k);
  return { name, label: name, kind: "shape", color: [1, 1, 1], opacity: 1, faces: n, edges: n, triangles: n * 2,
    positions: RM.encode(Float32Array.from(pos)), indices: RM.encode(Uint32Array.from(idx)), face_tris: RM.encode(steps(2)),
    face_verts: RM.encode(steps(4)), edge_positions: RM.encode(Float32Array.from(lines)), edge_verts: RM.encode(steps(2)),
    face_marks: RM.encode(Float64Array.from(marks)), edge_marks: RM.encode(Float64Array.from(edgeMarks)) };
}
const scene = (...objects) => ({ bounds: [0, 0, 0, 9, 1, 0], objects, skipped: [] });

test("arrays survive base64", () => {
  const big = Float32Array.from({ length: 30000 }, (_, i) => i / 7);
  assert.deepEqual(RM.decode(RM.encode(big), Float32Array), big);
  assert.equal(RM.decode("", Uint32Array).length, 0);
});

test("a comment finds its face again when the numbers changed", () => {
  const anchor = RM.anchorFor(scene(strip("P", [0, 1, 2])), "P", "Face3", [2.4, 0.6, 0]);
  assert.deepEqual(anchor, { object: "P", label: "P", element: "Face3", mark: [1, 2.5, 0.5, 0], point: [2.4, 0.6, 0] });
  const now = scene(strip("P", [2, 0, 5]));
  assert.equal(RM.findAnchor(now, anchor, false).element, "Face1");
  const cut = RM.findAnchor(scene(strip("P", [0, 5])), anchor, false);
  assert.deepEqual([cut.state, cut.element, cut.point], ["changed", null, [2.4, 0.6, 0]]);
  assert.equal(RM.findAnchor(scene(strip("Q", [0])), anchor, false).state, "gone");
  assert.equal(RM.findAnchor(now, {}, true), null);
  assert.deepEqual(RM.anchorFor(now, "P", "Edge2", null).point, [0, 0, 0]);
});

test("an overlay shows the changed faces of both, and a pick in it names the original face", () => {
  const before = scene(strip("P", [0, 1, 2]), strip("Old", [0]), strip("Same", [7]));
  const after = scene(strip("P", [0, 5, 1]), strip("New", [0]), strip("Same", [7]));
  const comparison = { parts: [{ name: "P", status: "changed", before_faces: [2], after_faces: [1] },
    { name: "Old", status: "removed" }, { name: "New", status: "added" }] };
  const { scene: made, sources } = RM.overlayScene(before, after, comparison, "both");
  const by = new Map(made.objects.map((o) => [o.name, o]));
  assert.equal(by.size, made.objects.length);
  const find = (object, side, color) => [...by.values()].find((o) => {
    const s = sources.get(o.name);
    return s.object === object && s.side === side && o.color === color;
  });
  const gone = find("P", "before", RM.BEFORE);
  assert.equal(gone.faces, 1);
  assert.equal(gone.edges, 1);
  assert.deepEqual([...RM.decode(gone.positions, Float32Array)].slice(0, 4), [2, 0, 0, 3]);
  assert.deepEqual([...RM.decode(gone.indices, Uint32Array)], [0, 1, 2, 0, 2, 3]);
  assert.deepEqual(RM.source(sources, gone.name, "Face1"), { side: "before", object: "P", element: "Face3" });
  const same = find("P", "after", RM.SAME);
  assert.equal(same.faces, 2);
  assert.equal(RM.source(sources, same.name, "Face2").element, "Face3");
  assert.equal(RM.source(sources, same.name, "Edge2").element, "Edge3");
  assert.ok(find("Old", "before", RM.BEFORE) && find("New", "after", RM.AFTER) && find("Same", "after", RM.SAME));
  assert.equal(find("Same", "before", RM.SAME), undefined);

  const alone = RM.overlayScene(before, after, comparison, "before");
  assert.deepEqual(alone.scene.objects.map((o) => [o.faces, o.color]), [[3, [1, 1, 1]], [1, [1, 1, 1]], [1, [1, 1, 1]]]);
});
