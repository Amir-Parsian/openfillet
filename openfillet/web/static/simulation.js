/* OpenFillet: simulation in the app.
 *
 * 1. A dynamics run (simulate_dynamics) played in the 3D view. The server keeps the last run of the open
 *    project (GET /api/projects/<id>/simulation, openfillet/tools/simulation_view.py); a timeline docked
 *    under the 3D view plays and scrubs it: the viewer shows the moving parts where the run had them
 *    (viewer.setPoses), the document is not touched, and closing the timeline puts everything back.
 * 2. A chart of the run's time series under the timeline: a few quantities at once, one scale per unit,
 *    a cursor that follows the timeline and can be dragged, and the whole run as a CSV download.
 * 3. The document's saved simulation studies in the sidebar (GET /api/projects/<id>/studies,
 *    openfillet/tools/studies.py): Show, Rerun, Rename, Delete and "Rerun stale" run the
 *    simulation_studies tool through POST /api/projects/<id>/command, like the ribbon's commands: no
 *    model or API key needed, and each is one version of the model that Undo takes back.
 *
 * The arithmetic (interpolation, scales, thinning) is in simmath.js. app.js calls init(host) once:
 *   host: {h, api, toast, projectId: () => id, viewer: () => viewer, busy: () => bool, changed(),
 *          showView(), section, toggle, what, body}
 */
"use strict";

(() => {
  const SM = window.CopilotSimMath;
  const SVG_NS = "http://www.w3.org/2000/svg";
  const SPEEDS = [1, 0.5, 0.25, 0.1];
  const MAX_SHOWN = 4; // quantities in the chart at once
  const SCRUB_STEPS = 1000;
  const CHART_HEIGHT = 136;
  const PREFS = "openfillet.simulation";
  const BUSY = "Wait until the copilot has finished";

  let host = null;
  const ui = {};
  const st = {
    // the run and its playback
    run: null, fetch: { pid: null, etag: null, loading: false, again: false },
    open: false, t: 0, playing: false, speed: 1, loop: false, frame: 0, last: 0,
    parts: [], extent: null, model: null, missing: 0, measuring: false,
    // the chart: [{name, slot}] of the series shown, the drawn scales
    chartOn: true, picked: [], plot: null, values: new Map(), width: 0, dragging: false,
    // the studies
    studies: [], list: { loading: false, again: false }, running: null, collapsed: false, renaming: null,
    changes: new Map(), // study id -> what its last rerun here changed
  };

  function svg(tag, attrs, ...children) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v);
    for (const c of children) if (c !== null && c !== undefined) node.append(c);
    return node;
  }

  const pid = () => (host ? host.projectId() : null);
  const viewer = () => (host ? host.viewer() : null);

  function loadPrefs() {
    try {
      const p = JSON.parse(localStorage.getItem(PREFS) || "{}") || {};
      if (SPEEDS.includes(p.speed)) st.speed = p.speed;
      st.loop = p.loop === true;
      st.chartOn = p.chart !== false;
      st.collapsed = p.collapsed === true;
    } catch (_) { /* private mode, or not JSON */ }
  }

  function savePrefs() {
    try {
      localStorage.setItem(PREFS, JSON.stringify({ speed: st.speed, loop: st.loop, chart: st.chartOn, collapsed: st.collapsed }));
    } catch (_) { /* private mode */ }
  }

  // ------------------------------------------------------------------ the run
  /** Ask for the project's dynamics run when it changed (304 otherwise); null when the assembly changed. */
  async function refreshRun() {
    const id = pid();
    const f = st.fetch;
    if (!id) return;
    if (f.loading) { f.again = true; return; }
    f.loading = true;
    try {
      const headers = {};
      if (f.etag && f.pid === id) headers["If-None-Match"] = f.etag;
      const res = await fetch(`/api/projects/${id}/simulation`, { headers, cache: "no-store" });
      if (pid() !== id || res.status === 304 || !res.ok) return;
      const data = await res.json();
      if (pid() !== id) return;
      f.pid = id;
      f.etag = res.headers.get("ETag");
      setRun(data.simulation || null);
    } catch (_) {
      // the playback is an extra: the model itself is shown either way
    } finally {
      f.loading = false;
      if (f.again) { f.again = false; refreshRun(); } else if (st.open) applyPoses(); // the model may have been loaded again
    }
  }

  function setRun(run) {
    const before = st.run;
    st.run = run;
    if (!run) {
      if (st.open) {
        host.toast("The playback was closed: the model changed after that run. Rerun it under Simulations in the sidebar.", "info", 7000);
      }
      closePlayback();
      return;
    }
    if (before && before.id === run.id) return;
    pause();
    st.t = run.start_s;
    st.model = null;
    const names = new Set(run.chart.series.map((s) => s.name));
    const kept = st.picked.filter((p) => names.has(p.name)); // the same quantities as in the run before, if it has them
    st.picked = kept.length ? kept : SM.defaultSeries(run.chart.series, MAX_SHOWN).map((name, slot) => ({ name, slot }));
    openPlayback(); // a new run shows its timeline
  }

  const start = () => (st.run ? st.run.start_s : 0);
  const end = () => (st.run ? st.run.start_s + st.run.duration_s : 0);

  /** Which of the run's parts the 3D view shows, and the box they stay in. */
  function prepare() {
    const v = viewer();
    if (!v || !st.run) return;
    if (st.model === v.data) return; // the same model as at the last look
    st.model = v.data;
    const shown = new Set(v.objects.map((o) => o.name));
    st.parts = st.run.motion.parts.map((part) => ({ part, names: (part.objects || []).filter((n) => shown.has(n)) }));
    st.missing = st.parts.filter((p) => !p.names.length).length;
    const names = new Map(st.parts.map((p) => [p.part, p.names]));
    const b = v.modelBounds;
    let limit = null;
    if (b) { // parts that fly off are cut off some model sizes away
      const far = 10 * Math.max(1e-3, Math.hypot(b.max[0] - b.min[0], b.max[1] - b.min[1], b.max[2] - b.min[2]));
      limit = { min: b.min.map((x) => x - far), max: b.max.map((x) => x + far) };
    }
    st.extent = SM.motionExtent(st.parts.filter((p) => p.names.length).map((p) => p.part),
      (part) => Math.max(0, ...names.get(part).map((n) => v.reachOf(n, part.origin))), limit);
    renderNote();
  }

  /** Show the parts where the run had them at the timeline's time. */
  function applyPoses() {
    const v = viewer();
    if (!v || !st.run || !st.open) return;
    prepare();
    const poses = new Map();
    for (const { part, names } of st.parts) {
      if (!names.length) continue;
      const m = SM.poseAt(part, st.run.motion.times, st.t);
      for (const n of names) poses.set(n, m);
    }
    v.setPoses(poses, st.extent);
    v.render();
  }

  // ------------------------------------------------------------------ playing
  function tick(now) {
    st.frame = 0;
    if (!st.playing || !st.open || !st.run) return;
    const dt = Math.min(0.25, Math.max(0, (now - st.last) / 1000)); // a tab that was hidden goes on where it was
    st.last = now;
    const next = SM.advance(st.t, dt, st.speed, start(), end(), st.loop);
    st.t = next.t;
    st.playing = next.playing;
    showTime();
    if (st.playing) st.frame = requestAnimationFrame(tick); else renderBar();
  }

  function play() {
    if (!st.run || !st.open || st.playing) return;
    if (st.t >= end() - 1e-9) st.t = start(); // at the end: from the start again
    st.playing = true;
    st.last = performance.now();
    if (!st.frame) st.frame = requestAnimationFrame(tick);
    renderBar();
    showTime();
  }

  function pause() {
    if (!st.playing) return;
    st.playing = false;
    if (st.frame) cancelAnimationFrame(st.frame);
    st.frame = 0;
    renderBar();
  }

  function toggle() { if (st.playing) pause(); else play(); }

  /** Go to a time (the scrubber, an event's tick, the chart's cursor): playing stops there. */
  function seek(t) {
    if (!st.run) return;
    pause();
    st.t = SM.clamp(t, start(), end());
    showTime();
  }

  function setSpeed(speed) {
    st.speed = SPEEDS.includes(speed) ? speed : 1;
    ui.speed.value = String(st.speed);
    savePrefs();
  }

  function setLoop(on) {
    st.loop = !!on;
    ui.loop.setAttribute("aria-pressed", String(st.loop));
    savePrefs();
  }

  /** Open the timeline of the run there is. False when there is none. */
  function openPlayback() {
    if (!st.run) return false;
    const v = viewer();
    if (v && v.interaction) v.interaction.escape(); // hands-on mode moves the parts too: one of the two at a time
    st.open = true;
    ui.dock.hidden = false;
    ui.dock.parentElement.classList.add("sim-open");
    host.showView();
    renderBar();
    renderTicks();
    renderChart();
    showTime();
    renderStudies();
    return true;
  }

  /** Close the timeline: every part goes back to where the model has it. */
  function closePlayback() {
    pause();
    const was = st.open;
    st.open = false;
    if (ui.dock) {
      ui.dock.hidden = true;
      ui.dock.parentElement.classList.remove("sim-open");
    }
    const v = viewer();
    if (v && was) {
      v.setPoses(null);
      v.render();
    }
    renderStudies();
  }

  // ------------------------------------------------------------------ the timeline
  function buildDock() {
    const h = host.h;
    ui.play = h("button", { type: "button", id: "sim-play", class: "vbtn sim-play", onclick: toggle });
    ui.scrub = h("input", { type: "range", id: "sim-scrub", class: "sim-scrub", min: "0", max: String(SCRUB_STEPS), step: "1",
      value: "0", "aria-label": "Time in the run", title: "Drag to move through the run (Space: play or pause)" });
    ui.scrub.addEventListener("input", () => {
      seek(start() + (Number(ui.scrub.value) / SCRUB_STEPS) * (end() - start()));
    });
    ui.ticks = h("div", { class: "sim-ticks" });
    ui.time = h("output", { id: "sim-time", class: "sim-time", for: "sim-scrub" });
    ui.speed = h("select", { id: "sim-speed", class: "sim-speed", "aria-label": "Playback speed", title: "Playback speed",
      onchange: () => setSpeed(Number(ui.speed.value)) }, ...SPEEDS.map((s) => h("option", { value: String(s), text: `${s}×` })));
    ui.loop = h("button", { type: "button", id: "sim-loop", class: "vbtn", "aria-pressed": "false",
      title: "Start again at the end", text: "Loop", onclick: () => setLoop(!st.loop) });
    ui.chartBtn = h("button", { type: "button", id: "sim-chart-btn", class: "vbtn", "aria-pressed": "true", "aria-controls": "sim-chart",
      title: "Show or hide the chart of the run", text: "Chart",
      onclick: () => { st.chartOn = !st.chartOn; savePrefs(); renderChart(); } });
    ui.close = h("button", { type: "button", id: "sim-close", class: "vbtn", "aria-label": "Close the playback",
      title: "Close: the parts go back to where the model has them", text: "✕", onclick: () => closePlayback() });
    ui.title = h("p", { id: "sim-title", class: "sim-title muted small" });
    ui.legend = h("ul", { id: "sim-legend", class: "sim-legend", "aria-label": "Quantities in the chart" });
    ui.add = h("select", { id: "sim-add", class: "sim-add", "aria-label": "Add a quantity to the chart",
      onchange: () => { const name = ui.add.value; ui.add.value = ""; if (name) addSeries(name); } });
    ui.csv = h("a", { id: "sim-csv", class: "vbtn sim-csv", download: true, text: "Download CSV",
      title: "Every sample of every quantity of this run" });
    ui.plot = svg("svg", { id: "sim-plot", class: "sim-plot", role: "img", height: CHART_HEIGHT });
    ui.note = h("p", { id: "sim-note", class: "sim-note muted small", role: "status" });
    ui.chart = h("div", { id: "sim-chart", class: "sim-chart" },
      h("div", { class: "sim-chart-head" }, ui.legend, ui.add, ui.csv), ui.plot);
    ui.dock = h("section", { id: "sim-dock", class: "sim-dock", "aria-label": "Playback of the dynamics run", hidden: true },
      h("div", { class: "sim-bar", role: "group", "aria-label": "Playback" },
        ui.play, h("div", { class: "sim-track" }, ui.scrub, ui.ticks), ui.time, ui.speed, ui.loop, ui.chartBtn, ui.close),
      ui.title, ui.chart, ui.note);

    // Space plays and pauses while the timeline has the focus (never from the message box, which is
    // not in here); buttons, the speed list and links keep the key for themselves
    ui.dock.addEventListener("keydown", (e) => {
      if (e.key !== " " || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.target.closest("button, select, a, textarea")) return;
      e.preventDefault();
      toggle();
    });

    // the chart's cursor is dragged to move through the run
    const at = (e) => {
      const p = st.plot;
      if (!p) return;
      const box = ui.plot.getBoundingClientRect();
      const px = (e.clientX - box.left) * (box.width > 0 ? p.width / box.width : 1);
      seek(SM.timeAtPixel(px, p.x0, p.x1, start(), end()));
    };
    ui.plot.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || !st.plot) return;
      st.dragging = true;
      try { ui.plot.setPointerCapture(e.pointerId); } catch (_) { /* a synthetic event */ }
      at(e);
      e.preventDefault();
    });
    ui.plot.addEventListener("pointermove", (e) => { if (st.dragging) at(e); });
    const drop = () => { st.dragging = false; };
    ui.plot.addEventListener("pointerup", drop);
    ui.plot.addEventListener("pointercancel", drop);

    const pane = document.getElementById("viewer-pane");
    const view = document.getElementById("viewer");
    if (view) view.after(ui.dock); else (pane || document.body).append(ui.dock);
    if (window.ResizeObserver) {
      new ResizeObserver(() => {
        const w = Math.round(ui.chart.clientWidth);
        if (w && w !== st.width && st.open && st.chartOn && st.run) { drawPlot(); moveCursor(); }
      }).observe(ui.chart);
    }
    ui.speed.value = String(st.speed);
    ui.loop.setAttribute("aria-pressed", String(st.loop));
  }

  function renderBar() {
    if (!st.run) return;
    const run = st.run;
    ui.play.textContent = st.playing ? "❚❚" : "▶";
    ui.play.setAttribute("aria-label", st.playing ? "Pause" : "Play");
    ui.play.title = st.playing ? "Pause (Space)" : "Play the run in the 3D view (Space)";
    const span = SM.formatTime(run.duration_s, run.duration_s);
    let text = `Dynamics run of ${run.label || run.assembly || "the assembly"}: ${span} s, ${run.samples} steps`;
    if (run.stopped) text += ` (${run.stopped})`;
    ui.title.textContent = text;
    ui.title.title = text;
  }

  function renderTicks() {
    if (!st.run) return;
    ui.ticks.textContent = "";
    for (const tick of SM.eventTicks(st.run.events, start(), end())) {
      const b = host.h("button", { type: "button", class: "sim-tick", tabindex: "-1", title: tick.text, "aria-label": tick.text,
        "data-t": String(tick.t_s), onclick: () => seek(tick.t_s) });
      // over the scrubber's track, whose thumb is about 16 pixels wide
      b.style.left = `calc(8px + ${tick.at.toFixed(5)} * (100% - 16px))`;
      ui.ticks.append(b);
    }
  }

  /** The time changed: the scrubber, the read-out, the parts in the 3D view and the chart's cursor follow. */
  function showTime() {
    if (!st.run) return;
    const span = end() - start();
    const frac = span > 0 ? (st.t - start()) / span : 0;
    ui.scrub.value = String(Math.round(frac * SCRUB_STEPS));
    const now = SM.formatTime(st.t, span);
    const total = SM.formatTime(end(), span);
    ui.time.textContent = `${now} / ${total} s`;
    ui.scrub.setAttribute("aria-valuetext", `${now} of ${total} seconds`);
    applyPoses();
    moveCursor();
  }

  function renderNote() {
    if (!ui.note || !st.run) return;
    const notes = [];
    if (st.measuring) notes.push("Measuring shows the model where the document has it: stop measuring to see the motion.");
    if (st.missing) {
      notes.push(`${st.missing} moving part${st.missing === 1 ? " is" : "s are"} not in the 3D view (hidden in the model, or without a shape).`);
    }
    if (st.run.motion.left_out) notes.push(`${st.run.motion.left_out} more parts move in the run than are played here.`);
    if (st.run.chart.left_out) notes.push(`${st.run.chart.left_out} more quantities are in the CSV.`);
    ui.note.textContent = notes.join(" ");
    ui.note.hidden = !notes.length;
  }

  // ------------------------------------------------------------------ the chart
  const seriesOf = (name) => (st.run ? st.run.chart.series.find((s) => s.name === name) : null);

  function addSeries(name) {
    if (!seriesOf(name) || st.picked.some((p) => p.name === name) || st.picked.length >= MAX_SHOWN) return;
    const used = new Set(st.picked.map((p) => p.slot));
    let slot = 0;
    while (used.has(slot)) slot += 1;
    st.picked.push({ name, slot });
    renderChart();
  }

  function removeSeries(name) {
    st.picked = st.picked.filter((p) => p.name !== name);
    renderChart();
    ui.add.focus({ preventScroll: true });
  }

  function renderChart() {
    if (!st.run || !ui.chart) return;
    const h = host.h;
    const run = st.run;
    ui.chartBtn.setAttribute("aria-pressed", String(st.chartOn));
    ui.chart.hidden = !st.chartOn;
    renderNote();
    if (!st.chartOn) { st.plot = null; return; }
    st.picked = st.picked.filter((p) => seriesOf(p.name));

    // the legend: what is drawn, with its value at the cursor
    ui.legend.textContent = "";
    st.values = new Map();
    for (const p of st.picked) {
      const s = seriesOf(p.name);
      const value = h("span", { class: "sim-value" });
      st.values.set(s.name, value);
      ui.legend.append(h("li", { class: `sim-key sim-c${p.slot}`, "data-name": s.name, title: `${s.label}${s.unit ? ` (${s.unit})` : ""}` },
        h("span", { class: "sim-swatch", "aria-hidden": "true" }),
        h("span", { class: "sim-label", text: s.label }),
        value,
        h("button", { type: "button", class: "sim-remove", "aria-label": `Remove ${s.label} from the chart`, title: "Remove from the chart",
          text: "✕", onclick: () => removeSeries(s.name) })));
    }

    // what else the run has, in its groups
    ui.add.textContent = "";
    const full = st.picked.length >= MAX_SHOWN;
    ui.add.append(h("option", { value: "", text: full ? `At most ${MAX_SHOWN} at once` : "Add a quantity…" }));
    const groups = new Map();
    for (const s of run.chart.series) {
      if (st.picked.some((p) => p.name === s.name)) continue;
      if (!groups.has(s.group)) groups.set(s.group, h("optgroup", { label: s.group }));
      groups.get(s.group).append(h("option", { value: s.name, text: s.unit ? `${s.label} (${s.unit})` : s.label }));
    }
    for (const g of groups.values()) ui.add.append(g);
    ui.add.disabled = full || !groups.size;
    ui.add.title = full ? `Remove one first: the chart shows at most ${MAX_SHOWN} quantities at once` : "Add a quantity to the chart";
    ui.add.value = "";

    ui.csv.hidden = !run.csv;
    if (run.csv) ui.csv.href = `/api/projects/${pid()}/simulation.csv`;
    drawPlot();
    moveCursor();
  }

  function drawPlot() {
    const run = st.run;
    const plot = ui.plot;
    plot.textContent = "";
    const width = Math.max(180, Math.round(ui.chart.clientWidth) || 320);
    st.width = Math.round(ui.chart.clientWidth);
    plot.setAttribute("width", width);
    plot.setAttribute("viewBox", `0 0 ${width} ${CHART_HEIGHT}`);
    const shown = st.picked.map((p) => ({ slot: p.slot, s: seriesOf(p.name) }));
    const scales = SM.unitScales(shown.map((x) => x.s), 3);
    const x0 = 46;
    const x1 = width - (scales.length > 1 ? 46 : 10);
    const y0 = CHART_HEIGHT - 18;
    const y1 = 16;
    const x = SM.linear(start(), end(), x0, x1);
    st.plot = { x0, x1, y0, y1, x, width, lines: [] };
    plot.setAttribute("aria-label", shown.length
      ? `Chart over the run's time of ${shown.map((v) => v.s.label).join(", ")}` : "Chart of the run: no quantity chosen");

    // time axis
    const narrow = x1 - x0 < 260;
    const moments = SM.niceScale(start(), end(), narrow ? 3 : 6).ticks.filter((t) => t >= start() - 1e-9 && t <= end() + 1e-9);
    moments.forEach((t, i) => {
      plot.append(svg("line", { class: "sim-grid", x1: x(t).toFixed(1), x2: x(t).toFixed(1), y1, y2: y0 }));
      plot.append(svg("text", { class: "sim-axis", x: x(t).toFixed(1), y: y0 + 13, "text-anchor": "middle" },
        document.createTextNode(i === moments.length - 1 ? `${t} s` : String(t))));
    });
    for (const e of run.events || []) {
      if (!(e.t_s >= start() && e.t_s <= end())) continue;
      plot.append(svg("line", { class: "sim-event", x1: x(e.t_s).toFixed(1), x2: x(e.t_s).toFixed(1), y1, y2: y0 }));
    }
    plot.append(svg("rect", { class: "sim-frame", x: x0, y: y1, width: Math.max(0, x1 - x0), height: y0 - y1 }));

    // one scale per unit: the first on the left, the second on the right, further ones fill the height unlabelled
    scales.forEach((scale, k) => {
      const y = SM.linear(scale.lo, scale.hi, y0, y1);
      const own = shown.filter((v) => v.s.unit === scale.unit);
      const colour = own.length === 1 ? ` sim-c${own[0].slot}` : "";
      if (k < 2) {
        const left = k === 0;
        for (const v of scale.ticks) {
          if (left) plot.append(svg("line", { class: "sim-grid", x1: x0, x2: x1, y1: y(v).toFixed(1), y2: y(v).toFixed(1) }));
          plot.append(svg("text", { class: `sim-axis${colour}`, x: left ? x0 - 5 : x1 + 5, y: (y(v) + 3.5).toFixed(1),
            "text-anchor": left ? "end" : "start" }, document.createTextNode(SM.formatValue(v))));
        }
        plot.append(svg("text", { class: `sim-axis sim-unit${colour}`, x: left ? x0 : x1, y: 10, "text-anchor": left ? "start" : "end" },
          document.createTextNode(scale.unit || "value")));
      }
      for (const v of own) {
        plot.append(svg("path", { class: `sim-line sim-c${v.slot}`, "data-name": v.s.name,
          d: SM.linePath(run.chart.times, v.s.values, x, y, x1 - x0) }));
        const dot = svg("circle", { class: `sim-dot sim-c${v.slot}`, r: 3 });
        st.plot.lines.push({ s: v.s, y, dot });
      }
    });
    if (scales.length > 2) {
      const rest = scales.slice(2).map((s) => s.unit || "value").join(", ");
      plot.append(svg("text", { class: "sim-axis", x: (x0 + x1) / 2, y: 10, "text-anchor": "middle" },
        document.createTextNode(`${rest}: scaled to fit`)));
    }
    if (!shown.length) {
      plot.append(svg("text", { class: "sim-axis", x: (x0 + x1) / 2, y: (y0 + y1) / 2, "text-anchor": "middle" },
        document.createTextNode("Add a quantity to chart it")));
    }
    st.plot.cursor = svg("line", { class: "sim-cursor", y1, y2: y0 });
    plot.append(st.plot.cursor);
    for (const line of st.plot.lines) plot.append(line.dot);
  }

  /** The cursor line, the dots on the lines and the values in the legend at the timeline's time. */
  function moveCursor() {
    const p = st.plot;
    if (!p || !st.run || !st.chartOn) return;
    const px = p.x(st.t).toFixed(1);
    p.cursor.setAttribute("x1", px);
    p.cursor.setAttribute("x2", px);
    for (const line of p.lines) {
      const value = SM.valueAt(st.run.chart.times, line.s.values, st.t);
      line.dot.setAttribute("cx", px);
      line.dot.setAttribute("cy", line.y(value).toFixed(1));
      const shown = st.values.get(line.s.name);
      if (shown) shown.textContent = `${SM.formatValue(value)}${line.s.unit ? ` ${line.s.unit}` : ""}`;
    }
  }

  // ------------------------------------------------------------------ the studies
  async function refreshStudies() {
    const id = pid();
    const f = st.list;
    if (!id) return;
    if (f.loading) { f.again = true; return; }
    f.loading = true;
    try {
      const data = await host.api("GET", `/api/projects/${id}/studies`);
      if (pid() !== id) return;
      st.studies = Array.isArray(data.studies) ? data.studies : [];
      renderStudies();
    } catch (_) {
      // the list is an extra; it is asked for again with the next change
    } finally {
      f.loading = false;
      if (f.again) { f.again = false; refreshStudies(); }
    }
  }

  /** Run the simulation_studies tool as a command; the answer carries the list as it is afterwards. */
  async function command(args) {
    const id = pid();
    const res = await host.api("POST", `/api/projects/${id}/command`, { tool: "simulation_studies", args });
    if (pid() !== id) return null;
    if (res.result && Array.isArray(res.result.studies)) st.studies = res.result.studies;
    if (res.changed) host.changed(); // the model's versions, the 3D view, this list
    return res.result;
  }

  const blocked = () => (host.busy() ? BUSY : st.running ? "Another simulation is running" : "");

  /** Rerun one study (its id), the stale ones ("stale") or all ("all"). */
  async function rerun(ref, label) {
    if (blocked()) { host.toast(blocked(), "info"); return false; }
    st.running = ref;
    renderStudies();
    try {
      const result = await command({ action: "rerun", study: ref });
      if (!result) return false;
      for (const r of result.reran || []) st.changes.set(r.id, r.changes || "");
      host.toast(result.summary, (result.failed || []).length ? "info" : "ok", 9000);
      return true;
    } catch (err) {
      host.toast(`Could not rerun ${label}: ${err.message}`, "error", 9000);
      return false;
    } finally {
      st.running = null;
      renderStudies();
    }
  }

  /** Bring a study's result back into the 3D view: the colours on its part, or the timeline of its run.
   *  The app keeps only the last result of each kind while the project is open; when this study's is
   *  gone it is run again, and says so. */
  async function show(study) {
    const v = viewer();
    host.showView();
    if (study.view === "playback" && st.run) {
      openPlayback();
      return;
    }
    if (study.view === "results" && v && v.result) {
      showResult(study.target);
      return;
    }
    host.toast(`The result of ${study.name} is not kept any more: running it again…`, "info", 6000);
    const ok = await rerun(study.id, study.name);
    // a new dynamics run opens its timeline when it arrives; a new result colours its part
    if (ok && study.tool !== "simulate_dynamics") showResult(study.target);
  }

  function showResult(target) {
    const v = viewer();
    if (!v) return;
    v.setResultsShown(true);
    if (target && v.list().some((o) => o.name === target && !o.visible)) v.setVisible(target, true);
  }

  async function rename(study, name) {
    const text = name.trim().replace(/\s+/g, " ");
    st.renaming = null;
    if (!text || text === study.name) { renderStudies(); return; }
    if (blocked()) { host.toast(blocked(), "info"); renderStudies(); return; }
    try {
      await command({ action: "rename", study: study.id, name: text });
    } catch (err) {
      host.toast(`Could not rename ${study.name}: ${err.message}`, "error", 8000);
    } finally {
      renderStudies();
    }
  }

  async function remove(study) {
    if (blocked()) { host.toast(blocked(), "info"); return; }
    if (!confirm(`Delete the study “${study.name}”? The model is not touched, and Undo brings the study back.`)) return;
    try {
      await command({ action: "delete", study: study.id });
      st.changes.delete(study.id);
    } catch (err) {
      host.toast(`Could not delete ${study.name}: ${err.message}`, "error", 8000);
    } finally {
      renderStudies();
    }
  }

  function setCollapsed(collapsed) {
    st.collapsed = !!collapsed;
    savePrefs();
    renderStudies();
  }

  function renderStudies() {
    if (!host || !host.section) return;
    const h = host.h;
    const body = host.body;
    const studies = st.studies;
    host.section.hidden = !studies.length;
    if (!studies.length) { body.textContent = ""; return; }
    const stale = studies.filter((s) => s.stale && !s.missing).length;
    host.section.classList.toggle("collapsed", st.collapsed);
    host.toggle.setAttribute("aria-expanded", String(!st.collapsed));
    host.toggle.title = st.collapsed ? "Show the simulations" : "Hide the simulations";
    host.what.textContent = `${studies.length}${stale ? ` · ${stale} stale` : ""}`;
    body.hidden = st.collapsed;
    if (st.collapsed) { body.textContent = ""; return; }

    // keep the keyboard focus on the same button of the same study across the redraw
    const focused = body.contains(document.activeElement) ? document.activeElement : null;
    const focusKey = focused && !focused.matches("input") ? [focused.closest("[data-id]") ? focused.closest("[data-id]").dataset.id : "", focused.dataset.act || ""] : null;
    const scroll = body.scrollTop;
    const why = blocked();
    body.textContent = "";

    if (stale) {
      const running = st.running === "stale";
      body.append(h("div", { class: "studies-actions" },
        h("button", { type: "button", id: "studies-rerun-stale", class: "btn rp-small", "data-act": "rerun-stale", disabled: !!why,
          title: why || "Run every study whose model changed again, with its stored setup",
          text: running ? "Rerunning…" : `Rerun stale (${stale})`, onclick: () => rerun("stale", "the stale studies") })));
    }
    const list = h("ul", { class: "studies-list" });
    for (const s of studies) {
      const running = st.running === s.id || (st.running === "stale" && s.stale && !s.missing) || st.running === "all";
      const shown = (s.view === "playback" && st.open && st.run && st.run.study === s.id) ? "playing" : "";
      const act = (name, text, title, run, off) => h("button", { type: "button", class: "vbtn study-act", "data-act": name,
        disabled: !!(why || off), title: why || off || title, text, onclick: run });
      let nameEl;
      if (st.renaming === s.id) {
        nameEl = h("input", { class: "study-rename", type: "text", value: s.name, maxlength: "80", "aria-label": `New name for ${s.name}` });
        let done = false;
        const finish = (save) => { if (done) return; done = true; if (save) rename(s, nameEl.value); else { st.renaming = null; renderStudies(); } };
        nameEl.addEventListener("keydown", (e) => {
          if (e.key === "Enter") { e.preventDefault(); finish(true); }
          if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(false); }
        });
        nameEl.addEventListener("blur", () => finish(true));
      } else {
        nameEl = h("span", { class: "study-name", text: s.name, title: `${s.tool} of ${s.target_label || s.target || "the model"}` });
      }
      const changes = st.changes.get(s.id);
      const item = h("li", { class: `study${s.stale ? " stale" : ""}${running ? " running" : ""}`, "data-id": s.id },
        h("div", { class: "study-head" }, nameEl,
          running ? h("span", { class: "study-badge running", text: "running…" })
            : s.missing ? h("span", { class: "study-badge stale", title: s.note || "", text: "part gone" })
              : s.stale ? h("span", { class: "study-badge stale", title: s.note || "", text: "stale" })
                : shown ? h("span", { class: "study-badge", text: shown }) : null),
        h("p", { class: "study-summary", text: s.summary, title: s.summary }),
        changes ? h("p", { class: "study-changes", text: `Last rerun: ${changes}`, title: changes }) : null,
        s.replaced_by ? h("p", { class: "study-note muted small", text: s.note || "" }) : null,
        h("p", { class: "study-meta muted small", text: `${s.age || ""}${s.runs > 1 ? ` · run ${s.runs} times` : ""}`, title: s.ran_at || "" }),
        h("div", { class: "study-buttons" },
          s.no_view ? null  // a result of numbers and a picture: nothing to bring back into the 3D view
            : act("show", "Show", s.tool === "simulate_dynamics" ? "Play this run in the 3D view" : "Show this result on the part in the 3D view",
              () => show(s), s.missing ? "Its part is not in the model any more" : ""),
          act("rerun", "Rerun", "Run it again with its stored setup and compare the numbers", () => rerun(s.id, s.name),
            s.missing ? "Its part is not in the model any more" : ""),
          act("rename", "Rename", "Give the study another name", () => { st.renaming = s.id; renderStudies(); }),
          act("delete", "Delete", "Remove the study from the list (the model is not touched)", () => remove(s))));
      list.append(item);
    }
    body.append(list);
    body.scrollTop = scroll;
    const input = body.querySelector(".study-rename");
    if (input) { input.focus({ preventScroll: true }); input.select(); }
    else if (focusKey) {
      const sel = focusKey[0] ? `[data-id="${CSS.escape(focusKey[0])}"] [data-act="${focusKey[1]}"]` : `[data-act="${focusKey[1]}"]`;
      const again = focusKey[1] ? body.querySelector(sel) : null;
      if (again && !again.disabled) again.focus({ preventScroll: true });
    }
  }

  // ------------------------------------------------------------------ for app.js
  function init(h_) {
    host = h_;
    loadPrefs();
    buildDock();
    if (host.toggle) host.toggle.addEventListener("click", () => setCollapsed(!st.collapsed));
    renderStudies();
  }

  /** Another project, or none: nothing of the one before stays. */
  function reset() {
    pause();
    const was = st.open;
    Object.assign(st.fetch, { pid: null, etag: null, again: false });
    Object.assign(st, { run: null, open: false, t: 0, parts: [], extent: null, model: null, missing: 0, plot: null,
      studies: [], running: null, renaming: null, picked: [] });
    st.changes.clear();
    if (ui.dock) {
      ui.dock.hidden = true;
      ui.dock.parentElement.classList.remove("sim-open");
    }
    const v = viewer();
    if (v && was) { // only what the playback moved: hands-on mode looks after its own
      v.setPoses(null);
      v.render();
    }
    renderStudies();
  }

  /** The model may have changed (a tool ran, a command, undo): the run and the list follow. */
  function refresh() {
    refreshRun();
    refreshStudies();
  }

  /** The copilot started or finished: the panel's buttons follow. */
  function busyChanged() { renderStudies(); }

  /** The 3D view's tools changed: measuring shows the model where the document has it, and hands-on mode
   *  moves the parts itself, so the timeline closes when it starts. */
  function toolsChanged(tools) {
    if (tools && tools.handsOn && st.open) closePlayback();
    const on = !!(tools && tools.measure);
    if (on === st.measuring) return;
    st.measuring = on;
    if (on) pause();
    renderNote();
  }

  /** Commands for the search (Ctrl+K): [{id, title, run, detail, keywords, disabled}]. */
  function commands() {
    const none = st.run ? "" : "There is no dynamics run to play: simulate the assembly first";
    const out = [];
    out.push({ id: "sim-play", title: st.playing ? "Pause the playback" : "Play the dynamics run", disabled: none,
      detail: "3D view: the parts move as in the last simulation; the model does not change",
      keywords: ["simulation", "dynamics", "playback", "animation", "timeline", "motion", "replay", "run"],
      run: () => { if (st.playing) pause(); else { openPlayback(); play(); } } });
    out.push({ id: "sim-chart", title: "Chart of the dynamics run", disabled: none,
      detail: "Joint positions, speeds, forces, torque, power and energy over time, under the 3D view",
      keywords: ["chart", "plot", "graph", "curve", "time series", "simulation", "torque", "energy"],
      run: () => { st.chartOn = true; savePrefs(); openPlayback(); } });
    out.push({ id: "sim-csv", title: "Download the dynamics run as CSV", disabled: none || (st.run.csv ? "" : "This run is too long to download here"),
      detail: "Every sample of every quantity", keywords: ["csv", "export", "data", "spreadsheet", "simulation", "download"],
      run: () => { openPlayback(); st.chartOn = true; renderChart(); ui.csv.click(); } });
    if (st.open) {
      out.push({ id: "sim-close", title: "Close the playback", detail: "The parts go back to where the model has them",
        keywords: ["simulation", "timeline", "stop", "hide", "reset"], run: () => closePlayback() });
    }
    const stale = st.studies.filter((s) => s.stale && !s.missing).length;
    out.push({ id: "studies", title: "Simulations: the saved studies", disabled: st.studies.length ? "" : "No simulation has been run in this project yet",
      detail: "Sidebar: every stress analysis and dynamics run, to show, rerun, rename or delete",
      keywords: ["simulation", "studies", "analysis", "stress", "dynamics", "results", "panel", "sidebar", "fea"],
      run: () => {
        if (window.CopilotLayout && window.CopilotLayout.sidebarCollapsed()) window.CopilotLayout.setSidebarCollapsed(false);
        setCollapsed(false);
        host.section.scrollIntoView({ block: "nearest" });
        host.toggle.focus({ preventScroll: true });
      } });
    out.push({ id: "studies-rerun-stale", title: "Rerun the stale simulations",
      disabled: blocked() || (stale ? "" : "No simulation study is stale"),
      detail: "Run every study whose model changed again and compare the numbers",
      keywords: ["simulation", "studies", "rerun", "stale", "update", "analysis", "again", "refresh"],
      run: () => rerun("stale", "the stale studies") });
    return out;
  }

  /** What the panel holds, for tests and the browser console. */
  function state() {
    return { run: st.run ? st.run.id : null, open: st.open, t: st.t, playing: st.playing, speed: st.speed, loop: st.loop,
      chart: st.chartOn, picked: st.picked.map((p) => p.name), studies: st.studies, running: st.running,
      plot: st.plot ? { x0: st.plot.x0, x1: st.plot.x1, width: st.plot.width } : null };
  }

  window.CopilotSimulation = {
    init, reset, refresh, busyChanged, toolsChanged, commands, state,
    open: openPlayback, close: closePlayback, play, pause, seek, setSpeed, setLoop, rerun, show,
  };
})();
