/* OpenFillet: projects, CAD files, chat with the copilot, the 3D view and model downloads.
 * The same page is the desktop app's interface (info.desktop) and the web app. */
"use strict";

(() => {
  const $ = (sel) => document.querySelector(sel);

  function h(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children) if (c !== null && c !== undefined) node.append(c);
    return node;
  }

  const state = {
    info: { formats: [], upload_extensions: [], max_upload_bytes: 0, desktop: false },
    engine: { lost: false, quitting: false, timer: 0 },
    // Stop: the turn's agent loop has ended (turn_end), and the timer that ends a stuck engine
    stopping: { ended: false, timer: 0, restarting: false },
    profiles: { default: "", profiles: [] },
    projects: [],
    project: null,
    rename: null,  // the project being renamed in the list: {id, input, moving}
    busy: false,
    es: null,
    // what the chat shows: the project it shows (or is switching to) and a count bumped on every switch
    // or reload, so that the answers to requests made for an earlier one are not shown in this one
    chat: { pid: null, gen: 0 },
    entries: [],
    dirty: new Set(),
    uploads: [],
    usageText: "",
    viewer: null,
    handsOn: null,  // hands-on mode (handson.js): pick the parts up in the 3D view
    mesh: { pid: null, etag: null, loading: false, again: null, timer: 0, fit: false },
    results: { pid: null, etag: null, loading: false, again: false },
    // the design tree of the open project; ``toggled``: per project, nodes opened or closed by hand
    tree: { pid: null, etag: null, data: null, error: "", loading: false, again: false, toggled: new Map(), hidden: false },
    // the Properties panel: what was picked last (``key``), its properties, and which sections are folded
    props: { key: "", seq: 0, data: null, error: "", loading: false, collapsed: false, closed: new Set() },
    features: [],  // what the copilot can do, for the search (/api/features)
    notices: new Set(),
  };

  const els = {
    projectList: $("#project-list"),
    empty: $("#empty"),
    project: $("#project"),
    name: $("#p-name"),
    desc: $("#p-desc"),
    profile: $("#profile"),
    downloadBtn: $("#download-btn"),
    downloadMore: $("#download-more"),
    downloadMenu: $("#download-menu"),
    projectMore: $("#project-more"),
    projectMenu: $("#project-menu"),
    transcript: $("#transcript"),
    status: $("#status"),
    composer: $("#composer"),
    input: $("#input"),
    send: $("#send"),
    stop: $("#stop"),
    undo: $("#undo"),
    fileInput: $("#file-input"),
    importInput: $("#import-input"),
    fileList: $("#file-list"),
    dropzone: $("#dropzone"),
    dialog: $("#project-dialog"),
    preview: $("#preview-dialog"),
    form: $("#project-form"),
    toasts: $("#toasts"),
    workspace: $(".workspace"),
    viewerPane: $("#viewer-pane"),
    viewer: $("#viewer"),
    viewerExpand: $("#viewer-expand"),
    viewerCollapse: $("#viewer-collapse"),
    filesPane: $("#files-pane"),
    filesExpand: $("#files-expand"),
    filesCollapse: $("#files-collapse"),
    filesCount: $("#files-count"),
    edgesBtn: $("#edges-btn"),
    gridBtn: $("#grid-btn"),
    perspBtn: $("#persp-btn"),
    sectionBtn: $("#section-btn"),
    measureBtn: $("#measure-btn"),
    handsonBtn: $("#handson-btn"),
    viewerHint: $("#viewer-hint"),
    objectsBtn: $("#objects-btn"),
    objectsMenu: $("#objects-menu"),
    envBtn: $("#env-btn"),
    envMenu: $("#env-menu"),
    selection: $("#selection"),
    selectionChips: $("#selection-chips"),
    selectionClear: $("#selection-clear"),
    setupBanner: $("#setup-banner"),
    quit: $("#quit-app"),
    overlay: $("#overlay"),
    ribbon: $("#ribbon"),
    tree: h("div", { id: "design-tree", class: "design-tree" }),  // moves with the open project in the sidebar
    props: $("#props"),
    propsToggle: $("#props-toggle"),
    propsWhat: $("#props-what"),
    propsBody: $("#props-body"),
  };

  // ------------------------------------------------------------------
  // server calls
  // ------------------------------------------------------------------
  async function api(method, url, body, asked) {
    const opts = { method, headers: {} };
    if (method !== "GET") opts.headers["X-OpenFillet"] = "1";
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    // what changes the model can take a while: progress.js shows how far it is, with Stop
    const slow = method === "POST" && /\/(command|undo|redo|restore)$/.test(url) && window.CopilotProgress;
    const done = slow ? window.CopilotProgress.watch() : null;
    let res;
    try {
      res = await fetch(url, opts);
    } finally {
      if (done) done();
    }
    let data = null;
    if ((res.headers.get("Content-Type") || "").includes("json")) data = await res.json();
    // A remote model service the user has not allowed yet: ask (consent.js), then try once more.
    if (res.status === 428 && data && data.consent && !asked && window.CopilotConsent) {
      const c = data.consent;
      if (!(await window.CopilotConsent.ask(c))) {
        throw new Error(`Nothing was sent: you did not allow ${c.host}. Choose a local model or allow the service.`);
      }
      await api("POST", "/api/consent", { url: c.url, label: c.label, data_version: c.data_version }, true);
      return api(method, url, body, true);
    }
    if (!res.ok) throw Object.assign(new Error((data && data.error) || `${res.status} ${res.statusText}`), { status: res.status });
    return data;
  }

  const projectUrl = (pid, rest = "") => `/api/projects/${pid}${rest}`;
  const encodePath = (p) => p.split("/").map(encodeURIComponent).join("/");

  function uploadRequest(pid, file, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", projectUrl(pid, `/files?name=${encodeURIComponent(file.name)}&import=1`));
      xhr.setRequestHeader("X-OpenFillet", "1");
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
      xhr.onload = () => {
        let data = null;
        try { data = JSON.parse(xhr.responseText); } catch (_) { /* not JSON */ }
        if (xhr.status >= 200 && xhr.status < 300) resolve(data);
        else reject(new Error((data && data.error) || `upload failed (${xhr.status})`));
      };
      xhr.onerror = () => reject(new Error("the connection to the server failed"));
      xhr.send(file);
    });
  }

  // ------------------------------------------------------------------
  // small helpers
  // ------------------------------------------------------------------
  function toast(text, kind = "info", ms = 5000) {
    const t = h("div", { class: `toast ${kind}`, role: kind === "error" ? "alert" : "status", text });
    els.toasts.append(t);
    setTimeout(() => t.remove(), ms);
  }

  function fmtSize(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  }

  const k = (n) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function clip(text, limit) {
    return text.length <= limit ? text : `${text.slice(0, limit)}\n… (${text.length - limit} more characters)`;
  }

  function prettyJson(value, pad = "") {
    const inner = pad + " ";
    const nonEmpty = (v) => v && typeof v === "object" && (Array.isArray(v) ? v.length : Object.keys(v).length);
    if (value && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length) {
      const rows = Object.entries(value).map(([key, v]) => `${inner}${JSON.stringify(key)}: ${prettyJson(v, inner)}`);
      return `{\n${rows.join(",\n")}\n${pad}}`;
    }
    if (Array.isArray(value) && value.some(nonEmpty)) {
      return `[\n${value.map((v) => inner + prettyJson(v, inner)).join(",\n")}\n${pad}]`;
    }
    return JSON.stringify(value);
  }

  function formatToolText(data, limit = 6000) {
    if (typeof data === "string") {
      try { data = JSON.parse(data); } catch (_) { return clip(data, limit); }
    }
    return clip(prettyJson(data), limit);
  }

  function summarizeArgs(name, args) {
    if (name === "run_python") return args.description || ((args.code || "").trim().split("\n")[0] || "").slice(0, 80);
    const parts = [];
    for (const [key, v] of Object.entries(args || {})) {
      if (["string", "number", "boolean"].includes(typeof v)) parts.push(`${key}=${v}`);
      else if (Array.isArray(v) && v.length <= 3 && v.every((x) => ["number", "string"].includes(typeof x))
        && v.join(", ").length <= 40) parts.push(`${key}=[${v.join(", ")}]`);
      else if (Array.isArray(v)) parts.push(`${key}=[${v.length}]`);
    }
    const text = parts.join(", ");
    return text.length <= 90 ? text : `${text.slice(0, 87)}...`;
  }

  // Markdown: static/markdown.js (escapes all text first)
  function markdown(md) {
    return window.CopilotMarkdown ? window.CopilotMarkdown.render(md) : escapeHtml(md).replace(/\n/g, "<br>");
  }

  // ------------------------------------------------------------------
  // transcript
  // ------------------------------------------------------------------
  const STATE_ICONS = { running: "◌", ok: "✔", error: "✘", declined: "⛔" };

  function nearBottom() {
    const t = els.transcript;
    return t.scrollHeight - t.scrollTop - t.clientHeight < 80;
  }

  function stickToBottom(fn) {
    const stick = nearBottom();
    fn();
    if (stick) els.transcript.scrollTop = els.transcript.scrollHeight;
  }

  function clearTranscript() {
    state.entries = [];
    state.dirty.clear();
    els.transcript.textContent = "";
  }

  function showHints() {
    const hasFiles = state.project && state.project.files.length > 0;
    if (window.CopilotWelcome && window.CopilotWelcome.renderStarters(els.transcript, hasFiles)) return;
    const examples = hasFiles
      ? ["What is this part? Give me its overall size and volume.",
        "Add four M5 through holes, 8 mm from each corner of the top face.",
        "Fillet all vertical outside edges with 2 mm.",
        "Make the part 10 mm longer, keeping the holes where they are.",
        "Make an A3 drawing with front, top, right and iso views, dimensions and hole callouts, as PDF and SVG."]
      : ["Make a 60 × 40 × 20 mm enclosure with 2 mm walls, open at the top.",
        "Model a 30 mm cube with a 10 mm hole through the top.",
        "Create an L-bracket, 50 mm legs, 5 mm thick, with two 6 mm holes in each leg."];
    const list = h("ul");
    for (const ex of examples) {
      list.append(h("li", {}, h("a", { href: "#", class: "example", text: ex, onclick: (e) => {
        e.preventDefault();
        els.input.value = ex;
        els.input.focus();
      } })));
    }
    els.transcript.append(h("div", { class: "hint-card" },
      h("div", { text: hasFiles
        ? "Ask the copilot about your model or tell it what to change. For example:"
        : "Upload a CAD file on the right, or ask the copilot to build something. For example:" }),
      list));
  }

  function addEntry(entry) {
    const hint = els.transcript.querySelector(".hint-card");
    if (hint) hint.remove();
    state.entries.push(entry);
    entry.el = h("div");
    stickToBottom(() => {
      els.transcript.append(entry.el);
      renderEntry(entry);
    });
    return entry;
  }

  // What the server had to do to open the model (e.g. it was damaged and restored from a backup),
  // shown once in the open project's chat. ``state.notices``: the ones shown there.
  function showNotices(notices) {
    for (const text of notices || []) {
      if (state.notices.has(text)) continue;
      state.notices.add(text);
      addEntry({ kind: "notice", error: true, text });
    }
  }

  function removeEntry(entry) {
    state.entries = state.entries.filter((e) => e !== entry);
    entry.el.remove();
  }

  function markDirty(entry) {
    if (!state.dirty.size) requestAnimationFrame(flushDirty);
    state.dirty.add(entry);
  }

  function flushDirty() {
    const entries = [...state.dirty];
    state.dirty.clear();
    stickToBottom(() => entries.forEach(renderEntry));
  }

  function renderEntry(e) {
    const node = e.el;
    if (!node.isConnected) return;
    if (e.kind === "user") {
      node.className = `msg-user${e.editing ? " editing" : ""}`;
      node.textContent = e.editing ? "" : e.text;
      if (e.editing) node.append(editMessageForm(e));
      if (e.selection && e.selection.length) {
        node.append(h("span", { class: "msg-selection", text: `Selected: ${describeSelection(e.selection)}` }));
      }
      if (e.attachments && e.attachments.length && window.CopilotAttachments) {
        node.append(window.CopilotAttachments.thumbs(e.attachments));
      }
      const bar = e.editing ? null : messageActions(e);
      if (bar) node.prepend(bar);  // floats in the bubble's corner
    } else if (e.kind === "assistant") {
      node.className = "msg-assistant";
      node.textContent = "";
      if (e.open && e.thinking && !e.text) node.append(h("div", { class: "thinking", text: e.thinking.slice(-1500) }));
      if (e.text) {
        const body = h("div");
        body.innerHTML = markdown(e.text); // markdown() escapes all text first
        if (window.CopilotTranscript) window.CopilotTranscript.decorateCode(body);
        node.append(body);
        if (!e.open) node.append(messageActions(e));
      }
    } else if (e.kind === "tool") {
      const open = node.querySelector("details") ? node.querySelector("details").open : false;
      node.className = "";
      node.textContent = "";
      const st = e.state || "running";
      const summary = h("summary", {},
        h("span", { class: `state-${st}`, text: STATE_ICONS[st] || "" }),
        h("span", { class: "name", text: e.name }),
        h("span", { class: "args", text: summarizeArgs(e.name, e.args || {}) }),
        e.duration >= 0.1 ? h("span", { text: `${e.duration.toFixed(1)}s` }) : null);
      const body = h("div", { class: "body" },
        h("div", { class: "label", text: "Arguments" }),
        h("pre", { text: formatToolText(e.args || {}, 4000) }),
        e.result ? h("div", { class: "label", text: "Result" }) : null,
        e.result ? h("pre", { text: formatToolText(e.result) }) : null);
      const details = h("details", { class: `tool ${st}` }, summary, body);
      details.open = open;
      node.append(details);
      if (e.images && e.images.length && state.project && window.CopilotTranscript) {  // screenshots, also when folded
        const urls = e.images.map((name) => projectUrl(state.project.id, `/images/${encodeURIComponent(name)}`));
        node.append(window.CopilotTranscript.images(urls, e.name === "capture_view" ? "Screenshot" : `Image from ${e.name}`));
      }
    } else if (e.kind === "approval") {
      node.className = `approval${e.state === "pending" ? "" : " done"}`;
      node.textContent = "";
      const verdict = { approved: "Approved.", denied: "Not run.", answered: "Answer sent…" }[e.state];
      const parts = [
        h("div", {}, h("b", { text: `The copilot wants to run Python on ${state.info.desktop ? "this computer" : "the server"}. ` }),
          document.createTextNode(e.description || "")),
        h("pre", { text: clip(e.code || "", 8000) }),
        verdict ? h("div", { class: "muted small", text: verdict }) : null,
        h("div", { class: "buttons" },
          h("button", { type: "button", class: "btn primary", text: "Run", onclick: () => approve(e, "run") }),
          h("button", { type: "button", class: "btn", text: "Always allow in this chat", onclick: () => approve(e, "always") }),
          h("button", { type: "button", class: "btn", text: "Don't run", onclick: () => approve(e, "deny") })),
      ];
      node.append(...parts.filter(Boolean));
    } else if (e.kind === "notice") {
      node.className = `notice${e.error ? " error" : ""}`;
      node.textContent = e.error ? `Error: ${e.text}` : e.text;
      if (e.error || e.text === "Stopped.") node.append(messageActions(e));
    }
  }

  // Copy, edit and retry under a message. Retry shows on the transcript's last row only and the
  // buttons that start a turn hide while the copilot works (app.css: .transcript.busy).
  function messageActions(e) {
    const T = window.CopilotTranscript;
    if (!T) return null;
    const retry = { kind: "retry", label: "Retry", cls: "act-retry act-idle",
      title: "Run this request again: put the model back as it was before it, then ask again",
      onclick: () => rerun() };
    if (e.kind === "user") {
      return T.actions([{ kind: "copy", text: () => e.text, title: "Copy your message" },
        { kind: "edit", label: "Edit", cls: "act-idle", onclick: () => startEdit(e),
          title: "Edit this message and send it again. The model goes back to how it was before it, and the replies after it are replaced." }]);
    }
    if (e.kind === "assistant") return T.actions([{ kind: "copy", text: () => e.text }, retry]);
    return T.actions([retry], "notice-actions");
  }

  function startEdit(e) {
    if (state.busy) return;
    for (const x of state.entries) if (x.editing && x !== e) { x.editing = false; markDirty(x); }
    e.editing = true;
    markDirty(e);
  }

  function editMessageForm(e) {
    const later = state.entries.filter((x) => x.kind === "user" && x.turn > e.turn).length;
    return window.CopilotTranscript.editForm(e.text, {
      note: later ? `Sending drops the ${later} later request${later > 1 ? "s" : ""} and the replies to them.` : "",
      onSubmit: (text) => { e.editing = false; markDirty(e); rerun(e.turn, text); },
      onCancel: () => { e.editing = false; markDirty(e); },
    });
  }

  // Retry (``text`` undefined: the last request as it was) or send an edited request ``index`` again.
  // The server restores the model version from before the request first; when it cannot, it asks to go on anyway.
  async function rerun(index, text) {
    if (!state.project || state.busy) return;
    const pid = state.project.id;
    const later = state.entries.filter((x) => x.kind === "user" && index !== undefined && x.turn > index).length;
    if (later && !confirm(`This drops the ${later} later request${later > 1 ? "s" : ""} and the replies to them. Continue?`)) return;
    const path = text === undefined ? "/retry" : "/edit";
    const body = text === undefined ? {} : { turn: index, message: text };
    setBusy(true);
    try {
      let res = await api("POST", projectUrl(pid, path), body);
      if (res.confirm) {
        if (!confirm(res.confirm)) { setBusy(false); return; }
        res = await api("POST", projectUrl(pid, path), { ...body, force: true });
      }
      if (!state.project || state.project.id !== pid) return;
      const i = state.entries.findIndex((x) => x.kind === "user" && x.turn === res.index);
      if (i >= 0) {
        for (const x of state.entries.slice(i)) x.el.remove();
        state.entries = state.entries.slice(0, i);
      }
      if (res.reverted) refreshModel("undo");
      listen(pid, res.turn);
    } catch (err) {
      setBusy(false);
      toast(err.message, "error");
    }
  }

  function currentAssistant() {
    const last = state.entries[state.entries.length - 1];
    if (last && last.kind === "assistant" && last.open) return last;
    return addEntry({ kind: "assistant", text: "", thinking: "", open: true });
  }

  function closeAssistant() {
    const last = state.entries[state.entries.length - 1];
    if (last && last.kind === "assistant" && last.open) {
      last.open = false;
      if (!last.text.trim()) removeEntry(last);
      else markDirty(last);
    }
  }

  function setStatus(text) {
    els.status.textContent = text || "";
  }

  // ------------------------------------------------------------------
  // turns
  // ------------------------------------------------------------------
  function setBusy(busy) {
    if (!busy && state.toolDone) { state.toolDone(); state.toolDone = null; }
    state.busy = busy;
    els.transcript.classList.toggle("busy", busy);
    if (window.CopilotCost) window.CopilotCost.onBusy(busy);
    els.send.disabled = busy;
    els.stop.disabled = !busy;
    els.undo.disabled = busy;
    if (window.CopilotHistory) window.CopilotHistory.busy(busy);
    if (window.CopilotSimulation && state.simReady) window.CopilotSimulation.busyChanged();
    renderRibbon();
    if (state.project) {
      const p = state.projects.find((x) => x.id === state.project.id);
      if (p && p.busy !== busy) { p.busy = busy; renderProjects(); }
    }
  }

  function closeStream() {
    if (state.es) { state.es.close(); state.es = null; }
  }

  /** Stream a turn of project ``pid`` into the chat (only while the chat shows that project). */
  function listen(pid, turnId) {
    closeStream();
    if (!state.project || state.project.id !== pid) return;
    clearTimeout(state.stopping.timer);
    state.stopping.ended = state.stopping.restarting = false;
    setBusy(true);
    setStatus("Thinking…");
    const es = new EventSource(`${projectUrl(pid, "/events")}?turn=${encodeURIComponent(turnId)}&since=0`);
    state.es = es;
    es.onmessage = (msg) => {
      if (state.es !== es || !state.project || state.project.id !== pid) return;
      let ev;
      try { ev = JSON.parse(msg.data); } catch (_) { return; }
      handleEvent(ev);
    };
    es.onerror = () => {
      // EventSource reconnects by itself (resuming after the last event); it gives up when the
      // turn no longer exists, e.g. after a server restart.
      if (state.es === es && es.readyState === EventSource.CLOSED) {
        state.es = null;
        if (state.project && state.project.id === pid) openProject(pid);
      }
    };
  }

  function handleEvent(ev) {
    switch (ev.kind) {
      case "user":
        addEntry({ kind: "user", text: ev.text, selection: ev.selection, turn: ev.turn, attachments: ev.attachments });
        break;
      case "status":
        setStatus(ev.state === "compacting" ? "Compacting the conversation…" : `Thinking… (step ${ev.step})`);
        break;
      case "compacted":
        closeAssistant();
        addEntry({ kind: "notice", error: !ev.changed && !!ev.error, text: describeCompaction(ev) });
        break;
      case "text": {
        const a = currentAssistant();
        a.text += ev.text;
        markDirty(a);
        break;
      }
      case "thinking": {
        const a = currentAssistant();
        a.thinking += ev.text;
        markDirty(a);
        break;
      }
      case "tool_call_start":
        setStatus(`Preparing ${ev.name || "a tool call"}…`);
        break;
      case "tool_start":
        closeAssistant();
        addEntry({ kind: "tool", id: ev.id, name: ev.name, args: ev.args, state: "running", result: "" });
        setStatus(`Running ${ev.name}…`);
        if (state.toolDone) state.toolDone();
        if (window.CopilotProgress) state.toolDone = window.CopilotProgress.watch();
        break;
      case "tool_end": {
        if (state.toolDone) { state.toolDone(); state.toolDone = null; }
        let t = state.entries.find((e) => e.kind === "tool" && e.id === ev.id);
        if (!t) t = addEntry({ kind: "tool", id: ev.id, name: ev.name, args: {} });
        Object.assign(t, { state: ev.state, result: ev.result, duration: ev.duration, images: ev.images });
        markDirty(t);
        if (ev.state === "ok") afterTool(ev.name, t.args || {});
        break;
      }
      case "assistant_message": {
        const last = state.entries[state.entries.length - 1];
        const open = last && last.kind === "assistant" && last.open;
        if (ev.text && !(open && last.text)) { // providers that do not stream deliver the text only here
          if (open) { last.text = ev.text; markDirty(last); } else addEntry({ kind: "assistant", text: ev.text, thinking: "" });
        }
        closeAssistant();
        break;
      }
      case "approval_request":
        closeAssistant();
        addEntry({ kind: "approval", id: ev.id, description: ev.description, code: ev.code, state: "pending" });
        setStatus("Waiting for your approval…");
        break;
      case "approval_result": {
        const a = state.entries.find((e) => e.kind === "approval" && e.id === ev.id);
        if (a) { a.state = ev.approved ? "approved" : "denied"; markDirty(a); }
        break;
      }
      case "retry": {
        const last = state.entries[state.entries.length - 1];
        if (last && last.kind === "assistant" && last.open) removeEntry(last);
        addEntry({ kind: "notice", text: `Provider error, retrying (${ev.message})` });
        break;
      }
      case "usage":
        if (window.CopilotCost) window.CopilotCost.onUsage(ev);  // the cost bar shows tokens and cost
        else state.usageText = `Tokens: ${k(ev.input)} in (${k(ev.cached)} cached) / ${k(ev.output)} out`;
        break;
      case "budget":  // cost.js: a budget nearly used up (warn) or reached (stop, with a Continue button)
        closeAssistant();
        addEntry({ kind: "notice", text: ev.message });
        if (window.CopilotCost) window.CopilotCost.onBudget(ev);
        break;
      case "loop_guard":
        if (ev.action === "nudge") addEntry({ kind: "notice", text: `Loop guard: ${ev.message}` });
        break;
      case "error":
        closeAssistant();
        addEntry({ kind: "notice", error: true, text: ev.message });
        break;
      case "turn_end":
        state.stopping.ended = true;
        closeAssistant();
        if (ev.status === "cancelled") addEntry({ kind: "notice", text: "Stopped." });
        break;
      case "done":
        closeStream();
        setBusy(false);
        setStatus(state.usageText);
        if (ev.files) renderFiles(ev.files);
        loadProjects();
        refreshModel("turn");
        break;
      default:
        break;
    }
  }

  function describeCompaction(ev) {
    if (!ev.changed) {
      return ev.error ? `Could not compact the conversation (${ev.error}).` : "Nothing to compact yet.";
    }
    let text = `Compacted the conversation for the model (about ${k(ev.before)} to ${k(ev.after)} tokens); ` +
      "the full history stays here.";
    if (ev.summarized_turns) text += ` Summarized ${ev.summarized_turns} earlier turn(s).`;
    if (ev.error) text += ` The summary failed (${ev.error}), so only old screenshots, snapshots and tool results were trimmed.`;
    return text;
  }

  /** Follow turn ``turnId``, just started in project ``pid`` by a request made while the chat was ``gen``. */
  function follow(pid, turnId, gen) {
    if (gen === state.chat.gen) listen(pid, turnId);
    else if (state.chat.pid === pid) openProject(pid);  // reloaded meanwhile: open it again, with the turn
    // Otherwise another project was opened meanwhile. The turn runs on in the server and is saved with its
    // own project, which shows it (streaming, or its finished reply) when it is opened again.
  }

  async function send(e) {
    if (e) e.preventDefault();
    const text = els.input.value.trim();
    const attach = window.CopilotAttachments;  // images and PDFs for this message (attachments.js)
    if ((!text && !(attach && attach.count())) || state.busy || !state.project || state.chat.pid !== state.project.id) return;
    // no model yet: say how to connect one (the message stays in the box)
    if (window.CopilotWelcome && window.CopilotWelcome.needsModel()) { window.CopilotWelcome.showConnect(); return; }
    const pid = state.project.id;
    const gen = state.chat.gen;
    const body = { message: text };
    if (state.overBudget) { body.over_budget = true; state.overBudget = false; }  // cost.js: "Continue anyway"
    if (state.viewer) {
      const picked = state.viewer.selection();
      if (picked.length) body.selection = picked.map(({ object, elements }) => ({ object, elements }));
      const camera = state.viewer.cameraState();
      if (camera) body.camera = camera;
    }
    setBusy(true);
    try {
      if (attach && attach.count()) {
        setStatus("Uploading the attachments…");
        body.attachments = await attach.ready();
      }
      const { turn } = await api("POST", projectUrl(pid, "/chat"), body);
      if (gen === state.chat.gen || els.input.value.trim() === text) els.input.value = "";
      if (attach && (gen === state.chat.gen || state.chat.pid === pid)) attach.clear();
      follow(pid, turn, gen);
    } catch (err) {
      if (gen !== state.chat.gen) { toast(err.message, "error"); loadProjects(); return; }
      setBusy(false);
      if (attach) setStatus("");
      if (window.CopilotWelcome && window.CopilotWelcome.refused(err.message)) return;
      addEntry({ kind: "notice", error: true, text: err.message });
    }
  }

  // FreeCAD can hang in an operation and then answer nothing, not even Stop: after this long the
  // desktop app ends the engine and starts a fresh one (the projects as last saved)
  const STOP_GRACE_MS = 5000;

  async function stop() {
    if (!state.project) return;
    const pid = state.project.id;
    setStatus("Stopping…");
    if (state.info.control) {
      clearTimeout(state.stopping.timer);
      state.stopping.timer = setTimeout(() => {
        if (state.busy && !state.stopping.ended && state.project && state.project.id === pid) restartEngine();
      }, STOP_GRACE_MS);
    }
    try {
      await api("POST", projectUrl(pid, "/stop"));
    } catch (err) {
      if (!state.engine.lost && !state.stopping.restarting) toast(err.message, "error");
    }
  }

  /** The desktop app itself, for when the engine does not answer (see EngineControl in desktop/engine.py). */
  async function control(action) {
    const c = state.info.control;
    const res = await fetch(`${c.url}/${action}`, { method: "POST", body: c.key, cache: "no-store" });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  }

  async function restartEngine() {
    setStatus("The CAD engine does not respond; restarting it…");
    state.stopping.restarting = true;
    try {
      await control("restart");  // the page then hears that the engine is gone, and back
    } catch (err) {
      toast(`Could not restart the CAD engine: ${err.message}`, "error");
    }
  }

  async function undoTurn() {
    if (!state.project || state.busy) return;
    if (window.CopilotHistory) { window.CopilotHistory.undo(); return; }  // one version back (history.js)
    const gen = state.chat.gen;
    try {
      const { undone } = await api("POST", projectUrl(state.project.id, "/undo"));
      if (gen !== state.chat.gen) return;
      addEntry({ kind: "notice", text: undone ? `Undid ${undone} change(s).` : "Nothing to undo." });
      if (undone) refreshModel("undo");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function approve(entry, decision) {
    if (entry.state !== "pending") return;
    entry.state = "answered";
    markDirty(entry);
    try {
      await api("POST", projectUrl(state.project.id, "/approve"), { id: entry.id, decision });
    } catch (err) {
      entry.state = "pending";
      markDirty(entry);
      toast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // files
  // ------------------------------------------------------------------
  const extOf = (name) => { const i = name.lastIndexOf("."); return i > 0 ? name.slice(i).toLowerCase() : ""; };

  function renderFiles(files) {
    if (!state.project) return;
    if (files) state.project.files = files;
    const pid = state.project.id;
    const list = els.fileList;
    list.textContent = "";
    for (const up of state.uploads.filter((u) => u.pid === pid)) {
      up.bar = h("progress", { max: "1", value: String(up.progress || 0) });
      list.append(h("li", { class: "file" },
        h("span", { class: "badge", text: extOf(up.name).slice(1) || "?" }),
        h("div", {}, h("div", { class: "fname", text: up.name, title: up.name }), up.bar),
        h("span")));
    }
    const count = state.project.files.length;
    els.filesCount.textContent = count ? ` (${count})` : "";
    if (!count && !list.children.length) {
      list.append(h("li", { class: "files-empty muted small", text: "No files yet." }));
    }
    for (const f of state.project.files) {
      const meta = [fmtSize(f.size), f.source === "upload" ? "uploaded" : "made by copilot"];
      if (f.imported) meta.push("in model");
      const href = projectUrl(pid, `/files/${encodePath(f.name)}`);
      const canImport = !f.imported && !["other", "drawing", "print"].includes(f.kind);  // PDF sheets and G-code are not model files
      list.append(h("li", { class: "file" },
        h("span", { class: `badge ${f.kind}`, text: extOf(f.name).slice(1) || "?" }),
        h("div", {}, h("div", { class: "fname", text: f.name, title: f.name }),
          h("div", { class: "meta", text: meta.join(" · ") })),
        h("div", { class: "actions" },
          extOf(f.name) === ".svg"
            ? h("button", { type: "button", class: "icon-btn", title: "Preview", "aria-label": `Preview ${f.name}`,
              text: "👁", onclick: () => previewFile(f, href) })
            : null,
          h("a", { class: "icon-btn", href, download: f.name.split("/").pop(), title: `Download ${f.name}`,
            "aria-label": `Download ${f.name}`, text: "⤓" }),
          canImport
            ? h("button", { type: "button", class: "icon-btn", title: "Add to the model", "aria-label": `Add ${f.name} to the model`,
              text: "＋", onclick: () => importFile(f.name) })
            : null,
          h("button", { type: "button", class: "icon-btn", title: "Delete file", "aria-label": `Delete ${f.name}`,
            text: "✕", onclick: () => deleteFile(f.name) }))));
    }
  }

  // SVG drawings open in a dialog; the image is loaded through <img>, so it cannot run scripts.
  function previewFile(f, href) {
    $("#preview-title").textContent = f.name;
    const img = $("#preview-img");
    img.alt = `Drawing ${f.name}`;
    img.src = `${href}?v=${Math.round(f.modified * 1000)}`;
    const dl = $("#preview-download");
    dl.href = href;
    dl.setAttribute("download", f.name.split("/").pop());
    els.preview.showModal();
  }

  async function uploadFiles(fileList) {
    if (!state.project) return;
    // images and PDFs go to the next chat message; CAD files into the project
    if (window.CopilotAttachments) fileList = window.CopilotAttachments.claim([...fileList]);
    const pid = state.project.id;
    const allowed = state.info.upload_extensions || [];
    let added = false;
    for (const file of fileList) {
      if (allowed.length && !allowed.includes(extOf(file.name))) {
        toast(`${file.name}: unsupported file type. Use ${allowed.join(", ")}.`, "error", 8000);
        continue;
      }
      if (state.info.max_upload_bytes && file.size > state.info.max_upload_bytes) {
        toast(`${file.name} is larger than the ${fmtSize(state.info.max_upload_bytes)} upload limit.`, "error", 8000);
        continue;
      }
      const up = { pid, name: file.name, progress: 0 };
      state.uploads.push(up);
      renderFiles();
      try {
        const res = await uploadRequest(pid, file, (p) => {
          up.progress = p;
          if (up.bar) up.bar.value = p;
        });
        added = true;
        if (state.project && state.project.id === pid) state.project.files = res.files;
        if (res.import_error) {
          toast(`${res.file} was uploaded but could not be added to the model: ${res.import_error}`, "error", 10000);
        } else if (res.imported) {
          if (state.project && state.project.id === pid) refreshModel("upload");
          const n = res.imported.count;
          toast(`Added ${res.file} to the model (${n} object${n === 1 ? "" : "s"}).`, "ok");
        } else {
          toast(`Uploaded ${res.file}.`, "ok");
        }
      } catch (err) {
        toast(`${file.name}: ${err.message}`, "error", 8000);
      } finally {
        state.uploads = state.uploads.filter((u) => u !== up);
        if (state.project && state.project.id === pid) renderFiles();
      }
    }
    if (added) refreshMeta(pid);
  }

  async function importFile(name) {
    const pid = state.project.id;
    try {
      const res = await api("POST", projectUrl(pid, `/import?name=${encodeURIComponent(name)}`));
      if (res.import_error) toast(`Could not add ${name} to the model: ${res.import_error}`, "error", 10000);
      else {
        toast(`Added ${name} to the model (${res.imported.count} object${res.imported.count === 1 ? "" : "s"}).`, "ok");
        refreshModel("upload");
      }
      renderFiles(res.files);
      refreshMeta(pid);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function deleteFile(name) {
    if (!confirm(`Delete ${name} from the project files? Geometry already added to the model stays in it.`)) return;
    try {
      const { files } = await api("DELETE", projectUrl(state.project.id, `/files/${encodePath(name)}`));
      renderFiles(files);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // Refresh what uploads can change (default download format) without touching the transcript.
  async function refreshMeta(pid) {
    try {
      const p = await api("GET", projectUrl(pid));
      if (!state.project || state.project.id !== pid) return;
      Object.assign(state.project, { files: p.files, primary_file: p.primary_file, default_format: p.default_format });
      renderFiles();
      renderDownload();
      if (!state.entries.length) { clearTranscript(); showHints(); }
    } catch (_) { /* not important */ }
  }

  // ------------------------------------------------------------------
  // downloads
  // ------------------------------------------------------------------
  function formatInfo(id) {
    return state.info.formats.find((f) => f.id === id) || { id, label: id.toUpperCase(), ext: `.${id}` };
  }

  function renderDownload() {
    const def = formatInfo(state.project.default_format || "step");
    els.downloadBtn.textContent = `Download ${def.label}`;
    els.downloadBtn.title = `Download the current model as ${def.label} (${def.ext})`;
    els.downloadMenu.textContent = "";
    for (const f of state.info.formats) {
      els.downloadMenu.append(h("li", { role: "none" },
        h("button", { type: "button", role: "menuitem", onclick: () => { closeMenus(); downloadModel(f.id); } },
          h("span", { text: f.label }), h("span", { class: "hint", text: f.ext }))));
    }
  }

  function filenameFrom(header) {
    if (!header) return null;
    let m = header.match(/filename\*=UTF-8''([^;]+)/i);
    if (m) { try { return decodeURIComponent(m[1]); } catch (_) { /* fall through */ } }
    m = header.match(/filename="([^"]+)"/i);
    return m ? m[1] : null;
  }

  async function downloadModel(fmt) {
    if (!state.project) return;
    const pid = state.project.id;
    const label = formatInfo(fmt).label;
    els.downloadBtn.disabled = true;
    try {
      const res = await fetch(`${projectUrl(pid, "/model")}?format=${encodeURIComponent(fmt)}`);
      if (!res.ok) {
        let msg = `${res.status} ${res.statusText}`;
        try { msg = (await res.json()).error || msg; } catch (_) { /* keep status */ }
        throw new Error(msg);
      }
      const blob = await res.blob();
      const name = filenameFrom(res.headers.get("Content-Disposition")) || `model${formatInfo(fmt).ext}`;
      const omitted = res.headers.get("X-Omitted-Meshes");
      if (omitted) {
        let labels = [];
        try { labels = JSON.parse(decodeURIComponent(omitted)); } catch (_) { /* ignore */ }
        toast(`${label} files cannot hold meshes, so ${labels.join(", ") || "the meshes"} ${labels.length === 1 ? "is" : "are"} `
          + "not in the download. Download STL, OBJ, 3MF or PLY to include them, or convert them to solids first "
          + "(select one and use Convert to solid, or ask the copilot).",
        "info", 12000);
      }
      const url = URL.createObjectURL(blob);
      const a = h("a", { href: url, download: name });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (err) {
      toast(`Could not download ${label}: ${err.message}`, "error", 8000);
    } finally {
      els.downloadBtn.disabled = false;
    }
  }

  // ------------------------------------------------------------------
  // projects
  // ------------------------------------------------------------------
  function renderProjects() {
    // the tree moves into the new list as it is; keep the keyboard focus in it
    const focused = els.tree.contains(document.activeElement) ? document.activeElement : null;
    // so does the field of a project being renamed, with what is typed in it
    const rn = state.rename;
    const typing = rn && document.activeElement === rn.input;
    if (rn) rn.moving = true;
    els.projectList.textContent = "";
    for (const p of state.projects) {
      const current = state.project && state.project.id === p.id;
      const li = h("li", { class: current ? "current" : null },
        rn && rn.id === p.id ? rn.input
          : h("a", { href: `#/p/${p.id}`, "data-pid": p.id, "aria-current": current ? "page" : null,
            title: `${p.description || p.name} (double-click to rename)`, "aria-keyshortcuts": "F2" },
          document.createTextNode(p.name),
          p.busy ? h("span", { class: "busy-dot", title: "The copilot is working", text: "●" }) : null));
      if (current) {
        const open = !state.tree.hidden;
        li.append(h("button", { type: "button", class: "tree-toggle", "aria-controls": "design-tree",
          "aria-expanded": String(open), title: open ? "Hide the design tree" : "Show the design tree",
          "aria-label": "Design tree", onclick: () => setTreeHidden(open) }, svgIcon(CHEVRON)));
        if (open) li.append(els.tree);
      }
      els.projectList.append(li);
    }
    if (rn) {
      rn.moving = false;
      if (!rn.input.isConnected) state.rename = null;  // the project is gone
      else if (typing) rn.input.focus({ preventScroll: true });
    }
    if (focused && els.tree.isConnected) focused.focus({ preventScroll: true });
  }

  /** Rename a project where it stands in the list (double-click, or F2 on its name): Enter or clicking
   *  elsewhere saves, Esc cancels. The list is drawn again while the field is open (the first click of a
   *  double-click opens the project), so renderProjects() keeps the field. */
  function renameProject(pid) {
    const p = state.projects.find((x) => x.id === pid);
    if (!p || state.rename) return;
    const input = h("input", { class: "project-rename", value: p.name, maxlength: 120, autocomplete: "off",
      "aria-label": "Project name" });
    const rn = state.rename = { id: pid, input, moving: false };
    const finish = async (save, refocus) => {
      if (state.rename !== rn) return;
      state.rename = null;
      const name = input.value.trim().replace(/\s+/g, " ");
      if (save && name && name !== p.name) {
        try {
          const res = await api("PATCH", projectUrl(pid), { name });
          p.name = res.name;
          if (state.project && state.project.id === pid) { state.project.name = res.name; renderHeader(); }
          await loadProjects();  // a changed project moves to the top
        } catch (err) {
          toast(`Could not rename ${p.name}: ${err.message}`, "error");
          renderProjects();
        }
      } else {
        renderProjects();
      }
      const link = refocus && els.projectList.querySelector(`a[data-pid="${pid}"]`);
      if (link) link.focus({ preventScroll: true });
    };
    input.addEventListener("keydown", (e) => {
      if (e.isComposing) return;
      if (e.key === "Enter") { e.preventDefault(); finish(true, true); }
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(false, true); }
    });
    input.addEventListener("blur", () => { if (!rn.moving) finish(true, false); });
    renderProjects();
    input.focus({ preventScroll: true });
    input.select();
  }

  async function loadProjects() {
    try {
      state.projects = (await api("GET", "/api/projects")).projects;
    } catch (err) {
      toast(err.message, "error");
    }
    renderProjects();
  }

  function renderHeader() {
    els.name.textContent = state.project.name;
    els.desc.textContent = state.project.description || "";
    els.desc.hidden = !state.project.description;
    document.title = `${state.project.name} · OpenFillet`;
  }

  function renderProfiles() {
    els.profile.textContent = "";
    const def = state.profiles.profiles.find((p) => p.id === state.profiles.default);
    els.profile.append(h("option", { value: "", text: def ? `Default: ${def.name}` : "Default model" }));
    for (const p of state.profiles.profiles) {
      els.profile.append(h("option", { value: p.id, text: `${p.name} · ${p.model}${p.ready ? "" : " (no API key)"}` }));
    }
    els.profile.value = state.project.profile || "";
  }

  /** No model can be used yet (first start): point at Settings instead of failing on the first message. */
  function renderSetup() {
    const list = state.profiles.profiles;
    const used = state.project && list.find((p) => p.id === state.project.profile);
    const def = list.find((p) => p.id === state.profiles.default);
    const ready = used ? used.ready : (def ? def.ready : list.some((p) => p.ready));
    els.setupBanner.hidden = ready || !list.length;
  }

  async function loadProfiles() {
    try {
      state.profiles = await api("GET", "/api/profiles");
    } catch (err) {
      toast(err.message, "error");
    }
    if (state.project) renderProfiles();
    renderSetup();
  }

  function openSettings(tab) {
    return window.CopilotSettings ? window.CopilotSettings.open(tab) : Promise.resolve();
  }

  function showEmpty() {
    state.chat = { pid: null, gen: state.chat.gen + 1 };
    closeStream();
    resetViewer();
    state.project = null;
    if (window.CopilotHistory) window.CopilotHistory.project(null);
    if (window.CopilotCost) window.CopilotCost.clear();
    resetTree();
    els.project.hidden = true;
    els.empty.hidden = false;
    document.title = "OpenFillet";
    renderProjects();
    renderSetup();
    if (window.CopilotWelcome) window.CopilotWelcome.renderWelcome();
  }

  async function openProject(pid) {
    // The stream of the project shown so far stops here; its turn runs on in the server (switching
    // projects is not "Stop"), and the project shows it again when it is opened again.
    const gen = state.chat.gen + 1;
    state.chat = { pid, gen };
    closeStream();
    let p;
    try {
      p = await api("GET", projectUrl(pid));
    } catch (err) {
      if (gen !== state.chat.gen) return;
      toast(err.message, "error");
      if (location.hash) history.replaceState(null, "", location.pathname);
      if (state.projects.length && state.projects[0].id !== pid) openProject(state.projects[0].id);
      else showEmpty();
      return;
    }
    if (gen !== state.chat.gen) return;  // another project (or this one again) was opened meanwhile
    closeStream();
    const switched = !state.project || state.project.id !== pid;
    state.project = p;
    if (window.CopilotHistory) window.CopilotHistory.project(p);
    if (switched) { resetViewer(true); resetTree(); if (window.CopilotAttachments) window.CopilotAttachments.clear(); }
    if (location.hash !== `#/p/${pid}`) history.replaceState(null, "", `#/p/${pid}`);
    els.empty.hidden = true;
    els.project.hidden = false;
    state.usageText = "";
    if (switched && window.CopilotCost) window.CopilotCost.load(pid);
    renderHeader();
    renderProfiles();
    renderSetup();
    if (window.CopilotWelcome) window.CopilotWelcome.projectOpened(p);
    renderDownload();
    renderFiles(p.files);
    clearTranscript();
    for (const e of p.transcript) {
      addEntry(e.kind === "error" ? { kind: "notice", error: true, text: e.text } : { ...e });
    }
    if (!p.transcript.length) showHints();
    state.notices = new Set();
    showNotices(p.notices);
    els.transcript.scrollTop = els.transcript.scrollHeight;
    setStatus("");
    setBusy(false);
    renderProjects();
    if (p.turn) listen(pid, p.turn.id);
    refreshModel(switched ? "open" : "reload");
    if (window.CopilotSketch) window.CopilotSketch.project(pid);
    if (!state.rename) els.input.focus({ preventScroll: true });  // not away from a name being typed
  }

  function openDialog(mode) {
    const editing = mode === "edit";
    $("#project-dialog-title").textContent = editing ? "Edit project" : "New project";
    $("#pd-submit").textContent = editing ? "Save" : "Create project";
    $("#pd-files-label").hidden = editing;
    $("#pd-name").value = editing ? state.project.name : "";
    $("#pd-desc").value = editing ? state.project.description : "";
    $("#pd-files").value = "";
    $("#pd-files").accept = (state.info.upload_extensions || []).join(",");
    $("#pd-error").hidden = true;
    els.form.dataset.mode = mode;
    els.dialog.showModal();
    $("#pd-name").focus();
  }

  async function submitDialog(e) {
    e.preventDefault();
    const name = $("#pd-name").value.trim();
    const description = $("#pd-desc").value.trim();
    const err = $("#pd-error");
    if (!name) { err.textContent = "Give the project a name."; err.hidden = false; return; }
    const submit = $("#pd-submit");
    submit.disabled = true;
    try {
      if (els.form.dataset.mode === "edit") {
        const p = await api("PATCH", projectUrl(state.project.id), { name, description });
        Object.assign(state.project, { name: p.name, description: p.description });
        els.dialog.close();
        renderHeader();
        loadProjects();
      } else {
        const files = [...$("#pd-files").files];
        const p = await api("POST", "/api/projects", { name, description });
        els.dialog.close();
        await loadProjects();
        await openProject(p.id);
        if (files.length) await uploadFiles(files);
      }
    } catch (ex) {
      err.textContent = ex.message;
      err.hidden = false;
    } finally {
      submit.disabled = false;
    }
  }

  // ------------------------------------------------------------------
  // a whole project in one file (.ofproj): export and import
  // ------------------------------------------------------------------
  async function exportProject(history = true) {
    const p = state.project;
    if (!p) return;
    toast(`Exporting ${p.name}…`, "info", 3000);
    try {
      const res = await fetch(`${projectUrl(p.id, "/archive")}?history=${history ? 1 : 0}`);
      if (!res.ok) {
        let msg = `${res.status} ${res.statusText}`;
        try { msg = (await res.json()).error || msg; } catch (_) { /* keep status */ }
        throw new Error(msg);
      }
      const blob = await res.blob();
      const name = filenameFrom(res.headers.get("Content-Disposition")) || "project.ofproj";
      const url = URL.createObjectURL(blob);
      const a = h("a", { href: url, download: name });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      toast(`Exported ${p.name} (${fmtSize(blob.size)}).`, "ok", 6000);
    } catch (err) {
      toast(`Could not export the project: ${err.message}`, "error", 8000);
    }
  }

  function importProject(file) {
    if (!file) return;
    if (!/\.ofproj$/i.test(file.name)) {
      toast(`${file.name} is not an OpenFillet project. Projects are exported as .ofproj files (⋯ → Export project).`,
        "error", 8000);
      return;
    }
    const max = state.info && state.info.max_upload_bytes;
    if (max && file.size > max) {
      toast(`${file.name} is larger than the ${Math.round(max / 1048576)} MB upload limit. Import it with `
        + "'openfillet project import FILE', or export it again without its version history.", "error", 10000);
      return;
    }
    toast(`Importing ${file.name}…`, "info", 3000);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/projects/import");
    xhr.setRequestHeader("X-OpenFillet", "1");
    xhr.setRequestHeader("Content-Type", "application/zip");
    xhr.onload = async () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* not JSON */ }
      if (xhr.status < 200 || xhr.status >= 300) {
        toast(`Could not import ${file.name}: ${(data && data.error) || `error ${xhr.status}`}`, "error", 10000);
        return;
      }
      toast(`Imported ${data.project.name}.`, "ok");
      for (const note of data.notes || []) toast(note, "info", 10000);
      await loadProjects();
      openProject(data.project.id);
    };
    xhr.onerror = () => toast(`Could not import ${file.name}: the connection to the server failed`, "error", 8000);
    xhr.send(file);
  }

  async function projectAction(action) {
    closeMenus();
    const p = state.project;
    if (!p) return;
    const gen = state.chat.gen;
    if (action === "edit") {
      openDialog("edit");
    } else if (action === "compact") {
      if (state.busy) return;
      setBusy(true);
      try {
        const { turn } = await api("POST", projectUrl(p.id, "/compact"));
        follow(p.id, turn, gen);
        if (gen === state.chat.gen) setStatus("Compacting the conversation…");
      } catch (err) {
        if (gen === state.chat.gen) setBusy(false);
        toast(err.message, "error");
      }
    } else if (action === "usage") {
      if (window.CopilotCost) window.CopilotCost.showDetails();
    } else if (action === "export") {
      exportProject(true);
    } else if (action === "reset") {
      if (!confirm("Start a new conversation? This one is kept: reopen it from ⋯ → Conversations. " +
        "The model and its files stay as they are.")) return;
      try {
        await api("POST", projectUrl(p.id, "/reset"));
        if (gen !== state.chat.gen) return;
        if (window.CopilotCost) window.CopilotCost.reset();
        clearTranscript();
        showHints();
        setStatus("");
        refreshModel("reset");
      } catch (err) { toast(err.message, "error"); }
    } else if (action === "history" || action === "conversations") {
      if (!window.CopilotHistory) return;
      if (action === "history") window.CopilotHistory.openHistory();
      else window.CopilotHistory.openConversations();
    } else if (action === "delete") {
      if (!confirm(`Delete the project "${p.name}" with its model, files and conversation? This cannot be undone.`)) return;
      try {
        await api("DELETE", projectUrl(p.id));
        toast(`Deleted ${p.name}.`, "ok");
        await loadProjects();
        if (state.projects.length) openProject(state.projects[0].id);
        else { history.replaceState(null, "", location.pathname); showEmpty(); }
      } catch (err) { toast(err.message, "error"); }
    }
  }

  // ------------------------------------------------------------------
  // menus, drag & drop, keyboard
  // ------------------------------------------------------------------
  function toggleMenu(button, menu) {
    const open = menu.hidden;
    closeMenus();
    if (open) {
      menu.hidden = false;
      button.setAttribute("aria-expanded", "true");
      const first = menu.querySelector("button");
      if (first) first.focus();
    }
  }

  function closeMenus() {
    let closed = false;
    for (const [b, m] of [[els.downloadMore, els.downloadMenu], [els.projectMore, els.projectMenu],
      [els.objectsBtn, els.objectsMenu], [els.envBtn, els.envMenu]]) {
      if (!m.hidden) closed = true;
      m.hidden = true;
      b.setAttribute("aria-expanded", "false");
    }
    return closed;
  }

  // ------------------------------------------------------------------
  // 3D view
  // ------------------------------------------------------------------
  function createViewer() {
    if (!window.CopilotViewer) return;
    try {
      state.viewer = new window.CopilotViewer(els.viewer, { onSelectionChange: renderSelection,
        onToolChange: renderViewTools, measure: measureExactly, onHandsOn: toggleHandsOn });
      if (window.CopilotHandsOn && window.CopilotPhysics) {
        state.handsOn = new window.CopilotHandsOn(state.viewer, { load: loadPhysics, notify: toast });
      }
      applyViewPrefs();
      if (window.CopilotProgress) {
        window.CopilotProgress.init({ h, root: els.viewer, projectId: () => (state.project ? state.project.id : null),
          stop: () => (state.busy ? stop() : api("POST", projectUrl(state.project.id, "/stop")).catch((err) => toast(err.message, "error"))) });
      }
    } catch (err) {
      els.viewer.append(h("div", { class: "viewer-message", text: `The 3D view could not start: ${err.message}` }));
    }
  }

  function resetViewer(loading = false) {
    const m = state.mesh;
    clearTimeout(m.timer);
    Object.assign(m, { pid: null, etag: null, again: null, fit: false });
    Object.assign(state.results, { pid: null, etag: null, again: false });
    if (window.CopilotSimulation && state.simReady) window.CopilotSimulation.reset();
    if (!state.viewer) return;
    state.viewer.clear();
    renderSelection([]);
    if (loading) state.viewer.showMessage("Loading the model…", true);
  }

  /** Fetch the model's triangles when they changed (the server answers 304 otherwise). */
  async function refreshMesh(reason) {
    const v = state.viewer;
    const m = state.mesh;
    if (!v || !state.project) return;
    const pid = state.project.id;
    if (m.loading) { m.again = reason; return; }
    m.loading = true;
    const done = window.CopilotProgress ? window.CopilotProgress.watch() : null;
    try {
      const headers = {};
      let url = projectUrl(pid, "/mesh");
      if (m.etag && m.pid === pid) {
        headers["If-None-Match"] = m.etag;
        url += `?base=${encodeURIComponent(m.etag)}`; // leave out the triangles this page has
      }
      const res = await fetch(url, { headers, cache: "no-store" });
      if (!state.project || state.project.id !== pid) return;
      const fit = !!m.fit;  // asked for by a command that changed how much there is to see
      m.fit = false;
      if (res.status === 304) return;
      let data = null;
      if ((res.headers.get("Content-Type") || "").includes("json")) data = await res.json();
      if (!res.ok) throw new Error((data && data.error) || `${res.status} ${res.statusText}`);
      if (!state.project || state.project.id !== pid) return;
      const same = m.pid === pid;
      m.pid = pid;
      m.etag = null; // (all of it again if this one cannot be shown)
      v.load(data, { highlightChanges: same && !fit && reason !== "open" && reason !== "reload" });
      m.etag = res.headers.get("ETag");
      if (fit) v.fit();
      state.results.etag = null; // the model changed: ask whether the last analysis still fits it
      renderObjectsMenu();
      renderTree();  // which nodes are shown in the 3D view (their eye buttons)
      renderRibbon();  // which commands suit the selected objects
    } catch (err) {
      if (state.project && state.project.id === pid && !m.etag) v.showMessage(`The model could not be shown: ${err.message}`);
      else toast(`The 3D view could not be updated: ${err.message}`, "error");
    } finally {
      m.loading = false;
      if (done) done();
      if (m.again) { const again = m.again; m.again = null; refreshMesh(again); }
      // the model may have changed: read the shown properties again, once load() has dropped stale picks and
      // the tree the objects that are gone (a deleted joint changes nothing in the view: this is done first)
      else {
        Promise.resolve(state.tree.asked).then(() => {
          if (!m.loading && state.project && state.project.id === pid) updateProperties(true);
        });
      }
      if (state.project && state.project.id === pid) {
        refreshResults();
        if (window.CopilotSimulation && state.simReady) window.CopilotSimulation.refresh();  // the dynamics run, the studies
      }
    }
  }

  /** The last stress or modal analysis (analyze_stress), coloured on its part in the 3D view; it goes
   *  away when the part changes (the server answers null) and 304 while nothing changed. */
  async function refreshResults() {
    const v = state.viewer;
    const r = state.results;
    if (!v || !state.project) return;
    const pid = state.project.id;
    if (r.loading) { r.again = true; return; }
    r.loading = true;
    try {
      const headers = {};
      if (r.etag && r.pid === pid) headers["If-None-Match"] = r.etag;
      const res = await fetch(projectUrl(pid, "/results"), { headers, cache: "no-store" });
      if (!state.project || state.project.id !== pid || res.status === 304 || !res.ok) return;
      const data = await res.json();
      if (!state.project || state.project.id !== pid) return;
      r.pid = pid;
      r.etag = res.headers.get("ETag");
      v.setResults(data.result || null);
    } catch (err) {
      // the colours are an extra: the model itself is shown either way
    } finally {
      r.loading = false;
      if (r.again) { r.again = false; refreshResults(); }
    }
  }

  // While the copilot works, show its changes as they happen (at most a few times a second).
  function afterTool(name, args) {
    const v = state.viewer;
    if (v && name === "set_view") v.setView(args.view || "fit", args.fit !== false);
    if (v && name === "capture_view" && args.keep_view && args.view && args.view !== "current") v.setView(args.view);
    clearTimeout(state.mesh.timer);
    state.mesh.timer = setTimeout(() => refreshModel("live"), 300);
  }

  function describeSelection(items) {
    return items.map((s) => {
      const els_ = s.elements || [];
      const shown = els_.length > 6 ? `${els_.slice(0, 6).join(", ")} +${els_.length - 6}` : els_.join(", ");
      return `${s.label || s.object}${shown ? `: ${shown}` : ""}`;
    }).join("; ");
  }

  function renderSelection(items) {
    els.selectionChips.textContent = "";
    for (const s of items) {
      els.selectionChips.append(h("li", { class: "chip", title: `${s.label} (${s.object})` },
        h("span", { class: "ctext", text: describeSelection([s]) }),
        h("button", { type: "button", "aria-label": `Remove ${s.label} from the selection`, text: "✕",
          onclick: () => state.viewer.deselectObject(s.object) })));
    }
    els.selection.hidden = !items.length;
    const picked = new Set(items.map((s) => s.object));
    for (const item of els.tree.querySelectorAll("[role=treeitem]")) {
      item.setAttribute("aria-selected", String(picked.has(item.dataset.name)));
    }
    renderRibbon(items);
    updateProperties();
  }

  /** The command ribbon follows the selection, the busy state and what the 3D view shows. */
  function renderRibbon(items) {
    if (window.CopilotRibbon && state.ribbonReady) window.CopilotRibbon.render(items);
  }

  /** After a ribbon command changed the model: show the change, as after a copilot tool call.
   *  `view.fit`: fit the 3D view to the model once it is shown (an assembly exploded or laid out). */
  function afterCommand(view) {
    if (view && view.fit) state.mesh.fit = true;
    refreshModel("live");
    loadProjects();
  }

  /** Objects were shown or hidden in the 3D view (the model does not change). */
  function viewChanged() {
    if (!els.objectsMenu.hidden) renderObjectsMenu();
    renderTree();
    renderRibbon();
  }

  /** Put a request into the message box (the selection goes with it), ready to edit or send. */
  function askCopilot(text) {
    els.input.value = text;
    els.input.focus();
    els.input.setSelectionRange(text.length, text.length);
  }

  /** Simulation in the app (simulation.js): the playback and chart of a dynamics run under the 3D view,
   *  and the saved studies in the sidebar. */
  function wireSimulation() {
    if (!window.CopilotSimulation || !window.CopilotSimMath) return;
    window.CopilotSimulation.init({
      h, api, toast,
      projectId: () => (state.project ? state.project.id : null),
      busy: () => state.busy,
      viewer: () => state.viewer,
      changed: afterCommand,
      showView: () => { if (els.viewerPane.hidden) setViewerCollapsed(false); },
      section: $("#studies"), toggle: $("#studies-toggle"), what: $("#studies-what"), body: $("#studies-body"),
    });
    state.simReady = true;
    if (state.viewer) window.CopilotSimulation.toolsChanged(state.viewer.tools());
  }

  /** The sketch editor (sketch.js): drawing by hand over the 3D view. */
  function wireSketch() {
    if (!window.CopilotSketch) return;
    window.CopilotSketch.init({
      h, api, toast, treeNode, treeRoot: els.tree,
      projectId: () => (state.project ? state.project.id : null),
      viewer: () => state.viewer,
      tree: () => (state.tree.data && state.tree.data.objects) || [],
      changed: afterCommand,
      showView: () => { if (els.viewerPane.hidden) setViewerCollapsed(false); },
    });
  }

  function wireRibbon() {
    if (!window.CopilotRibbon) return;
    window.CopilotRibbon.init({
      root: els.ribbon, api, toast, h,
      projectId: () => (state.project ? state.project.id : null),
      busy: () => state.busy,
      viewer: () => state.viewer,
      info: () => state.info,
      treeNode, treePath,
      tree: () => (state.tree.data && state.tree.data.objects) || [],
      changed: afterCommand, viewChanged, ask: askCopilot,
      toggleHandsOn, showView: () => { if (els.viewerPane.hidden) setViewerCollapsed(false); },
      filesChanged: () => { if (state.project) refreshMeta(state.project.id); },
    });
    state.ribbonReady = true;
  }

  function renderObjectsMenu() {
    const menu = els.objectsMenu;
    menu.textContent = "";
    const list = state.viewer ? state.viewer.list() : [];
    if (!list.length) {
      menu.append(h("div", { class: "empty", text: "No objects to show." }));
      return;
    }
    for (const o of list) {
      const box = h("input", { type: "checkbox" });
      box.checked = o.visible;
      box.addEventListener("change", () => { state.viewer.setVisible(o.name, box.checked); renderTree(); renderRibbon(); });
      const swatch = h("span", { class: "swatch" });
      swatch.style.background = `rgb(${o.color.map((c) => Math.round(c * 255)).join(",")})`;
      menu.append(h("label", { title: o.name }, box, swatch, h("span", { class: "oname", text: o.label })));
    }
  }

  // -- the environment the model is shown in: ready-made ones, or one the user describes to the copilot --
  function renderEnvMenu() {
    const menu = els.envMenu;
    menu.textContent = "";
    const now = state.viewer ? state.viewer.tools() : { environment: "plain", environmentName: "Plain" };
    const item = (label, hint, checked, run) => {
      const b = h("button", { type: "button", role: "menuitemradio", "aria-checked": String(checked), title: hint || "" },
        h("span", { text: label }), h("span", { class: "hint", text: checked ? "✓" : "" }));
      b.addEventListener("click", () => { closeMenus(); run(); });
      menu.append(b);
    };
    for (const e of ((state.info.commands || {}).environments || [])) {
      const b = h("button", { type: "button", role: "menuitemradio", "aria-checked": String(e.id === now.environment),
        title: e.summary || "" });
      const dots = h("span", { class: "env-dots" });
      for (const c of e.colors || []) {
        const dot = h("span", {});
        dot.style.background = `rgb(${c.map((x) => Math.round(x * 255)).join(",")})`;
        dots.append(dot);
      }
      b.append(h("span", { class: "env-name" }, dots, h("span", { text: e.name })),
        h("span", { class: "hint", text: e.id === now.environment ? "✓" : "" }));
      b.addEventListener("click", () => { closeMenus(); setEnvironment(e.id, e.name); });
      menu.append(b);
    }
    if (now.environment === "custom") item(now.environmentName, "The environment you described", true, () => {});
    menu.append(h("hr", {}));
    item("Describe your own…", "Tell the copilot what the surroundings should look like", false,
      () => askCopilot("Set up the environment: "));
  }

  async function setEnvironment(id, name) {
    if (!state.project) return;
    if (state.busy) { toast("Wait until the copilot has finished.", "info"); return; }
    const pid = state.project.id;
    try {
      const res = await api("POST", projectUrl(pid, "/command"), { tool: "set_environment", args: { preset: id } });
      if (res.changed && state.project && state.project.id === pid) afterCommand();
      toast(`Environment: ${name}.`, "ok", 2500);
    } catch (err) { toast(err.message, "error"); }
  }

  function setViewerCollapsed(collapsed) {
    els.workspace.classList.toggle("viewer-collapsed", collapsed);
    els.viewerPane.hidden = collapsed;
    els.viewerExpand.hidden = !collapsed;
    try { localStorage.setItem("openfillet.viewer-collapsed", collapsed ? "1" : ""); } catch (_) { /* private mode */ }
  }

  // -- the 3D view's tools: grid, perspective, section plane, measuring (viewer.js) -------------------
  const VIEW_PREFS = "openfillet.view";

  const VIEW_HINT = els.viewerHint.textContent;
  const HANDS_ON_HINT = "Hands-on: drag a part to lift it, push it or move it on its joint · Scroll while you hold it: nearer or farther · "
    + "Drag elsewhere: orbit · Right-drag: pan · Esc: leave (every part goes back; the model does not change)";

  /** The toolbar's buttons follow the view (Esc or the view's own panels can turn tools off). */
  function renderViewTools(t) {
    els.gridBtn.setAttribute("aria-pressed", String(t.grid));
    els.perspBtn.setAttribute("aria-pressed", String(t.projection === "perspective"));
    els.sectionBtn.setAttribute("aria-pressed", String(t.section));
    els.measureBtn.setAttribute("aria-pressed", String(t.measure));
    els.handsonBtn.setAttribute("aria-pressed", String(!!t.handsOn));
    els.viewerHint.textContent = t.handsOn ? HANDS_ON_HINT : VIEW_HINT;
    if (window.CopilotSimulation && state.simReady) window.CopilotSimulation.toolsChanged(t); // before the return below
    // an environment shows the model as a picture would: without edge lines and without the grid
    const plain = t.environment === "plain";
    for (const [b, what] of [[els.edgesBtn, "Show or hide edges"], [els.gridBtn, "Show or hide the grid on the XY plane (G)"]]) {
      b.disabled = !plain;
      b.title = plain ? what : `${what}: in the Plain environment (this one is ${t.environmentName})`;
    }
    els.envBtn.classList.toggle("on", !plain);
    if (!els.envMenu.hidden) renderEnvMenu();
    if (t.handsOn) return; // hands-on mode looks in perspective while it is on: not what the user chose
    try { localStorage.setItem(VIEW_PREFS, JSON.stringify({ grid: t.grid, projection: t.projection })); } catch (_) { /* private mode */ }
  }

  /** What hands-on mode (handson.js) needs to know about the open model: masses, outlines, joints. */
  function loadPhysics() {
    if (!state.project) throw new Error("no project is open");
    return api("GET", projectUrl(state.project.id, "/physics"));
  }

  function toggleHandsOn() {
    if (!state.handsOn) { toast("Hands-on mode is not available in this browser.", "error"); return; }
    if (els.viewerPane.hidden) setViewerCollapsed(false);
    state.handsOn.toggle();
  }

  function applyViewPrefs() {
    let prefs = {};
    try { prefs = JSON.parse(localStorage.getItem(VIEW_PREFS) || "{}") || {}; } catch (_) { /* ignore */ }
    if (prefs.grid === false) state.viewer.setGrid(false);
    if (prefs.projection === "perspective") state.viewer.setProjection("perspective");
    renderViewTools(state.viewer.tools());
  }

  /** Exact values for the view's measurements: FreeCAD's measure tool, as the ribbon's Measure runs it. */
  async function measureExactly(args) {
    if (!state.project) throw new Error("no project is open");
    if (state.busy) throw new Error("the copilot is working");
    const res = await api("POST", projectUrl(state.project.id, "/command"), { tool: "measure", args });
    return res.result;
  }

  function wireViewTools() {
    const v = () => state.viewer;
    const showView = () => { if (els.viewerPane.hidden) setViewerCollapsed(false); };
    els.gridBtn.addEventListener("click", () => { if (v()) v().setGrid(!v().tools().grid); });
    els.perspBtn.addEventListener("click", () => {
      if (v()) v().setProjection(v().tools().projection === "perspective" ? "orthographic" : "perspective");
    });
    els.sectionBtn.addEventListener("click", () => { if (v()) { showView(); v().setSection(!v().tools().section); } });
    els.measureBtn.addEventListener("click", () => { if (v()) { showView(); v().setMeasure(!v().tools().measure); } });
    els.handsonBtn.addEventListener("click", () => { if (v()) toggleHandsOn(); });
  }

  function setFilesCollapsed(collapsed, focus, remember = true) {
    els.workspace.classList.toggle("files-collapsed", collapsed);
    els.filesPane.hidden = collapsed;
    els.filesExpand.hidden = !collapsed;
    els.filesCollapse.setAttribute("aria-expanded", String(!collapsed));
    els.filesExpand.setAttribute("aria-expanded", String(!collapsed));
    // keep keyboard focus on the control that replaced the one just clicked
    if (focus) (collapsed ? els.filesExpand : els.filesCollapse).focus();
    if (!remember) return;
    try { localStorage.setItem("openfillet.files-collapsed", collapsed ? "1" : ""); } catch (_) { /* private mode */ }
  }

  function wireViewer() {
    let collapsed = false;
    try { collapsed = localStorage.getItem("openfillet.viewer-collapsed") === "1"; } catch (_) { /* ignore */ }
    setViewerCollapsed(collapsed);
    els.viewerCollapse.addEventListener("click", () => setViewerCollapsed(true));
    els.viewerExpand.addEventListener("click", () => setViewerCollapsed(false));
    for (const b of document.querySelectorAll(".view-buttons [data-view]")) {
      b.addEventListener("click", () => { if (state.viewer) state.viewer.setView(b.dataset.view); });
    }
    els.edgesBtn.addEventListener("click", () => {
      const on = els.edgesBtn.getAttribute("aria-pressed") !== "true";
      els.edgesBtn.setAttribute("aria-pressed", String(on));
      if (state.viewer) state.viewer.setEdges(on);
    });
    els.objectsBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      renderObjectsMenu();
      const open = els.objectsMenu.hidden;
      closeMenus();
      if (open) { els.objectsMenu.hidden = false; els.objectsBtn.setAttribute("aria-expanded", "true"); }
    });
    els.objectsMenu.addEventListener("click", (e) => e.stopPropagation());
    els.envBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      renderEnvMenu();
      toggleMenu(els.envBtn, els.envMenu);
    });
    els.envMenu.addEventListener("click", (e) => e.stopPropagation());
    els.selectionClear.addEventListener("click", () => { if (state.viewer) state.viewer.clearSelection(); });
  }

  /** The 3D view and the design tree follow the model. */
  function refreshModel(reason) {
    refreshTree();
    refreshMesh(reason);
    if (window.CopilotHistory) window.CopilotHistory.changed();  // Undo/Redo and the version history
    if (window.CopilotBuild) window.CopilotBuild.modelChanged();  // the assemblies' joints
  }

  // ------------------------------------------------------------------
  // design tree: the open project's objects in the sidebar, nested as in FreeCAD's model tree
  // (a Body holds its features, a Pad its sketch, a Cut its base and tool). Clicking a node selects
  // the whole object for the next message, the way picking a face in the 3D view does.
  // ------------------------------------------------------------------
  const SVG_NS = "http://www.w3.org/2000/svg";
  const CHEVRON = '<path d="M6 3.5 10.5 8 6 12.5"/>';
  const EYE = '<path d="M1.5 8S3.9 3.6 8 3.6 14.5 8 14.5 8 12.1 12.4 8 12.4 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/>';
  const EYE_OFF = `${EYE}<path d="M2.6 13.4 13.4 2.6"/>`;
  const CUBE = '<path d="M8 1.8 14 5v6l-6 3.2L2 11V5z"/><path d="M2 5l6 3.2L14 5M8 8.2v6"/>';
  // one per icon name from openfillet/scene/tree.py; constant markup, 16 x 16
  const TREE_ICONS = {
    body: CUBE,
    part: '<path d="M1.8 8.2h5.4v5.9H1.8zM8.8 8.2h5.4v5.9H8.8zM5.3 2h5.4v6.2H5.3z"/>',
    folder: '<path d="M1.8 4.3c0-.6.4-1 1-1h3.3l1.6 1.6h5.5c.6 0 1 .4 1 1v6.8c0 .6-.4 1-1 1H2.8c-.6 0-1-.4-1-1z"/>',
    sketch: '<path d="M2 12.2 5.6 5l3.6 4.3 4.7-6.8"/><path d="M2 14.3h12"/>',
    add: '<path d="M2.5 9.6h11v4.6h-11zM8 7.4V1.8M5.6 4.2 8 1.8l2.4 2.4"/>',
    cut: '<path d="M1.8 4h4.1v3.8h4.2V4h4.1v10.1H1.8z"/>',
    boolean: '<circle cx="6" cy="8" r="4.2"/><circle cx="10" cy="8" r="4.2"/>',
    dressup: '<path d="M2.5 14V9a6.5 6.5 0 0 1 6.5-6.5h5"/><path d="M6.2 14v-3.7a4 4 0 0 1 4-4H14" opacity=".5"/>',
    pattern: '<path d="M2.3 2.3h4.4v4.4H2.3zM9.3 2.3h4.4v4.4H9.3zM2.3 9.3h4.4v4.4H2.3zM9.3 9.3h4.4v4.4H9.3z"/>',
    primitive: CUBE,
    solid: `<path class="fill" d="M8 1.8 14 5v6l-6 3.2L2 11V5z"/>${CUBE}`,
    mesh: '<path d="M8 1.8 14.2 13.6H1.8zM4.9 7.7h6.2M8 13.6 4.9 7.7M8 13.6l3.1-5.9"/>',
    link: '<path d="M6.6 9.4 9.4 6.6M7.2 4.5l1.3-1.3a2.7 2.7 0 0 1 3.8 3.8L11 8.3M8.8 11.5l-1.3 1.3a2.7 2.7 0 0 1-3.8-3.8L5 7.7"/>',
    drawing: '<path d="M3.5 1.8h6l3 3v9.4h-9z"/><path d="M9.5 1.8v3h3M5.6 8.4h4.8M5.6 11h4.8"/>',
    sheet: '<path d="M2 3h12v10H2zM2 6.4h12M2 9.7h12M6 3v10M10 3v10"/>',
    datum: '<path d="M4.6 3.8h9.6l-2.8 8.4H1.8z"/>',
    joint: '<circle cx="4.6" cy="11.4" r="2.4"/><circle cx="11.4" cy="4.6" r="2.4"/><path d="M6.3 9.7l3.4-3.4"/>',
    object: '<circle cx="8" cy="8" r="3.2"/>',
  };

  function svgIcon(markup, cls = "") {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("aria-hidden", "true");
    if (cls) svg.setAttribute("class", cls);
    svg.innerHTML = markup; // constants above, never model data
    return svg;
  }

  function resetTree() {
    Object.assign(state.tree, { pid: null, etag: null, data: null, error: "" });
    renderTree();
  }

  function setTreeHidden(hidden) {
    state.tree.hidden = hidden;
    try { localStorage.setItem("openfillet.tree-hidden", hidden ? "1" : ""); } catch (_) { /* private mode */ }
    renderProjects();
  }

  /** Fetch the design tree when it changed (the server answers 304 otherwise). */
  /** Read the design tree again. Resolves when it is up to date. */
  function refreshTree() {
    const t = state.tree;
    if (!state.project) return Promise.resolve();
    if (t.loading) { t.again = true; return t.asked; }
    t.loading = true;
    t.asked = readTree();
    return t.asked;
  }

  async function readTree() {
    const t = state.tree;
    const pid = state.project.id;
    try {
      const headers = {};
      if (t.etag && t.pid === pid) headers["If-None-Match"] = t.etag;
      const res = await fetch(projectUrl(pid, "/tree"), { headers, cache: "no-store" });
      if (!state.project || state.project.id !== pid || res.status === 304) return;
      let data = null;
      if ((res.headers.get("Content-Type") || "").includes("json")) data = await res.json();
      if (!res.ok) throw new Error((data && data.error) || `${res.status} ${res.statusText}`);
      if (!state.project || state.project.id !== pid) return;
      Object.assign(t, { pid, etag: res.headers.get("ETag"), data, error: "" });
      showNotices(data.notices);
      pruneSelection();
      renderTree();
      renderRibbon();  // objects picked in the tree: their types
    } catch (err) {
      // keep showing the last tree; say so only when there is none yet
      if (state.project && state.project.id === pid && t.pid !== pid) { t.error = err.message; renderTree(); }
    } finally {
      t.loading = false;
      if (t.again) { t.again = false; await refreshTree(); }
    }
  }

  function walkTree(fn) {
    const walk = (list) => { for (const n of list) { fn(n); walk(n.children || []); } };
    walk((state.tree.data && state.tree.data.objects) || []);
  }

  function treeNode(name) {
    let found = null;
    walkTree((n) => { if (!found && n.name === name) found = n; });
    return found;
  }

  /** The nodes above an object in the design tree, outermost first ([] at the top or when not found). */
  function treePath(name) {
    const trail = [];
    const walk = (list) => {
      for (const n of list) {
        if (n.name === name) return true;
        trail.push(n);
        if (walk(n.children || [])) return true;
        trail.pop();
      }
      return false;
    };
    walk((state.tree.data && state.tree.data.objects) || []);
    return trail;
  }

  /** Objects picked in the tree stay selected while they exist; drop the ones that were deleted. */
  function pruneSelection() {
    const v = state.viewer;
    if (!v || !state.tree.data) return;
    const names = new Set(v.list().map((o) => o.name));
    walkTree((n) => names.add(n.name));
    for (const s of v.selection()) if (!names.has(s.object)) v.deselectObject(s.object);
  }

  function treeExpanded(node) {
    const toggled = state.tree.toggled.get(state.tree.pid);
    return !!node.group !== !!(toggled && toggled.has(node.name)); // containers start open, features closed
  }

  function renderTree() {
    const box = els.tree;
    const focused = box.contains(document.activeElement) ? document.activeElement.closest("[role=treeitem]") : null;
    const focusName = focused ? focused.dataset.name : null;
    box.textContent = "";
    const t = state.tree;
    if (!state.project) return;
    if (t.pid !== state.project.id || !t.data || !t.data.objects.length) {
      const text = t.pid === state.project.id ? "No objects yet."
        : t.error ? `The design tree could not be loaded: ${t.error}` : "Loading…";
      box.append(h("p", { class: "tree-note muted small", text }));
      return;
    }
    const v = state.viewer;
    const shown = new Map(v ? v.list().map((o) => [o.name, o.visible]) : []);
    const picked = new Set(v ? v.selection().map((s) => s.object) : []);
    const tree = h("ul", { class: "tree", role: "tree", "aria-label": `Design tree of ${state.project.name}`,
      "aria-multiselectable": "true" });
    const build = (nodes, parent, depth) => {
      for (const n of nodes) {
        const kids = n.children || [];
        const open = kids.length > 0 && treeExpanded(n);
        const notes = [n.visible ? "" : "hidden", n.error ? "has an error" : ""].filter(Boolean);
        const row = h("div", { class: `tree-row${n.visible ? "" : " off"}${n.error ? " error" : ""}`,
          title: `${n.label}${n.label !== n.name ? ` (${n.name})` : ""} · ${n.type}${notes.length ? ` · ${notes.join(", ")}` : ""}` },
        kids.length ? svgIcon(CHEVRON, "twisty") : h("span", { class: "twisty" }),
        svgIcon(TREE_ICONS[n.icon] || TREE_ICONS.object, `ticon ti-${n.icon in TREE_ICONS ? n.icon : "object"}`),
        h("span", { class: "tlabel", text: n.label }),
        n.error ? h("span", { class: "tbadge", text: "!" }) : null);
        row.style.paddingLeft = `${2 + depth * 14}px`;
        if (window.CopilotEdit) window.CopilotEdit.decorateTreeRow(row, n);  // suppressed; move, suppress buttons
        if (shown.has(n.name)) {
          const on = shown.get(n.name);
          row.append(h("button", { type: "button", class: "teye", tabindex: "-1", "aria-pressed": String(on),
            title: on ? "Hide in the 3D view (the model does not change)" : "Show in the 3D view",
            "aria-label": `Show ${n.label} in the 3D view` }, svgIcon(on ? EYE : EYE_OFF)));
        }
        const item = h("li", { role: "treeitem", tabindex: "-1", "data-name": n.name, "aria-level": String(depth + 1),
          "aria-expanded": kids.length ? String(open) : null, "aria-selected": String(picked.has(n.name)) }, row);
        if (open) {
          const group = h("ul", { role: "group" });
          build(kids, group, depth + 1);
          item.append(group);
        }
        parent.append(item);
      }
    };
    build(t.data.objects, tree, 0);
    box.append(tree);
    // one item takes part in the Tab order: the focused one, else the first selected, else the first
    const items = [...tree.querySelectorAll("[role=treeitem]")];
    const target = items.find((x) => x.dataset.name === focusName)
      || items.find((x) => x.getAttribute("aria-selected") === "true") || items[0];
    target.tabIndex = 0;
    if (focused) target.focus({ preventScroll: true });
  }

  function toggleTreeNode(name) {
    const t = state.tree;
    let toggled = t.toggled.get(t.pid);
    if (!toggled) t.toggled.set(t.pid, (toggled = new Set()));
    if (!toggled.delete(name)) toggled.add(name);
    renderTree();
  }

  function treeSelect(name, additive) {
    if (!state.viewer) return;
    const n = treeNode(name);
    state.viewer.selectObject(name, n ? n.label : name, additive);
  }

  function toggleTreeEye(name) {
    const v = state.viewer;
    const o = v && v.list().find((x) => x.name === name);
    if (!o) return;
    v.setVisible(name, !o.visible);
    renderTree();
    renderRibbon();
  }

  function focusTreeItem(item) {
    for (const x of els.tree.querySelectorAll('[role=treeitem][tabindex="0"]')) x.tabIndex = -1;
    item.tabIndex = 0;
    item.focus();
    item.scrollIntoView({ block: "nearest" });
  }

  /** Keys of the WAI-ARIA tree pattern; Enter or Space selects (with Shift or Ctrl: adds). */
  function treeKey(e) {
    const item = e.target.closest("[role=treeitem]");
    if (!item || e.altKey) return;
    const items = [...els.tree.querySelectorAll("[role=treeitem]")]; // closed nodes' children are not rendered
    const i = items.indexOf(item);
    const name = item.dataset.name;
    const expanded = item.getAttribute("aria-expanded");
    let next = null;
    switch (e.key) {
      case "ArrowDown": next = items[i + 1]; break;
      case "ArrowUp": next = items[i - 1]; break;
      case "Home": next = items[0]; break;
      case "End": next = items[items.length - 1]; break;
      case "ArrowRight":
        if (expanded === "false") { e.preventDefault(); toggleTreeNode(name); return; }
        if (expanded === "true") next = items[i + 1];
        break;
      case "ArrowLeft":
        if (expanded === "true") { e.preventDefault(); toggleTreeNode(name); return; }
        next = item.parentElement.closest("[role=treeitem]");
        break;
      case "Enter":
      case " ":
        e.preventDefault();
        treeSelect(name, e.shiftKey || e.ctrlKey || e.metaKey);
        return;
      default:
        return;
    }
    e.preventDefault();
    if (next) focusTreeItem(next);
  }

  function wireTree() {
    try { state.tree.hidden = localStorage.getItem("openfillet.tree-hidden") === "1"; } catch (_) { /* ignore */ }
    els.tree.addEventListener("click", (e) => {
      const item = e.target.closest("[role=treeitem]");
      if (!item) return;
      const name = item.dataset.name;
      if (e.target.closest(".teye")) toggleTreeEye(name);
      else if (e.target.closest(".twisty") && item.hasAttribute("aria-expanded")) toggleTreeNode(name);
      else treeSelect(name, e.shiftKey || e.ctrlKey || e.metaKey);
    });
    els.tree.addEventListener("keydown", treeKey);
    // pointing at a node lights its object up in the 3D view
    els.tree.addEventListener("mouseover", (e) => {
      const item = e.target.closest("[role=treeitem]");
      if (state.viewer) state.viewer.hoverObject(item ? item.dataset.name : null);
    });
    els.tree.addEventListener("mouseleave", () => { if (state.viewer) state.viewer.hoverObject(null); });
  }

  // ------------------------------------------------------------------
  // Properties panel: what was clicked last, in the 3D view or the design tree, with its properties
  // (openfillet/scene/properties.py), under the tree as in FreeCAD. It shows while something is selected.
  // ------------------------------------------------------------------
  /** Show the properties of the current pick; ``refetch`` reads them again (the model changed). */
  function updateProperties(refetch = false) {
    const p = state.props;
    const cur = state.viewer && state.project ? state.viewer.current() : null;
    if (!cur) {
      Object.assign(p, { key: "", data: null, error: "", loading: false });
      p.seq += 1; // answers on their way are for a pick that is gone
      els.props.hidden = true;
      return;
    }
    const pid = state.project.id;
    const key = JSON.stringify([pid, cur.object, cur.element]);
    if (key !== p.key) {
      Object.assign(p, { key, data: null, error: "" });
      if (window.CopilotEdit) window.CopilotEdit.reset();
      refetch = true;
    }
    if (els.props.hidden) {
      els.props.hidden = false;
      // the panel takes room from the tree: keep the picked node in sight
      const item = els.tree.querySelector('[role=treeitem][aria-selected="true"]');
      if (item) item.scrollIntoView({ block: "nearest" });
    }
    renderProperties();
    if (refetch) fetchProperties(pid, cur, key);
  }

  async function fetchProperties(pid, cur, key) {
    const p = state.props;
    const seq = ++p.seq;
    p.loading = true;
    const slow = setTimeout(() => { if (p.seq === seq) renderProperties(); }, 200); // "Loading…" only when slow
    let query = `?object=${encodeURIComponent(cur.object)}`;
    if (cur.element) query += `&element=${encodeURIComponent(cur.element)}`;
    try {
      const data = await api("GET", projectUrl(pid, `/properties${query}`));
      if (p.seq === seq && p.key === key) Object.assign(p, { data, error: "" });
    } catch (err) {
      if (p.seq === seq && p.key === key) Object.assign(p, { data: null, error: err.message });
    } finally {
      clearTimeout(slow);
      if (p.seq === seq) { p.loading = false; renderProperties(); }
    }
  }

  function renderProperties() {
    const p = state.props;
    const v = state.viewer;
    const cur = v ? v.current() : null;
    if (!cur) return;
    const d = p.data;
    const what = `${d ? d.label : cur.label}${cur.element ? `: ${cur.element}` : ""}`;
    els.props.classList.toggle("collapsed", p.collapsed);
    els.propsToggle.setAttribute("aria-expanded", String(!p.collapsed));
    els.propsToggle.title = p.collapsed ? "Show the properties" : "Hide the properties";
    els.propsWhat.textContent = p.collapsed ? what : "";
    els.propsBody.hidden = p.collapsed;
    const body = els.propsBody;
    const scroll = body.scrollTop;
    body.textContent = "";
    if (p.collapsed) return;

    const icon = d && d.icon in TREE_ICONS ? d.icon : "object";
    const nameEl = h("div", { class: "props-name", text: d ? d.label : cur.label, title: `Internal name: ${cur.object}` });
    body.append(h("div", { class: "props-object" },
      svgIcon(TREE_ICONS[icon], `ticon ti-${icon}`),
      h("div", { class: "props-titles" },
        nameEl,
        d ? h("div", { class: "props-type", text: d.type }) : null)));
    if (window.CopilotEdit) window.CopilotEdit.decorateTitle(nameEl, d);  // rename
    if (d && d.error) body.append(h("p", { class: "props-error", role: "status", text: d.error }));
    const count = v.selection().reduce((n, s) => n + Math.max(1, s.elements.length), 0);
    if (count > 1) {
      body.append(h("p", { class: "props-note muted small", text: `Showing the last of ${count} selected items.` }));
    }
    if (!d) {
      const note = p.error ? `No properties: ${p.error}` : p.loading ? "Loading…" : "";
      if (note) body.append(h("p", { class: "props-note muted small", text: note }));
      return;
    }
    for (const sec of d.sections) {
      const rows = h("dl", { class: "props-rows" });
      for (const r of sec.rows) {
        const dd = h("dd", {}, document.createTextNode(r.value),
          r.expression ? h("span", { class: "props-expr", title: "Set by an expression", text: r.expression }) : null);
        if (r.edit && window.CopilotEdit) window.CopilotEdit.decorateValue(dd, r, d);  // editable properties
        rows.append(h("dt", { title: r.detail || r.name, text: r.name }), dd);
      }
      const details = h("details", { class: "props-section", "data-id": sec.id },
        h("summary", {}, svgIcon(CHEVRON), h("span", { text: sec.title })), rows);
      details.open = !p.closed.has(sec.id);
      details.addEventListener("toggle", () => {
        if (details.open) p.closed.delete(sec.id); else p.closed.add(sec.id);
        try { localStorage.setItem("openfillet.props-closed", JSON.stringify([...p.closed])); } catch (_) { /* private mode */ }
      });
      body.append(details);
    }
    body.scrollTop = scroll;  // reading the same pick again (the model changed) keeps the place
  }

  /** Editing properties in place, and the design tree's feature buttons (propedit.js). */
  function wireEdit() {
    if (!window.CopilotEdit) return;
    window.CopilotEdit.init({
      api, toast, h, treeNode, treePath,
      projectId: () => (state.project ? state.project.id : null),
      busy: () => state.busy,
      changed: afterCommand,
      redraw: renderProperties,
    });
  }

  function wireProperties() {
    const p = state.props;
    try {
      p.collapsed = localStorage.getItem("openfillet.props-collapsed") === "1";
      const closed = JSON.parse(localStorage.getItem("openfillet.props-closed") || "[]");
      if (Array.isArray(closed)) p.closed = new Set(closed.filter((x) => typeof x === "string"));
    } catch (_) { /* private mode, or not JSON */ }
    els.propsToggle.addEventListener("click", () => {
      p.collapsed = !p.collapsed;
      try { localStorage.setItem("openfillet.props-collapsed", p.collapsed ? "1" : ""); } catch (_) { /* private mode */ }
      renderProperties();
    });
  }

  // ------------------------------------------------------------------
  // search (Ctrl+K): the app's commands, what the copilot can do, models, projects, the open model's
  // objects and its files. search.js matches and shows them; here is what each one is and does.
  // ------------------------------------------------------------------
  const MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

  async function loadFeatures() {
    try {
      const { features } = await api("GET", "/api/features");
      if (JSON.stringify(features) === JSON.stringify(state.features)) return;
      state.features = features;
    } catch (_) {
      return; // the search still finds the commands
    }
    if (window.CopilotSearch) window.CopilotSearch.refresh();
  }

  function openSearch() {
    if (!window.CopilotSearch) return;
    closeMenus();
    window.CopilotSearch.open();
    loadFeatures(); // Settings may have turned tools on or off
  }

  /** Put text in the message box for the user to finish and send (nothing is sent). */
  function writeToCopilot(text) {
    const box = els.input;
    const draft = box.value.replace(/\s+$/, "");
    box.value = draft ? `${draft}\n${text}` : text;
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
    box.scrollTop = box.scrollHeight;
    box.classList.remove("flash");
    void box.offsetWidth; // restart the animation
    box.classList.add("flash");
  }

  async function openToolSettings(names) {
    await openSettings("behaviour");
    const title = $("#st-tools-title");
    if (title && title.offsetParent) title.scrollIntoView({ block: "start" });
    if (names && names.length) toast(`Turn on ${names.join(" and ")} under “Tools the copilot may use”, then save.`, "info", 8000);
  }

  function treeAncestors(name) {
    const path = [];
    const find = (list) => list.some((n) => {
      if (n.name === name) return true;
      path.push(n);
      if (find(n.children || [])) return true;
      path.pop();
      return false;
    });
    return find((state.tree.data && state.tree.data.objects) || []) ? path : [];
  }

  /** An object found by the search: select it for the next message and show it in the design tree. */
  function findObject(name) {
    const n = treeNode(name);
    if (!n) return;
    const t = state.tree;
    let toggled = t.toggled.get(t.pid);
    if (!toggled) t.toggled.set(t.pid, (toggled = new Set()));
    for (const a of treeAncestors(name)) {
      if (!treeExpanded(a) && !toggled.delete(a.name)) toggled.add(a.name);
    }
    const v = state.viewer;
    if (v) {
      const sel = v.selection();
      const only = sel.length === 1 && sel[0].object === name && !(sel[0].elements || []).length;
      if (!only) v.selectObject(name, n.label, false);  // the tree's click would deselect it
    }
    renderTree();
    const item = [...els.tree.querySelectorAll("[role=treeitem]")].find((x) => x.dataset.name === name);
    if (item) {
      item.scrollIntoView({ block: "nearest" });
      const row = item.querySelector(".tree-row");
      row.classList.remove("flash");
      void row.offsetWidth;
      row.classList.add("flash");
    }
    if (!v) toast("The 3D view is not available, so objects cannot be selected.", "error");
    els.input.focus();
  }

  function openFile(f) {
    const href = projectUrl(state.project.id, `/files/${encodePath(f.name)}`);
    if (extOf(f.name) === ".svg") { previewFile(f, href); return; }
    const a = h("a", { href, download: f.name.split("/").pop() });
    document.body.append(a);
    a.click();
    a.remove();
  }

  function searchItems() {
    const p = state.project;
    const v = state.viewer;
    const items = [];
    const needProject = p ? "" : "Open a project first";
    const cmd = (id, title, run, more = {}) => items.push({ id: `cmd:${id}`, group: "Commands", title, run, ...more });
    const projectCmd = (id, title, run, more = {}) => cmd(id, title, run, { disabled: needProject, ...more });

    // -- commands ------------------------------------------------------------------------------
    cmd("new-project", "New project", () => openDialog("create"), {
      detail: "A project holds one model, its files and a conversation", keywords: ["create", "add", "start", "make"] });
    projectCmd("upload", "Upload files…", () => els.fileInput.click(), {
      detail: "Add STEP, IGES, STL, OBJ, FreeCAD, DXF or SVG files to the model",
      keywords: ["add", "import", "open", "attach", "file", "step", "stl", "iges", "obj", "fcstd", "dxf", "svg"] });
    for (const f of state.info.formats || []) {
      const isDefault = p && (p.default_format || "step") === f.id;
      projectCmd(`download-${f.id}`, `Download ${f.label}`, () => downloadModel(f.id), {
        detail: `The current model as a ${f.ext} file${isDefault ? " (the Download button’s format)" : ""}`,
        keywords: ["download", "export", "save", f.id, f.ext.slice(1)], searchOnly: !isDefault });  // one in the list
    }
    projectCmd("message", "Write to the copilot", () => els.input.focus(), {
      detail: "Go to the message box", keywords: ["chat", "ask", "message", "prompt", "type", "input", "composer"] });
    projectCmd("undo", "Undo", undoTurn, {
      detail: "The last change to the model: the copilot’s last reply, a toolbar command or an added file",
      keywords: ["undo", "revert", "back", "rollback", "turn"], kbd: MAC ? "⌘Z" : "Ctrl Z",
      disabled: needProject || (state.busy ? "The copilot is working" : "") });
    if (window.CopilotHistory) {
      const hist = window.CopilotHistory;
      projectCmd("redo", "Redo", () => hist.redo(), {
        detail: "The change Undo took back", keywords: ["redo", "again", "forward"], kbd: MAC ? "⇧⌘Z" : "Ctrl Y",
        disabled: needProject || (state.busy ? "The copilot is working" : (hist.canRedo() ? "" : "Nothing to redo")) });
      projectCmd("history", "Version history…", () => hist.openHistory(), {
        detail: "Every version of the model: restore or download one",
        keywords: ["history", "versions", "restore", "revert", "snapshot", "earlier", "previous", "backup"] });
      projectCmd("conversations", "Conversations…", () => hist.openConversations(), {
        detail: "Reopen, rename or delete earlier conversations of this project",
        keywords: ["chats", "conversations", "archive", "old", "previous", "reopen", "history"] });
    }
    if (window.CopilotSketch) {
      for (const plane of ["XY", "XZ", "YZ"]) {
        projectCmd(`sketch-${plane}`, `New sketch on ${plane}`, () => window.CopilotSketch.open({ plane }), {
          detail: "Draw lines, rectangles, circles, arcs and slots by hand", searchOnly: plane !== "XY",
          keywords: ["sketch", "draw", "drawing", "editor", "profile", "line", "rectangle", "circle", "2d"],
          disabled: needProject || (window.CopilotSketch.active() ? "A sketch is open" : "") });
      }
    }
    projectCmd("stop", "Stop the copilot", stop, {
      detail: "Cancel its reply", keywords: ["cancel", "halt", "abort", "interrupt"],
      disabled: needProject || (state.busy ? "" : "The copilot is not working") });
    projectCmd("reset", "New conversation", () => projectAction("reset"), {
      detail: "Start the chat over (this one is kept); the model and its files stay",
      keywords: ["reset", "clear", "chat", "start over", "fresh"] });
    projectCmd("compact", "Compact the conversation", () => projectAction("compact"), {
      detail: "Summarize older turns for the model; the conversation here stays complete",
      keywords: ["summarize", "context", "tokens", "shorten", "long"],
      disabled: needProject || (state.busy ? "The copilot is working" : "") });
    projectCmd("edit", "Rename or describe the project…", () => projectAction("edit"), {
      keywords: ["rename", "edit", "name", "description", "title"] });
    projectCmd("export", "Export the project…", () => exportProject(true), {
      detail: "The whole project in one .ofproj file: model, files, conversations and versions",
      keywords: ["export", "backup", "archive", "save", "share", "move", "ofproj", "zip"] });
    projectCmd("export-small", "Export the project without its version history", () => exportProject(false), {
      detail: "A smaller .ofproj file: the current model, files and conversations",
      keywords: ["export", "backup", "archive", "share", "ofproj", "small", "history"], searchOnly: true });
    cmd("import-project", "Import a project…", () => els.importInput.click(), {
      detail: "Open a project exported from OpenFillet (.ofproj) as a new project",
      keywords: ["import", "open", "restore", "backup", "archive", "load", "ofproj"] });
    projectCmd("delete", "Delete the project…", () => projectAction("delete"), {
      detail: "With its model, files and conversation", keywords: ["remove", "trash", "erase"] });

    if (window.CopilotBuild) {  // shapes, join and cut, moving, mates: as the ribbon offers them now
      for (const c of window.CopilotBuild.searchCommands()) {
        projectCmd(c.id, c.title, c.run, { detail: c.detail, keywords: c.keywords, disabled: needProject || c.why || "" });
      }
    }

    // the 3D view
    const noView = needProject || (v ? "" : "The 3D view is not available");
    const showView = () => { if (els.viewerPane.hidden) setViewerCollapsed(false); };
    const VIEWS = [["fit", "Fit the model in the view", "F"], ["iso", "Isometric", "0"], ["front", "Front", "1"],
      ["top", "Top", "2"], ["right", "Right", "3"], ["back", "Back", "4"], ["bottom", "Bottom", "5"], ["left", "Left", "6"]];
    for (const [id, label, key] of VIEWS) {
      cmd(`view-${id}`, id === "fit" ? label : `${label} view`, () => { showView(); v.setView(id); }, {
        detail: "3D view", keywords: ["view", "camera", "orientation", "look", "standard", ...(id === "fit" ? ["zoom all"] : [])],
        kbd: key, disabled: noView });
    }
    const edgesOn = els.edgesBtn.getAttribute("aria-pressed") === "true";
    cmd("edges", edgesOn ? "Hide edges" : "Show edges", () => { showView(); els.edgesBtn.click(); }, {
      detail: "3D view", keywords: ["edges", "lines", "wireframe", "outline", "toggle"], disabled: noView });
    cmd("show-all", "Show every object", () => {
      showView();
      for (const o of v.list()) if (!o.visible) v.setVisible(o.name, true);
      renderObjectsMenu();
      renderTree();
    }, { detail: "In the 3D view (the model does not change)", keywords: ["unhide", "visible", "objects", "reveal"],
      disabled: noView || (v.list().some((o) => !o.visible) ? "" : "Every object is shown") });
    const tools = v ? v.tools() : {};
    cmd("measure", tools.measure ? "Stop measuring" : "Measure in the 3D view", () => { showView(); v.setMeasure(!tools.measure); }, {
      detail: "Distances, lengths, radii and angles: click vertices, edges and faces", kbd: "M",
      keywords: ["measure", "distance", "dimension", "length", "radius", "angle", "ruler", "snap"], disabled: noView });
    cmd("hands-on", tools.handsOn ? "Leave hands-on mode" : "Hands-on: pick the parts up", () => toggleHandsOn(), {
      detail: "3D view: lift, push and put down the parts with their weight; joints move within their limits", kbd: "H",
      keywords: ["hands", "physics", "gravity", "lift", "push", "drag", "grab", "weight", "feel", "handle", "joint", "interact", "real", "simulate"],
      disabled: noView });
    cmd("section", tools.section ? "Turn the section off" : "Section plane", () => { showView(); v.setSection(!tools.section); }, {
      detail: "3D view: cut the model along X, Y, Z or a face", keywords: ["section", "cut", "clip", "clipping", "plane", "cross"],
      disabled: noView });
    cmd("grid", tools.grid ? "Hide the grid" : "Show the grid", () => { showView(); v.setGrid(!tools.grid); }, {
      detail: "3D view: the XY plane in mm", kbd: "G", keywords: ["grid", "floor", "ground", "plane", "toggle"], disabled: noView });
    cmd("projection", tools.projection === "perspective" ? "Orthographic view" : "Perspective view",
      () => { showView(); v.setProjection(tools.projection === "perspective" ? "orthographic" : "perspective"); }, {
        detail: "3D view", kbd: "P", keywords: ["perspective", "orthographic", "projection", "camera", "parallel"], disabled: noView });
    cmd("clear-selection", "Clear the selection", () => v.clearSelection(), {
      detail: "The faces, edges and objects picked for the next message", keywords: ["deselect", "unselect", "none"],
      kbd: "Esc", disabled: noView || (v.selection().length ? "" : "Nothing is selected") });

    // simulation: the playback of a dynamics run and the saved studies (simulation.js)
    if (window.CopilotSimulation && state.simReady) {
      for (const c of window.CopilotSimulation.commands()) {
        projectCmd(c.id, c.title, c.run, { detail: c.detail, keywords: c.keywords, disabled: needProject || c.disabled || "" });
      }
    }

    // panels
    const viewShown = !els.viewerPane.hidden;
    projectCmd("panel-view", viewShown ? "Hide the 3D view" : "Show the 3D view", () => setViewerCollapsed(viewShown), {
      keywords: ["panel", "3d", "viewer", "collapse", "expand", "toggle"] });
    const filesShown = !els.filesPane.hidden;
    projectCmd("panel-files", filesShown ? "Hide the files panel" : "Show the files panel",
      () => setFilesCollapsed(filesShown), { keywords: ["panel", "files", "uploads", "collapse", "expand", "toggle"] });
    if (window.CopilotLayout) {
      const sideHidden = window.CopilotLayout.sidebarCollapsed();
      cmd("panel-sidebar", sideHidden ? "Show the sidebar" : "Hide the sidebar", () => window.CopilotLayout.setSidebarCollapsed(!sideHidden),
        { detail: "Projects, design tree and properties", keywords: ["panel", "sidebar", "projects", "collapse", "expand", "toggle", "room"] });
      projectCmd("panel-reset", "Reset the conversation width", () => window.CopilotLayout.resetChatWidth(), {
        detail: "Share the width between the conversation and the 3D view as at first",
        keywords: ["panel", "splitter", "resize", "width", "layout", "chat", "3d"] });
    }
    projectCmd("panel-tree", state.tree.hidden ? "Show the design tree" : "Hide the design tree",
      () => setTreeHidden(!state.tree.hidden), {
        keywords: ["panel", "model tree", "features", "objects", "sidebar", "collapse", "expand", "toggle"] });

    // the app
    cmd("settings", "Settings", () => openSettings(), {
      detail: "Models, API keys and how the copilot behaves", keywords: ["preferences", "options", "configure"] });
    cmd("settings-models", "Models and API keys", () => openSettings("models"), {
      detail: "Settings", keywords: ["settings", "model", "api key", "provider", "claude", "openai", "gemini", "ollama",
        "local", "profile", "token"] });
    cmd("settings-behaviour", "How the copilot behaves", () => openSettings("behaviour"), {
      detail: "Settings: instructions, approvals, long conversations", keywords: ["settings", "behaviour", "behavior",
        "instructions", "approval", "python", "steps", "compact", "context"] });
    cmd("settings-tools", "Tools the copilot may use", () => openToolSettings(), {
      detail: "Settings: turn CAD tools on or off", keywords: ["settings", "tools", "enable", "disable", "allow", "turn off"] });
    if (state.info.desktop) {
      cmd("quit", "Quit OpenFillet", quitApp, { detail: "Stop the app and its CAD engine", keywords: ["exit", "close"] });
    }
    if (state.info.control) {  // Settings > This computer (computer.js)
      cmd("settings-mcp", "Use OpenFillet in other AI apps", () => openSettings("computer"), {
        detail: "Settings: add the CAD tools to Claude Desktop, Claude Code, Cursor, VS Code, …",
        keywords: ["mcp", "claude desktop", "claude code", "cursor", "vs code", "windsurf", "codex", "gemini", "connect"] });
      cmd("uninstall", "Uninstall OpenFillet", () => openSettings("computer"), {
        detail: "Settings: remove OpenFillet from this computer", keywords: ["remove", "delete", "uninstall"] });
    }

    // -- what the copilot can do: picking one writes a starter request ------------------------
    for (const f of state.features) {
      items.push({
        id: `feature:${f.id}`, group: "Ask the copilot to…", title: f.title, detail: f.summary,
        keywords: [...f.keywords, f.category], hint: f.enabled ? f.category : "Off in Settings",
        disabled: needProject,
        run: f.enabled ? () => writeToCopilot(f.prompt) : () => openToolSettings(f.off),
      });
    }

    // -- models for this project ---------------------------------------------------------------
    if (p) {
      const choose = (id) => {
        if (els.profile.value === id) return;
        els.profile.value = id;
        els.profile.dispatchEvent(new Event("change"));
      };
      const def = state.profiles.profiles.find((x) => x.id === state.profiles.default);
      items.push({ id: "model:default", group: "Models", title: `Use the default model${def ? ` (${def.name})` : ""}`,
        detail: "For this project", keywords: ["model", "switch", "llm"], hint: p.profile ? "" : "in use",
        run: () => choose("") });
      for (const x of state.profiles.profiles) {
        items.push({ id: `model:${x.id}`, group: "Models", title: `Use ${x.name}`,
          detail: `${x.model}${x.ready ? "" : " · no API key yet"}`, keywords: ["model", "switch", "llm", x.kind],
          hint: p.profile === x.id ? "in use" : "", run: () => choose(x.id) });
      }
    }

    // -- projects ------------------------------------------------------------------------------
    for (const x of state.projects) {
      const current = p && p.id === x.id;
      items.push({ id: `project:${x.id}`, group: "Projects", title: x.name, detail: x.description || "",
        keywords: ["project", "open", "switch"], hint: current ? "open" : x.busy ? "working" : "",
        run: () => { if (current) els.input.focus(); else location.hash = `#/p/${x.id}`; } });
    }

    // -- the open model's objects and files: only when searching ----------------------------------
    if (p && state.tree.pid === p.id && state.tree.data) {
      const parents = new Map();
      walkTree((n) => { for (const c of n.children || []) parents.set(c.name, n.label); });
      walkTree((n) => {
        items.push({ id: `object:${p.id}:${n.name}`, group: "Objects in the model", title: n.label,
          detail: `${n.type}${n.label !== n.name ? ` · ${n.name}` : ""}${n.error ? " · has an error" : ""}`,
          keywords: [n.name, n.icon], hint: parents.has(n.name) ? `in ${parents.get(n.name)}` : "", searchOnly: true,
          run: () => findObject(n.name) });
      });
    }
    if (p) {
      for (const f of p.files) {
        items.push({ id: `file:${p.id}:${f.name}`, group: "Files", title: f.name,
          detail: `${fmtSize(f.size)} · ${f.source === "upload" ? "uploaded" : "made by the copilot"}`,
          keywords: ["file", f.kind], hint: extOf(f.name) === ".svg" ? "preview" : "download", searchOnly: true,
          run: () => openFile(f) });
      }
    }

    // -- anything else: ask in words -------------------------------------------------------------
    items.push({ id: "ask", group: "", always: true, disabled: needProject,
      title: (q) => `Ask the copilot: “${q.trim()}”`, detail: "Puts it in the message box; nothing is sent yet",
      run: (q) => writeToCopilot(q.trim()) });
    return items;
  }

  function wireSearch() {
    if (!window.CopilotSearch) return;
    window.CopilotSearch.init({ h, toast, items: searchItems });
    $("#search-kbd").textContent = MAC ? "⌘K" : "Ctrl K";
    $("#search-open").addEventListener("click", openSearch);
    document.addEventListener("keydown", (e) => {
      if (e.key.toLowerCase() !== "k" || !(MAC ? e.metaKey : e.ctrlKey) || e.altKey || e.shiftKey || e.isComposing) return;
      if (window.CopilotSearch.isOpen()) { e.preventDefault(); $("#search-dialog").close(); return; }
      if (document.querySelector("dialog[open]")) return;  // not over another dialog
      e.preventDefault();
      openSearch();
    });
  }

  // ------------------------------------------------------------------
  // the desktop app: this page is the app's window, FreeCAD its engine in the background
  // ------------------------------------------------------------------
  function showOverlay(title, text) {
    $("#overlay-title").textContent = title;
    $("#overlay-text").textContent = text;
    els.overlay.hidden = false;
  }

  async function quitApp() {
    if (state.busy && !confirm("The copilot is still working. Quit anyway? The model is saved as it is now.")) return;
    state.engine.quitting = true;
    showOverlay("OpenFillet is quitting…", "Saving and stopping the CAD engine.");
    try {
      // the app answers once the engine is gone, also when it hangs; on its own, the engine only says it will stop
      if (state.info.control) await control("quit");
      else await api("POST", "/api/quit");
    } catch (err) {
      state.engine.quitting = false;
      els.overlay.hidden = true;
      toast(`Could not quit: ${err.message}`, "error");
      return;
    }
    closeStream();
    showOverlay("OpenFillet has quit", "You can close this window.");
  }

  /** Settings > This computer > Uninstall: the app quits, then removes OpenFillet and opens a page that
   *  says what was removed and kept. This window closes with the app. */
  function uninstalling() {
    state.engine.quitting = true;
    const dialog = $("#settings-dialog");
    if (dialog.open) dialog.close();
    closeStream();
    showOverlay("Uninstalling OpenFillet…", "OpenFillet closes, then removes itself. A page opens to say what was removed and what was kept.");
  }

  /** Each open page holds an event stream: the engine stops when the last one closes, and the stream
   *  ending tells the page that the engine is gone (FreeCAD crashed; the app starts it again). */
  function watchEngine() {
    const es = new EventSource("/api/presence");
    es.onopen = () => {
      const e = state.engine;
      clearTimeout(e.timer);
      if (!e.lost) return;
      e.lost = false;
      els.overlay.hidden = true;
      toast("The CAD engine was restarted. Your projects are as they were last saved.", "info", 10000);
      loadProfiles();
      loadProjects().then(() => { if (state.project) openProject(state.project.id); });
    };
    es.onerror = () => {
      const e = state.engine;
      if (e.quitting || e.lost) return;
      e.lost = true;
      // a moment's grace: reloading the page or quitting from another window also ends the stream
      e.timer = setTimeout(() => {
        closeStream();
        setBusy(false);
        showOverlay("The CAD engine stopped", "Starting it again. Your projects are saved after every turn…");
        e.timer = setTimeout(() => showOverlay("OpenFillet is not running",
          "Close this window and start OpenFillet again. Your projects are saved."), 45000);
      }, 1500);
    };
    window.addEventListener("pagehide", () => {
      fetch("/api/bye", { method: "POST", keepalive: true, headers: { "X-OpenFillet": "1" } }).catch(() => {});
    });
  }

  function wire() {
    $("#open-settings").addEventListener("click", () => openSettings());
    $("#setup-open").addEventListener("click", () => openSettings());
    els.quit.addEventListener("click", quitApp);
    if (window.CopilotCost) {
      window.CopilotCost.init({ h, api, toast, continueTurn: (overBudget) => {
        if (state.busy || !state.project) return;
        state.overBudget = !!overBudget;
        els.input.value = "continue";
        send();
      } });
    }
    if (window.CopilotComputer) {  // Settings > This computer (computer.js)
      window.CopilotComputer.init({ h, toast, control: () => state.info.control || null, onUninstall: uninstalling });
    }
    if (window.CopilotSettings) {
      window.CopilotSettings.init({ api, toast, h, onSaved: () => { loadProfiles(); loadFeatures(); } });
    }
    if (window.CopilotAttachments) {
      window.CopilotAttachments.init({ h, toast, getProject: () => state.project, getInfo: () => state.info,
        getProfile: () => state.profiles.profiles.find((p) => p.id === (els.profile.value || state.profiles.default)) });
    }
    $("#new-project").addEventListener("click", () => openDialog("create"));
    $("#import-project").addEventListener("click", () => els.importInput.click());
    els.importInput.addEventListener("change", () => {
      const file = els.importInput.files[0];
      els.importInput.value = "";
      importProject(file);
    });
    if (window.CopilotWelcome) {
      window.CopilotWelcome.init({
        api, h, toast, loadProjects, openProject, writeToCopilot, openSettings,
        project: () => state.project, projects: () => state.projects, profiles: () => state.profiles,
        transcript: els.transcript, input: els.input, bannerAnchor: els.ribbon, emptyRoot: els.empty,
        newProjectButton: $("#empty-new"),
        showWelcome: () => { history.replaceState(null, "", location.pathname); showEmpty(); },
      });
    }
    $("#empty-new").addEventListener("click", () => openDialog("create"));
    $("#pd-cancel").addEventListener("click", () => els.dialog.close());
    $("#preview-close").addEventListener("click", () => els.preview.close());
    els.preview.addEventListener("click", (e) => { if (e.target === els.preview) els.preview.close(); });
    els.form.addEventListener("submit", submitDialog);

    els.composer.addEventListener("submit", send);
    els.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
    });
    els.stop.addEventListener("click", stop);
    els.undo.addEventListener("click", undoTurn);

    els.downloadBtn.addEventListener("click", () => downloadModel(state.project.default_format || "step"));
    els.downloadMore.addEventListener("click", (e) => { e.stopPropagation(); toggleMenu(els.downloadMore, els.downloadMenu); });
    els.projectMore.addEventListener("click", (e) => { e.stopPropagation(); toggleMenu(els.projectMore, els.projectMenu); });
    els.projectMenu.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-action]");
      if (b) projectAction(b.dataset.action);
    });
    document.addEventListener("click", (e) => { if (!e.target.closest(".menu")) closeMenus(); });
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || e.defaultPrevented || document.querySelector("dialog[open]")) return;
      // Esc closes an open menu or ribbon popover first, then clears the 3D selection
      if (closeMenus() || (window.CopilotRibbon && window.CopilotRibbon.close())) return;
      if (state.viewer) state.viewer.clearSelection();
    });

    els.profile.addEventListener("change", async () => {
      const pid = state.project.id;
      try {
        const p = await api("PATCH", projectUrl(pid), { profile: els.profile.value });
        state.project.profile = p.profile;
        renderSetup();
      } catch (err) {
        toast(err.message, "error");
        els.profile.value = state.project.profile || "";
      }
    });

    // until the user chooses, the files panel starts hidden on all but very wide windows (more room for the 3D view)
    let filesCollapsed = null;
    try { filesCollapsed = localStorage.getItem("openfillet.files-collapsed"); } catch (_) { /* ignore */ }
    setFilesCollapsed(filesCollapsed === null ? window.innerWidth < 1800 : filesCollapsed === "1", false, false);
    els.filesCollapse.addEventListener("click", () => setFilesCollapsed(true, true));
    els.filesExpand.addEventListener("click", () => setFilesCollapsed(false, true));
    $("#upload-btn").addEventListener("click", () => els.fileInput.click());
    els.dropzone.addEventListener("click", () => els.fileInput.click());
    els.fileInput.addEventListener("change", () => {
      const files = [...els.fileInput.files];
      els.fileInput.value = "";
      uploadFiles(files);
    });

    let depth = 0;
    const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
    window.addEventListener("dragenter", (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth += 1;
      if (state.project) document.body.classList.add("dragging");
    });
    window.addEventListener("dragleave", () => {
      depth = Math.max(0, depth - 1);
      if (!depth) document.body.classList.remove("dragging");
    });
    window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
    window.addEventListener("drop", (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      document.body.classList.remove("dragging");
      const dropped = [...e.dataTransfer.files];
      const archives = dropped.filter((f) => /\.ofproj$/i.test(f.name));
      archives.forEach(importProject);  // a project file opens as a new project
      if (archives.length === dropped.length) return;
      if (state.project) uploadFiles(dropped.filter((f) => !archives.includes(f)));
      else toast("Create or open a project first, then drop your files.", "error");
    });

    // rename a project in the list: double-click its name, or F2 with the keyboard on it
    const listed = (e) => { const a = e.target.closest && e.target.closest("a[data-pid]"); return a && a.dataset.pid; };
    els.projectList.addEventListener("dblclick", (e) => {
      const pid = listed(e);
      if (pid) { e.preventDefault(); renameProject(pid); }
    });
    els.projectList.addEventListener("keydown", (e) => {
      const pid = e.key === "F2" && listed(e);
      if (pid) { e.preventDefault(); renameProject(pid); }
    });

    window.addEventListener("hashchange", () => {
      const m = location.hash.match(/^#\/p\/([0-9a-f]{12})$/);
      if (m && state.chat.pid !== m[1]) openProject(m[1]);  // (the project shown, or being opened)
    });
  }

  /** Undo, redo, the version history and the conversations (history.js). */
  function wireHistory() {
    if (!window.CopilotHistory) return;
    window.CopilotHistory.init({
      api, h, toast, undoButton: els.undo,
      notice: (text) => { addEntry({ kind: "notice", text }); els.transcript.scrollTop = els.transcript.scrollHeight; },
      modelChanged: () => refreshModel("undo"),
      reload: () => (state.project ? openProject(state.project.id) : Promise.resolve()),
      newConversation: () => projectAction("reset"),
    });
  }

  async function init() {
    wireHistory();
    wire();
    wireViewer();
    wireViewTools();
    wireTree();
    wireSketch();
    wireRibbon();
    wireProperties();
    wireEdit();
    wireSearch();
    createViewer();
    wireSimulation();
    window.CopilotReady = true;  // compat.js shows an error page if this never happens
    try {
      const [info, profiles] = await Promise.all([api("GET", "/api/info"), api("GET", "/api/profiles")]);
      state.info = info;
      state.profiles = profiles;
      if (profiles.settings_warning) toast(profiles.settings_warning, "error", 30000);
      $("#server-info").textContent = `OpenFillet ${info.version}${info.freecad ? ` · engine: FreeCAD ${info.freecad}` : ""}`;
      els.fileInput.accept = info.upload_extensions.join(",");
      els.quit.hidden = !info.desktop;
      if (info.desktop) watchEngine();
    } catch (err) {
      toast(`Cannot reach ${state.info.desktop ? "the CAD engine" : "the OpenFillet server"}: ${err.message}`, "error", 15000);
    }
    renderSetup();
    loadFeatures();
    await loadProjects();
    const m = location.hash.match(/^#\/p\/([0-9a-f]{12})$/);
    const wanted = m && state.projects.find((p) => p.id === m[1]);
    if (wanted) openProject(wanted.id);
    else if (state.projects.length) openProject(state.projects[0].id);
    else showEmpty();
  }

  init();
})();
