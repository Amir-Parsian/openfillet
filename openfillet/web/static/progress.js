/* What FreeCAD is doing for the project, while it takes longer than a moment: a line at the foot of the 3D
 * view ("Computing Pad003 · 12 of 25", "Updating the 3D view") with Stop where it can be stopped. It asks
 * GET /progress, and only while app.js waits for something (watch). See openfillet/tools/recompute.py. */
"use strict";

window.CopilotProgress = (() => {
  const SHOW_AFTER = 500; // ms; most changes are done by then
  const ASK_EVERY = 400;
  let host = null;
  let waiting = 0;
  let timer = 0;
  let line = null;
  let text = null;
  let button = null;
  let stopping = false;

  /** ``options``: {h, root (the 3D view's pane), projectId(), stop()}. */
  function init(options) {
    host = options;
    text = host.h("span", { class: "progress-text" });
    button = host.h("button", { type: "button", class: "btn small-btn", text: "Stop" });
    button.addEventListener("click", () => {
      stopping = true;
      button.disabled = true;
      text.textContent = "Stopping after this step…";
      host.stop();
    });
    line = host.h("div", { class: "progress-line", role: "status" }, text, button);
    line.hidden = true;
    host.root.append(line);
  }

  function describe(p) {
    if (p.stopping) return "Stopping after this step…";
    const what = p.feature ? `Computing ${p.feature}` : p.what;
    const count = p.total > 1 ? ` · ${Math.min(p.done + 1, p.total)} of ${p.total}` : "";
    const time = p.seconds >= 5 ? ` · ${Math.round(p.seconds)} s` : "";
    return what + count + time;
  }

  async function ask() {
    const pid = host.projectId();
    let p = null;
    try {
      const res = await fetch(`/api/projects/${pid}/progress`, { cache: "no-store" });
      if (res.ok) p = await res.json();
    } catch (_) { /* the next one may be answered */ }
    if (!waiting) return;
    if (p && p.running && p.what && pid === host.projectId()) {
      text.textContent = describe(p);
      button.hidden = !p.can_stop;
      button.disabled = stopping || p.stopping;
      line.hidden = false;
    }
    timer = setTimeout(ask, ASK_EVERY);
  }

  /** Something that may take a while was asked for; call the function this returns when it is done. */
  function watch() {
    if (!host) return () => {};
    waiting += 1;
    if (waiting === 1) timer = setTimeout(ask, SHOW_AFTER);
    let over = false;
    return () => {
      if (over) return;
      over = true;
      waiting -= 1;
      if (waiting) return;
      clearTimeout(timer);
      stopping = false;
      line.hidden = true;
    };
  }

  return { init, watch };
})();
