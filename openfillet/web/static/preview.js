/* OpenFillet: what a command would do, shown in the 3D view before it is applied.
 *
 * The preview is the command itself: POST /api/projects/<id>/preview runs the tool and rolls it back
 * (openfillet/scene/direct.py), and answers with the objects it would make or change as triangles, the
 * parts it would only move, and what would disappear. Here they are drawn over the model: new and
 * changed objects see-through in the accent colour, moved parts where they would be, the rest hidden.
 * The picture goes away with the next model (viewer.load), or when the form or tool is closed.
 *
 * CopilotPreview(viewer) -> {show(answer), clear()}; CopilotPreviewer(host) asks the server, one request
 * at a time and only for the newest values.
 */
"use strict";

(() => {
  const WAIT_MS = 180; // after the last key before the server is asked
  const STALE_MS = 4000; // an applied command's preview waits this long for the new model
  const TINT = [0.27, 0.52, 0.95];
  const OPACITY = 0.62;

  const mix = (a, b, t) => a.map((x, k) => x + (b[k] - x) * t);
  const SURFACE = { color2: TINT, metallic: 0, roughness: 0.6, clearcoat: 0, emission: 0, pattern: 0, scale: 1,
    strength: 0, axis: 2, origin: [0, 0, 0] };

  /** The objects of a mesh payload as viewer.js draws them. Their names are their own, so that nothing that
   *  is known about the objects of the model (selection, results, poses) applies to them. */
  function drawables(v, scene) {
    const geometries = new Map();
    return scene.objects.filter((o) => v.uint32 || o.triangles * 3 <= 65535).map((src) => {
      if (!geometries.has(src.geometry)) geometries.set(src.geometry, v.geometry(scene.geometries[src.geometry]));
      const color = mix(src.color, TINT, 0.6);
      return v.drawable(Object.assign({}, src, { name: `preview:${src.name}`, closed: false, color, opacity: OPACITY,
        surface: Object.assign({}, SURFACE, { color2: color }) }), geometries.get(src.geometry));
    });
  }

  function corners(box) {
    const out = [];
    for (let i = 0; i < 8; i++) out.push([0, 1, 2].map((k) => (i >> k & 1 ? box.max[k] : box.min[k])));
    return out;
  }

  const apply = (m, p) => [0, 1, 2].map((k) => m[k] * p[0] + m[4 + k] * p[1] + m[8 + k] * p[2] + m[12 + k]);

  /** The box around objects shown moved by ``poses``, or null. */
  function movedBox(v, poses) {
    let box = null;
    for (const o of v.objects) {
      const m = poses.get(o.name);
      if (!m) continue;
      const own = { min: [Infinity, Infinity, Infinity], max: [-Infinity, -Infinity, -Infinity] };
      const p = o.positions;
      for (let i = 0; i < p.length; i++) {
        const k = i % 3;
        if (p[i] < own.min[k]) own.min[k] = p[i];
        if (p[i] > own.max[k]) own.max[k] = p[i];
      }
      if (own.min[0] > own.max[0]) continue;
      for (const c of corners(own).map((q) => apply(m, q))) {
        box = box ? { min: box.min.map((x, k) => Math.min(x, c[k])), max: box.max.map((x, k) => Math.max(x, c[k])) }
          : { min: c.slice(), max: c.slice() };
      }
    }
    return box;
  }

  /** Draw a command's effect over the model (``answer``: {scene, moved, hidden}), or take it away (null). */
  function setPreview(answer) {
    const v = this;
    const old = v.preview;
    if (!old && !answer) return;
    const gl = v.gl;
    if (old) {
      if (gl && !v.lost) for (const o of old.objects) for (const b of Object.values(o.gl)) if (b) gl.deleteBuffer(b);
      v.preview = null;
      if (old.posed) v.setPoses(null);
    }
    if (answer && gl && !v.lost) {
      const b = answer.scene && answer.scene.bounds;
      const poses = new Map((answer.moved || []).map((m) => [m.name, m.matrix]));
      v.preview = {
        objects: answer.scene && answer.scene.objects ? drawables(v, answer.scene) : [],
        hidden: new Set(answer.hidden || []),
        box: b ? { min: b.slice(0, 3), max: b.slice(3) } : null,
        posed: poses.size > 0,
      };
      if (poses.size) v.setPoses(poses, movedBox(v, poses));
    }
    v.updateBounds();
    v.pickDirty = true;
    if (!v.objects.length) { // an empty project: the preview is all there is to see
      const box = v.preview && v.preview.box;
      v.message.hidden = !!box;
      if (box) {
        const pts = corners(box);
        const c = v.camera || { direction: [1, -1, 0.8], up: [0, 0, 1] };
        v.camera = v.fitted(c.direction, c.up, null, (fn) => pts.forEach((p) => fn(p, 0)));
        v.camera.height *= 1.6;
      }
    }
    v.render();
  }
  if (window.CopilotViewer) window.CopilotViewer.prototype.setPreview = setPreview;

  /** Asks for previews. ``host``: {api, projectId(), viewer()}. */
  class Previewer {
    constructor(host) {
      this.host = host;
      this.seq = 0;
      this.timer = 0;
      this.flying = false;
      this.next = null;
    }

    /** Show what ``tool`` with ``args`` would do, soon; ``done(error, answer)`` tells how it went. The
     *  picture so far stays until the answer is there. */
    ask(tool, args, done, wait = WAIT_MS) {
      const key = JSON.stringify([tool, args]);
      if (key === this.key) return; // the same as is shown or on its way
      this.key = key;
      this.seq += 1;
      this.next = { tool, args, done, seq: this.seq, pid: this.host.projectId() };
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.send(), wait);
    }

    async send() {
      if (this.flying || !this.next) return;
      const job = this.next;
      this.next = null;
      this.flying = true;
      let error = null;
      let answer = null;
      try {
        answer = await this.host.api("POST", `/api/projects/${job.pid}/preview`, { tool: job.tool, args: job.args });
      } catch (err) {
        error = err;
      }
      this.flying = false;
      if (job.seq === this.seq && this.host.projectId() === job.pid) {
        const v = this.host.viewer();
        if (v) v.setPreview(answer);
        if (job.done) job.done(error, answer);
      }
      if (this.next) this.send();
    }

    /** Take the preview away, and forget what was asked. ``applied``: the command ran, so what is shown is
     *  true; it stays until the new model is there. */
    clear(applied) {
      this.seq += 1;
      const seq = this.seq;
      this.key = null;
      this.next = null;
      clearTimeout(this.timer);
      const v = this.host.viewer();
      if (!v) return;
      if (!applied) { v.setPreview(null); return; }
      const shown = v.preview;
      setTimeout(() => { if (v.preview === shown && seq === this.seq) v.setPreview(null); }, STALE_MS);
    }
  }

  window.CopilotPreviewer = Previewer;
})();
