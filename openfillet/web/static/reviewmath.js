/* OpenFillet: the rules of a design review, without a page.
 *
 * - threads() and approvals() read the state of a review from its entries (openfillet/web/review_store.py)
 * - anchorFor() and findAnchor() pin a comment to a part, face or edge, and find it again in another version
 * - overlayScene() puts two versions into one scene for the 3D view, by what the comparison says
 *
 * Shared by the app and the page inside a review file, and run by node for tests/js/reviewmath.test.js.
 */
"use strict";

((root, factory) => {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CopilotReviewMath = api;
})(typeof self !== "undefined" ? self : this, () => {
  const BEFORE = [0.87, 0.4, 0.05]; // orange and blue: told apart with any colour vision
  const AFTER = [0.12, 0.42, 0.85];
  const SAME = [0.62, 0.65, 0.7];

  // ------------------------------------------------------------------ entries
  /** The comments with what was said about them, oldest first:
   *  [{id, root (null: its comment is not here), replies, states, resolved, by}].
   *
   *  A comment is resolved only when every state that no later state has seen says so, and the ones who
   *  said so had seen every reply. No clock decides: two people's clocks differ, and when one resolves a
   *  comment while the other reopens it or replies, it stays open. */
  function threads(entries) {
    const byId = new Map();
    const get = (id) => {
      if (!byId.has(id)) byId.set(id, { id, root: null, replies: [], states: [], resolved: false, by: null });
      return byId.get(id);
    };
    for (const e of entries) {
      if (e.kind === "comment") get(e.id).root = e;
      else if (e.kind === "reply") get(e.thread).replies.push(e);
      else if (e.kind === "state") get(e.thread).states.push(e);
    }
    const out = [...byId.values()].filter((t) => t.root || t.replies.length);
    for (const t of out) {
      const seen = new Set();
      for (const s of t.states) for (const id of s.seen) seen.add(id);
      const last = t.states.filter((s) => !seen.has(s.id));
      const read = new Set();
      for (const s of last) for (const id of s.seen) read.add(id);
      t.resolved = last.length > 0 && last.every((s) => s.resolved) && t.replies.every((r) => read.has(r.id));
      t.by = t.resolved ? last[last.length - 1] : null;
    }
    const first = (t) => (t.root || t.replies[0]).time;
    return out.sort((a, b) => first(a) - first(b) || (a.id < b.id ? -1 : 1));
  }

  /** What a new state of a thread has to name as seen. */
  const seenIn = (t) => [...t.replies, ...t.states].map((e) => e.id);

  /** Approvals, oldest first: [{...entry, withdrawn: the withdrawal or null}]. */
  function approvals(entries) {
    const gone = new Map();
    for (const e of entries) if (e.kind === "withdrawal" && !gone.has(e.target)) gone.set(e.target, e);
    return entries.filter((e) => e.kind === "approval").map((e) => ({ ...e, withdrawn: gone.get(e.id) || null }));
  }

  const sameVersion = (a, b) => !!a && !!b && a.id === b.id && a.hash === b.hash;

  // ------------------------------------------------------------------ typed arrays as base64
  function decode(text, Type) {
    if (!text) return new Type(0);
    const bin = atob(text);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Type(bytes.buffer);
  }

  function encode(values) {
    const bytes = new Uint8Array(values.buffer, values.byteOffset, values.byteLength);
    let bin = "";
    for (let i = 0; i < bytes.length; i += 8192) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
    return btoa(bin);
  }

  // ------------------------------------------------------------------ anchors
  const marksOf = (o, element) => decode(element.startsWith("Face") ? o.face_marks : o.edge_marks, Float64Array);
  const numberOf = (element) => Number(element.slice(4)) - 1;

  function sameMark(marks, i, mark) {
    const near = (a, b, tol) => Math.abs(a - b) <= tol;
    return near(marks[i * 4], mark[0], 1e-5 * Math.abs(mark[0]) + 1e-6)
      && [1, 2, 3].every((k) => near(marks[i * 4 + k], mark[k], 1e-3));
  }

  /** A point on an edge, in the middle of its line (the centre of a circle would be beside it). */
  function onEdge(o, i) {
    const at = decode(o.edge_verts, Uint32Array);
    const p = decode(o.edge_positions, Float32Array);
    const k = Math.floor((at[i] + at[i + 1] - 1) / 2) * 3;
    return k + 2 < p.length ? [p[k], p[k + 1], p[k + 2]] : null;
  }

  function middle(o) {
    const p = decode(o.positions, Float32Array);
    if (!p.length) return null;
    const lo = [p[0], p[1], p[2]];
    const hi = [...lo];
    for (let i = 3; i < p.length; i++) { const k = i % 3; if (p[i] < lo[k]) lo[k] = p[i]; if (p[i] > hi[k]) hi[k] = p[i]; }
    return lo.map((v, k) => (v + hi[k]) / 2);
  }

  const objectIn = (scene, name) => scene.objects.find((o) => o.name === name) || null;

  /** The anchor of a comment on a part, or on its ``element`` (Face3, Edge7), clicked at ``point``. */
  function anchorFor(scene, name, element, point) {
    const o = objectIn(scene, name);
    if (!o) return {};
    const anchor = { object: o.name, label: o.label };
    const at = !element ? point || middle(o) : element.startsWith("Edge") ? onEdge(o, numberOf(element)) : point;
    if (element) {
      anchor.element = element;
      const marks = marksOf(o, element);
      const i = numberOf(element);
      if (i * 4 + 3 < marks.length) anchor.mark = [...marks.slice(i * 4, i * 4 + 4)];
    }
    const where = at || (anchor.mark ? anchor.mark.slice(1) : null);
    if (where) anchor.point = [...where].map((v) => Math.round(v * 1e4) / 1e4);
    return anchor;
  }

  /** Where an anchor is in ``scene``, which shows the comment's own version or (``own`` false) another:
   *  {state, object, element, point}. ``state``: "here"; "changed": the part is here but the face or edge
   *  is not as it was (``element`` is null, ``point`` where it used to be); "gone": the part is not. */
  function findAnchor(scene, anchor, own) {
    if (!anchor || !anchor.object) return null;
    const point = anchor.point || (anchor.mark ? anchor.mark.slice(1) : null);
    const o = objectIn(scene, anchor.object);
    if (!o) return { state: "gone", object: null, element: null, point };
    if (!anchor.element) return { state: "here", object: o.name, element: null, point: own && point ? point : middle(o) };
    const marks = marksOf(o, anchor.element);
    const kind = anchor.element.slice(0, 4);
    const i = numberOf(anchor.element);
    if (anchor.mark) {
      if (i * 4 + 3 < marks.length && sameMark(marks, i, anchor.mark)) return { state: "here", object: o.name, element: anchor.element, point };
      for (let j = 0; j * 4 + 3 < marks.length; j++) {
        if (sameMark(marks, j, anchor.mark)) return { state: "here", object: o.name, element: `${kind}${j + 1}`, point };
      }
    } else if (own && i < (kind === "Face" ? o.faces : o.edges)) {
      return { state: "here", object: o.name, element: anchor.element, point };
    }
    return { state: "changed", object: o.name, element: null, point };
  }

  // ------------------------------------------------------------------ two versions in one scene
  /** A part of ``o``: the faces (from 0) in ``faces`` and the edges in ``edges``, as an object of its own. */
  function slice(o, faces, edges) {
    const pos = decode(o.positions, Float32Array);
    const idx = decode(o.indices, Uint32Array);
    const tris = decode(o.face_tris, Uint32Array);
    const verts = decode(o.face_verts, Uint32Array);
    const line = decode(o.edge_positions, Float32Array);
    const lineAt = decode(o.edge_verts, Uint32Array);
    const nVert = faces.reduce((n, f) => n + verts[f + 1] - verts[f], 0);
    const nTri = faces.reduce((n, f) => n + tris[f + 1] - tris[f], 0);
    const nLine = edges.reduce((n, e) => n + lineAt[e + 1] - lineAt[e], 0);
    const out = { pos: new Float32Array(nVert * 3), idx: new Uint32Array(nTri * 3), tris: new Uint32Array(faces.length + 1),
      verts: new Uint32Array(faces.length + 1), line: new Float32Array(nLine * 3), lineAt: new Uint32Array(edges.length + 1) };
    let v = 0;
    let t = 0;
    faces.forEach((f, k) => {
      out.pos.set(pos.subarray(verts[f] * 3, verts[f + 1] * 3), v * 3);
      for (let i = tris[f] * 3; i < tris[f + 1] * 3; i++) out.idx[t * 3 + i - tris[f] * 3] = idx[i] - verts[f] + v;
      v += verts[f + 1] - verts[f];
      t += tris[f + 1] - tris[f];
      out.verts[k + 1] = v;
      out.tris[k + 1] = t;
    });
    let n = 0;
    edges.forEach((e, k) => {
      out.line.set(line.subarray(lineAt[e] * 3, lineAt[e + 1] * 3), n * 3);
      n += lineAt[e + 1] - lineAt[e];
      out.lineAt[k + 1] = n;
    });
    return { ...o, closed: false, faces: faces.length, edges: edges.length, triangles: nTri, positions: encode(out.pos),
      indices: encode(out.idx), face_tris: encode(out.tris), face_verts: encode(out.verts),
      edge_positions: encode(out.line), edge_verts: encode(out.lineAt) };
  }

  const range = (n) => Array.from({ length: n }, (_, i) => i);

  /** The edges of ``o`` that ``other`` does not have. */
  function newEdges(o, other) {
    const key = (m, i) => [0, 1, 2, 3].map((k) => Math.round(m[i * 4 + k] * 500)).join(" ");
    const theirs = decode(other.edge_marks, Float64Array);
    const known = new Set(range(theirs.length / 4).map((i) => key(theirs, i)));
    const mine = decode(o.edge_marks, Float64Array);
    return range(mine.length / 4).filter((i) => !known.has(key(mine, i)));
  }

  /** Two versions as one scene. ``mode``: "before" or "after" shows that version alone, as it is. "both"
   *  shows one over the other: what is the same see-through and grey, what the later version has
   *  differently blue, and over it, see-through, what the earlier one had in orange.
   *
   *  Returns {scene, sources}: ``sources`` maps the names of the scene's objects to what they are made
   *  from ({object, side: "before" | "after", faces, edges}), so that a pick can be told (see source). */
  function overlayScene(before, after, comparison, mode) {
    const status = new Map(comparison.parts.map((p) => [p.name, p]));
    const objects = [];
    const sources = new Map();
    const put = (o, side, faces, edges, color, opacity, suffix = "") => {
      if (o.kind !== "mesh" && !faces.length && !edges.length) return;
      const name = `${o.name}\u001f${side}${suffix}`;
      const whole = o.kind === "mesh" || (faces.length === o.faces && edges.length === o.edges);
      objects.push({ ...(whole ? o : slice(o, faces, edges)), name, label: side === "before" ? `${o.label} (before)` : o.label,
        key: `${name}${mode}`, color, opacity });
      sources.set(name, { object: o.name, side, faces, edges });
    };
    const overlay = (scene, side) => {
      const later = side === "after";
      const [color, opacity] = later ? [AFTER, 1] : [BEFORE, 0.45];
      for (const o of scene.objects) {
        const p = status.get(o.name);
        const all = range(o.faces);
        const lines = range(o.edges);
        const own = p && p[`${side}_faces`];
        const twin = objectIn(later ? before : after, o.name);
        if (!p || p.status === "edited") {
          if (later) put(o, side, all, lines, SAME, 0.3);
        } else if (p.status === "changed" && own && twin) {
          const differs = new Set(own);
          const fresh = newEdges(o, twin);
          const isFresh = new Set(fresh);
          put(o, side, own, fresh, color, opacity);
          if (later) put(o, side, all.filter((f) => !differs.has(f)), lines.filter((e) => !isFresh.has(e)), SAME, 0.3, " same");
        } else {
          put(o, side, all, lines, color, opacity);
        }
      }
    };
    if (mode === "both") {
      overlay(before, "before");
      overlay(after, "after");
    } else {
      for (const o of (mode === "before" ? before : after).objects) put(o, mode, range(o.faces), range(o.edges), o.color, o.opacity);
    }
    const boxes = [before.bounds, after.bounds].filter(Boolean);
    const bounds = boxes.length ? [0, 1, 2].map((i) => Math.min(...boxes.map((b) => b[i])))
      .concat([3, 4, 5].map((i) => Math.max(...boxes.map((b) => b[i])))) : null;
    return { scene: { ...after, bounds, objects, skipped: [] }, sources };
  }

  /** What a pick in an overlay is: {side, object, element} with the element's name in its own version. */
  function source(sources, name, element) {
    const s = sources.get(name);
    if (!s) return null;
    if (!element) return { side: s.side, object: s.object, element: null };
    const list = element.startsWith("Face") ? s.faces : s.edges;
    return { side: s.side, object: s.object, element: `${element.slice(0, 4)}${list[numberOf(element)] + 1}` };
  }

  return { BEFORE, AFTER, SAME, threads, seenIn, approvals, sameVersion, decode, encode, anchorFor, findAnchor, slice,
    overlayScene, source };
});
