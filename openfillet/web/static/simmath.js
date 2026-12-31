/* The arithmetic of playing a dynamics run in the 3D view and charting it: where a part is between two
 * recorded samples, the scales and ticks of the chart, which points of a long series to draw.
 *
 * Pure functions on plain arrays, no DOM or WebGL: the page loads this file as window.CopilotSimMath
 * (before simulation.js), and the tests in tests/js load it with require().
 *
 * A run comes from openfillet/tools/simulation_view.py: per part its centre of gravity at the start
 * (``origin``), where that point is at every sample (``positions``, 3 numbers each, mm) and how the part
 * is turned since the start (``rotations``, 4 numbers each: a quaternion x, y, z, w). A point p of the
 * part as modelled is shown at R(q)(p − origin) + position.
 */
"use strict";

((root, factory) => {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CopilotSimMath = api;
})(typeof self !== "undefined" ? self : this, () => {
  const clamp = (x, lo, hi) => Math.min(hi, Math.max(lo, x));

  // ------------------------------------------------------------------ motion
  /** Between two unit quaternions (x, y, z, w) the short way round, t from 0 to 1; a unit quaternion. */
  function slerp(a, b, t) {
    let dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3];
    const s = dot < 0 ? -1 : 1; // q and −q are the same rotation: take the nearer one
    dot *= s;
    let wa = 1 - t;
    let wb = t;
    if (dot < 0.9995) { // nearly equal: the straight line is as good, and sin(angle) is not near zero
      const angle = Math.acos(Math.min(1, dot));
      const sin = Math.sin(angle);
      wa = Math.sin((1 - t) * angle) / sin;
      wb = Math.sin(t * angle) / sin;
    }
    const q = [wa * a[0] + wb * s * b[0], wa * a[1] + wb * s * b[1], wa * a[2] + wb * s * b[2], wa * a[3] + wb * s * b[3]];
    const n = Math.hypot(q[0], q[1], q[2], q[3]) || 1;
    return [q[0] / n, q[1] / n, q[2] / n, q[3] / n];
  }

  /** Where a time falls in increasing sample times: {i, f} with times[i] <= t <= times[i + 1] and f the
   *  fraction of the way (0 to 1). Times outside the run are its first or last sample. */
  function locate(times, t) {
    const n = times.length;
    if (n < 2 || !(t > times[0])) return { i: 0, f: 0 };
    if (t >= times[n - 1]) return { i: n - 2, f: 1 };
    let lo = 0;
    let hi = n - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (times[mid] <= t) lo = mid; else hi = mid;
    }
    const span = times[lo + 1] - times[lo];
    return { i: lo, f: span > 0 ? (t - times[lo]) / span : 0 };
  }

  /** A series' value at a time: straight lines between its samples. */
  function valueAt(times, values, t) {
    if (!values.length) return NaN;
    if (values.length < 2 || times.length < 2) return values[0];
    const { i, f } = locate(times, t);
    return values[i] + (values[i + 1] - values[i]) * f;
  }

  /** A part's turn and place at a time: {q, position}; positions go straight between samples, turns by slerp. */
  function partAt(part, times, t) {
    const { i, f } = locate(times, t);
    const p = part.positions;
    const r = part.rotations;
    const last = Math.max(0, Math.min(i + 1, p.length / 3 - 1));
    const first = Math.min(i, last);
    const qa = [r[first * 4], r[first * 4 + 1], r[first * 4 + 2], r[first * 4 + 3]];
    const pa = [p[first * 3], p[first * 3 + 1], p[first * 3 + 2]];
    if (f <= 0 || last === first) return { q: qa, position: pa };
    const qb = [r[last * 4], r[last * 4 + 1], r[last * 4 + 2], r[last * 4 + 3]];
    return {
      q: slerp(qa, qb, f),
      position: [pa[0] + (p[last * 3] - pa[0]) * f, pa[1] + (p[last * 3 + 1] - pa[1]) * f, pa[2] + (p[last * 3 + 2] - pa[2]) * f],
    };
  }

  /** The 4 x 4 matrix (column-major, as WebGL takes it) of p -> R(q)(p − origin) + position. */
  function poseMatrix(q, origin, position) {
    const [x, y, z, w] = q;
    const r00 = 1 - 2 * (y * y + z * z); const r01 = 2 * (x * y - z * w); const r02 = 2 * (x * z + y * w);
    const r10 = 2 * (x * y + z * w); const r11 = 1 - 2 * (x * x + z * z); const r12 = 2 * (y * z - x * w);
    const r20 = 2 * (x * z - y * w); const r21 = 2 * (y * z + x * w); const r22 = 1 - 2 * (x * x + y * y);
    const [ox, oy, oz] = origin;
    return new Float32Array([
      r00, r10, r20, 0, r01, r11, r21, 0, r02, r12, r22, 0,
      position[0] - (r00 * ox + r01 * oy + r02 * oz),
      position[1] - (r10 * ox + r11 * oy + r12 * oz),
      position[2] - (r20 * ox + r21 * oy + r22 * oz), 1]);
  }

  /** A part's matrix at a time (see partAt and poseMatrix). */
  function poseAt(part, times, t) {
    const at = partAt(part, times, t);
    return poseMatrix(at.q, part.origin, at.position);
  }

  /** A point moved by a pose matrix. */
  function applyPose(m, p) {
    return [m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12], m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
      m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14]];
  }

  /** The box the parts stay in over the whole run: each part reaches at most ``reach(part)`` mm from its
   *  centre of gravity. {min, max}, or null without parts. ``limit`` ({min, max}) cuts it off: a part
   *  that falls for ever must not stretch the view's depth range without end. */
  function motionExtent(parts, reach, limit) {
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    for (const part of parts) {
      const r = Math.max(0, reach(part) || 0);
      const p = part.positions;
      for (let i = 0; i + 2 < p.length; i += 3) {
        for (let k = 0; k < 3; k++) {
          if (p[i + k] - r < min[k]) min[k] = p[i + k] - r;
          if (p[i + k] + r > max[k]) max[k] = p[i + k] + r;
        }
      }
    }
    if (min[0] > max[0]) return null;
    if (limit) {
      for (let k = 0; k < 3; k++) {
        min[k] = clamp(min[k], limit.min[k], limit.max[k]);
        max[k] = clamp(max[k], limit.min[k], limit.max[k]);
      }
    }
    return { min, max };
  }

  // ------------------------------------------------------------------ playback
  /** The time after ``dt`` seconds of playing at ``speed``: {t, playing}. At the end it starts again
   *  (``loop``) or stops there. */
  function advance(t, dt, speed, start, end, loop) {
    const span = end - start;
    if (!(span > 0)) return { t: start, playing: false };
    let next = t + dt * speed;
    if (next < end) return { t: Math.max(start, next), playing: true };
    if (!loop) return { t: end, playing: false };
    next = start + ((next - start) % span);
    return { t: next, playing: true };
  }

  /** Events near each other on the bar share one tick: [{t_s, text, at (0 to 1), count}], where events
   *  closer than ``gap`` (a fraction of the bar) are one tick with their texts on separate lines. */
  function eventTicks(events, start, end, gap = 0.012) {
    const span = end - start;
    const ticks = [];
    const sorted = [...(events || [])].filter((e) => Number.isFinite(e.t_s)).sort((a, b) => a.t_s - b.t_s);
    for (const e of sorted) {
      const at = span > 0 ? clamp((e.t_s - start) / span, 0, 1) : 0;
      const line = `${formatTime(e.t_s, span)} s: ${e.text}`;
      const last = ticks[ticks.length - 1];
      if (last && at - last.at < gap) {
        last.count += 1;
        if (last.count <= 6) last.text += `\n${line}`;
        else if (last.count === 7) last.text += "\n…";
      } else {
        ticks.push({ t_s: e.t_s, at, text: line, count: 1 });
      }
    }
    return ticks;
  }

  // ------------------------------------------------------------------ numbers for people
  /** A time in seconds with the decimals a run of this length needs: 0.004 of 0.02 s, 1.25 of 10 s. */
  function formatTime(t, span) {
    const s = Math.abs(span) || Math.abs(t) || 1;
    const digits = s >= 100 ? 1 : s >= 1 ? 2 : s >= 0.1 ? 3 : s >= 0.01 ? 4 : 5;
    return (Math.abs(t) < 0.5 * 10 ** -digits ? 0 : t).toFixed(digits);
  }

  /** A value with about four significant figures, no trailing zeros: 1234567 -> 1.235e6, 0.25, −12.5. */
  function formatValue(v) {
    if (!Number.isFinite(v)) return "–";
    const a = Math.abs(v);
    if (a < 5e-10) return "0";
    if (a >= 1e6 || a < 1e-3) {
      const [m, e] = v.toExponential(3).split("e");
      return `${String(Number(m))}e${Number(e)}`;
    }
    return String(Number(v.toPrecision(4)));
  }

  // ------------------------------------------------------------------ chart scales
  /** Round numbers covering lo..hi: {lo, hi, step, ticks}. About ``count`` steps of 1, 2 or 5 times a power
   *  of ten; a flat series gets room around its value. */
  function niceScale(lo, hi, count = 4) {
    if (!Number.isFinite(lo) || !Number.isFinite(hi)) { lo = 0; hi = 1; }
    if (lo > hi) [lo, hi] = [hi, lo];
    if (hi - lo < 1e-12 * Math.max(1, Math.abs(lo), Math.abs(hi))) {
      const pad = Math.abs(lo) > 1e-12 ? Math.abs(lo) * 0.1 : 1;
      lo -= pad;
      hi += pad;
    }
    const raw = (hi - lo) / Math.max(1, count);
    const power = 10 ** Math.floor(Math.log10(raw));
    const unit = raw / power;
    const step = (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 5 ? 5 : 10) * power;
    const first = Math.floor(lo / step + 1e-9) * step;
    const last = Math.ceil(hi / step - 1e-9) * step;
    const ticks = [];
    const n = Math.round((last - first) / step);
    for (let i = 0; i <= n; i++) ticks.push(Number((first + i * step).toPrecision(12)));
    return { lo: ticks[0], hi: ticks[ticks.length - 1], step, ticks };
  }

  /** One vertical scale per unit for the series drawn together: [{unit, lo, hi, ticks, series: [names]}]
   *  in the order the units first appear. Series with the same unit share a scale, so they compare;
   *  different units each fill the chart's height. */
  function unitScales(series, count = 4) {
    const scales = [];
    for (const s of series) {
      let scale = scales.find((x) => x.unit === s.unit);
      if (!scale) {
        scale = { unit: s.unit, min: Infinity, max: -Infinity, series: [] };
        scales.push(scale);
      }
      scale.series.push(s.name);
      const lo = Number.isFinite(s.min) ? s.min : Math.min(...s.values);
      const hi = Number.isFinite(s.max) ? s.max : Math.max(...s.values);
      if (lo < scale.min) scale.min = lo;
      if (hi > scale.max) scale.max = hi;
    }
    return scales.map((x) => {
      const nice = niceScale(x.min, x.max, count);
      return { unit: x.unit, lo: nice.lo, hi: nice.hi, ticks: nice.ticks, series: x.series };
    });
  }

  /** A function taking a value in lo..hi to from..to (pixels). */
  function linear(lo, hi, from, to) {
    const span = hi - lo;
    return span ? (v) => from + ((v - lo) / span) * (to - from) : () => (from + to) / 2;
  }

  /** Which points of a series to draw into ``width`` pixels: every one while there are at most two per
   *  pixel, else per pixel column its first, lowest, highest and last, in order of time, so that a
   *  one-sample peak still shows. Returns indices. */
  function thin(times, values, width) {
    const n = Math.min(times.length, values.length);
    const columns = Math.max(1, Math.floor(width));
    const all = [];
    if (n <= columns * 2) {
      for (let i = 0; i < n; i++) all.push(i);
      return all;
    }
    const t0 = times[0];
    const span = times[n - 1] - t0 || 1;
    const out = [];
    let i = 0;
    while (i < n) {
      const column = Math.min(columns - 1, Math.floor(((times[i] - t0) / span) * columns));
      let j = i;
      let lo = i;
      let hi = i;
      while (j < n && Math.min(columns - 1, Math.floor(((times[j] - t0) / span) * columns)) === column) {
        if (values[j] < values[lo]) lo = j;
        if (values[j] > values[hi]) hi = j;
        j++;
      }
      for (const k of [...new Set([i, lo, hi, j - 1])].sort((a, b) => a - b)) out.push(k);
      i = j;
    }
    return out;
  }

  /** The "d" of an SVG path through the points of a series: x(time), y(value), one decimal. */
  function linePath(times, values, x, y, width) {
    const parts = [];
    for (const i of thin(times, values, width)) {
      if (!Number.isFinite(values[i])) continue;
      parts.push(`${parts.length ? "L" : "M"}${x(times[i]).toFixed(1)} ${y(values[i]).toFixed(1)}`);
    }
    return parts.join("");
  }

  /** The time under a horizontal pixel position in a chart whose plot goes from x0 to x1. */
  function timeAtPixel(px, x0, x1, start, end) {
    if (!(x1 > x0)) return start;
    return start + clamp((px - x0) / (x1 - x0), 0, 1) * (end - start);
  }

  /** The series a chart shows at first: those the run marks, else the first one; at most ``limit``. */
  function defaultSeries(series, limit = 4) {
    const marked = series.filter((s) => s.default).map((s) => s.name);
    const names = marked.length ? marked : series.slice(0, 1).map((s) => s.name);
    return names.slice(0, limit);
  }

  return {
    clamp, slerp, locate, valueAt, partAt, poseMatrix, poseAt, applyPose, motionExtent, advance, eventTicks,
    formatTime, formatValue, niceScale, unitScales, linear, thin, linePath, timeAtPixel, defaultSeries,
  };
});
