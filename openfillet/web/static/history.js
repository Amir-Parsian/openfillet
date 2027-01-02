/* OpenFillet: the model's version history (undo, redo, restore, download) and the project's
 * conversations (archived by "New conversation", reopened, renamed, deleted).
 *
 * Every change to the model (a copilot turn, a ribbon command, an imported file, a restore) is a version
 * on the server (openfillet/web/history.py). Undo steps back one version, Redo forward again until a new
 * change is made; the versions undone stay in the history and can still be restored. app.js starts this
 * with CopilotHistory.init({...}) and tells it when the project, the model or the busy state change. */
"use strict";

(() => {
  let ctx = null;  // what app.js passes to init()
  const state = { pid: null, summary: null, versions: [], conversations: [], busy: false, timer: 0, seq: 0 };
  const els = {};
  const MAC = /Mac|iPhone|iPad/.test(navigator.platform || "");

  const SOURCES = {
    initial: "Start",
    turn: "Copilot",
    command: "Toolbar",
    import: "File",
    restore: "Restore",
  };

  // ------------------------------------------------------------------
  // helpers
  // ------------------------------------------------------------------
  const url = (rest) => `/api/projects/${state.pid}${rest}`;

  function when(t) {
    const d = new Date(t * 1000);
    const now = new Date();
    const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    if (d.toDateString() === now.toDateString()) return time;
    const yesterday = new Date(now.getTime() - 86400000);
    if (d.toDateString() === yesterday.toDateString()) return `yesterday ${time}`;
    return `${d.toLocaleDateString([], { day: "numeric", month: "short", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" })} ${time}`;
  }

  function ago(t) {
    const s = Math.max(0, Date.now() / 1000 - t);
    if (s < 45) return "just now";
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    return when(t);
  }

  function short(text, n) {
    text = String(text || "");
    return text.length > n ? `${text.slice(0, n - 1)}…` : text;
  }

  /** A toolbar command's label, like 'fillet(object=Box, radius=2) -> created Fillet', as
   *  {title: "Fillet", detail: "object=Box, radius=2 → created Fillet"}. */
  function commandParts(label) {
    const m = /^([a-z_0-9]+)\((.*)\)(?: -> (.*))?$/.exec(label || "");
    if (!m) return null;
    const name = m[1].replace(/_/g, " ");
    return { title: name.charAt(0).toUpperCase() + name.slice(1), detail: m[2] + (m[3] ? ` → ${m[3]}` : "") };
  }

  /** What the Undo and Redo buttons say they will do. */
  function describe(label) {
    return label ? `“${short(label, 80)}”` : "";
  }

  function inTextField(target) {
    if (!target || !target.closest) return false;
    if (target.isContentEditable) return true;
    const field = target.closest("input, textarea, select, [contenteditable='true']");
    if (!field) return false;
    if (field.tagName === "INPUT") {
      return !["button", "checkbox", "radio", "range", "color", "file", "submit", "reset"].includes(field.type);
    }
    return true;
  }

  // ------------------------------------------------------------------
  // the server
  // ------------------------------------------------------------------
  async function loadHistory() {
    if (!state.pid) return;
    const pid = state.pid;
    const seq = ++state.seq;
    try {
      const data = await ctx.api("GET", url("/history"));
      if (pid !== state.pid || seq !== state.seq) return;
      state.versions = data.versions || [];
      setSummary(data);
      if (els.history.open) renderVersions();
    } catch (err) {
      if (pid === state.pid && els.history.open) renderError(els.historyList, err.message);
    }
  }

  async function loadConversations() {
    if (!state.pid) return;
    const pid = state.pid;
    try {
      const data = await ctx.api("GET", url("/conversations"));
      if (pid !== state.pid) return;
      state.conversations = data.conversations || [];
      renderConversations();
    } catch (err) {
      renderError(els.convList, err.message);
    }
  }

  /** The model changed on the server: refresh the buttons (and the open panel), once things settle. */
  function changed() {
    clearTimeout(state.timer);
    state.timer = setTimeout(loadHistory, 250);
  }

  function setSummary(summary) {
    state.summary = summary || null;
    renderButtons();
  }

  async function move(how) {
    if (!state.pid || state.busy) return;
    if (how === "undo" && state.summary && !state.summary.can_undo) { ctx.notice("Nothing to undo."); return; }
    if (how === "redo" && state.summary && !state.summary.can_redo) { ctx.notice("Nothing to redo."); return; }
    setWorking(true);
    try {
      const res = await ctx.api("POST", url(`/${how}`));
      if (res.undone || res.redone) {
        const v = res.version;
        if (how === "undo") ctx.notice(`Undid ${describe(res.from && res.from.label)}. The model is back at version ${v.id}.`);
        else ctx.notice(`Redid ${describe(v.label)} (version ${v.id}).`);
        ctx.modelChanged();
      } else {
        ctx.notice(how === "undo" ? "Nothing to undo." : "Nothing to redo.");
      }
      setSummary(res.history);
      loadHistory();
    } catch (err) {
      ctx.toast(err.message, "error");
    } finally {
      setWorking(false);
    }
  }

  async function restore(v) {
    if (state.busy) return;
    setWorking(true);
    try {
      const res = await ctx.api("POST", url(`/history/${v.id}/restore`));
      if (res.restored) {
        ctx.notice(`Restored version ${v.id} (${describe(v.label)}) as version ${res.version.id}. ` +
          "The copilot is told at your next message.");
        ctx.modelChanged();
      } else {
        ctx.toast("The model already is this version.", "info");
      }
      setSummary(res.history);
      await loadHistory();
    } catch (err) {
      ctx.toast(err.message, "error");
    } finally {
      setWorking(false);
    }
  }

  function setWorking(on) {
    els.root.classList.toggle("hist-working", on);
    state.working = on;
    renderButtons();
    if (els.history.open) renderVersions();
  }

  // ------------------------------------------------------------------
  // composer buttons
  // ------------------------------------------------------------------
  function renderButtons() {
    const s = state.summary;
    const off = !state.pid || state.busy || state.working;
    const undo = ctx.undoButton;
    if (undo) {
      undo.disabled = off || !(s && s.can_undo);
      undo.title = s && s.can_undo
        ? `Undo ${describe(s.undo_label)} (${MAC ? "⌘Z" : "Ctrl+Z"})`
        : "Nothing to undo";
    }
    els.redo.disabled = off || !(s && s.can_redo);
    els.redo.title = s && s.can_redo
      ? `Redo ${describe(s.redo_label)} (${MAC ? "⇧⌘Z" : "Ctrl+Y"})`
      : "Nothing to redo";
    els.open.disabled = !state.pid;
    if (els.history.open) {
      els.hUndo.disabled = undo ? undo.disabled : true;
      els.hRedo.disabled = els.redo.disabled;
    }
  }

  // ------------------------------------------------------------------
  // the history panel
  // ------------------------------------------------------------------
  function renderError(list, text) {
    list.textContent = "";
    list.append(ctx.h("li", { class: "hist-empty error", text }));
  }

  function renderVersions() {
    const h = ctx.h;
    const list = els.historyList;
    list.textContent = "";
    if (!state.versions.length) {
      list.append(h("li", { class: "hist-empty muted", text: "No versions yet. They appear as the model changes." }));
      return;
    }
    const s = state.summary || {};
    els.historyCount.textContent = `${state.versions.length} version${state.versions.length === 1 ? "" : "s"}`;
    for (const v of state.versions) {
      const thumb = v.thumbnail
        ? h("img", { class: "hist-thumb", src: url(`/history/${v.id}/thumbnail`), alt: "", loading: "lazy", width: 96, height: 72 })
        : h("span", { class: "hist-thumb hist-nothumb", "aria-hidden": "true", text: v.source === "initial" ? "∅" : "" });
      const badges = h("span", { class: "hist-badges" });
      if (v.current) badges.append(h("span", { class: "hist-badge current", text: "Current" }));
      else if (v.undone) badges.append(h("span", { class: "hist-badge undone", text: "Undone · Redo brings it back", title: "Redo goes forward to this version" }));
      else if (!v.on_line) badges.append(h("span", { class: "hist-badge branch", text: "Replaced", title: "Undone, then replaced by a newer change. Restore it to get it back." }));
      if (v.approved && v.approved.length) {
        badges.append(h("span", { class: "hist-badge current", text: `✓ Approved by ${v.approved.join(", ")}`, title: "A note in the review, not a signature" }));
      }
      const kind = SOURCES[v.source] || v.source;
      let title = v.label || kind;
      let detail = "";
      if (v.source === "turn") title = `“${v.label}”`;
      const cmd = v.source === "command" ? commandParts(v.label) : null;
      if (cmd) ({ title, detail } = cmd);
      const meta = [`v${v.id}`, kind, ago(v.time)];
      if (v.restored_from) meta.push(`copy of v${v.restored_from}`);
      const busy = state.busy || state.working;
      const restoreBtn = h("button", {
        type: "button", class: "btn hist-small", text: "Restore",
        disabled: v.current || busy,
        title: v.current ? "This is the model now" : (busy ? "Wait for the copilot to finish" : "Make this the model again (as a new version; nothing is lost)"),
        onclick: () => restore(v),
      });
      const download = h("a", {
        class: "btn hist-small", href: url(`/history/${v.id}/model`), download: "",
        title: "Download this version as a FreeCAD file", text: "Download",
      });
      const compare = window.CopilotReview && !v.current ? h("button", {
        type: "button", class: "btn hist-small", text: "Compare",
        title: "What changed between this version and the current one",
        onclick: () => { els.history.close(); window.CopilotReview.open(0, v.id); },
      }) : null;
      const row = h("li", { class: `hist-item${v.current ? " current" : ""}${v.on_line ? "" : " off-line"}`, "data-id": v.id },
        thumb,
        h("div", { class: "hist-text" },
          h("div", { class: "hist-title", title: v.label || "", text: short(title, 160) }),
          detail ? h("div", { class: "hist-detail muted small", title: v.label, text: detail }) : null,
          h("div", { class: "hist-meta muted small", title: new Date(v.time * 1000).toLocaleString() }, meta.join(" · "), badges)),
        h("div", { class: "hist-actions" }, restoreBtn, compare, download));
      list.append(row);
    }
    renderButtons();
    if (s.current) {
      const cur = list.querySelector(".hist-item.current");
      if (cur && els.history.dataset.scrolled !== String(s.current)) {
        cur.scrollIntoView({ block: "nearest" });
        els.history.dataset.scrolled = String(s.current);
      }
    }
  }

  function openHistory() {
    if (!state.pid) return;
    els.historyList.textContent = "";
    els.historyList.append(ctx.h("li", { class: "hist-empty muted", text: "Loading…" }));
    delete els.history.dataset.scrolled;
    if (!els.history.open) els.history.showModal();
    renderButtons();
    loadHistory();
  }

  // ------------------------------------------------------------------
  // conversations
  // ------------------------------------------------------------------
  function renderConversations() {
    const h = ctx.h;
    const list = els.convList;
    list.textContent = "";
    for (const c of state.conversations) {
      const title = h("div", { class: "conv-title", text: c.title });
      const meta = h("div", { class: "muted small", text:
        `${c.turns} request${c.turns === 1 ? "" : "s"} · ${c.active ? "open now" : `last used ${ago(c.updated)}`}` });
      const actions = h("div", { class: "hist-actions" });
      if (!c.active) {
        actions.append(h("button", {
          type: "button", class: "btn primary hist-small", text: "Open", disabled: state.busy,
          title: state.busy ? "Wait for the copilot to finish" : "Continue this conversation; the model stays as it is",
          onclick: () => openConversation(c),
        }));
      } else {
        actions.append(h("span", { class: "hist-badge current", text: "Open" }));
      }
      actions.append(
        h("button", { type: "button", class: "btn hist-small", text: "Rename", onclick: () => rename(c, title) }),
        h("button", {
          type: "button", class: "btn hist-small danger", text: "Delete", disabled: c.active && state.busy,
          onclick: () => removeConversation(c),
        }));
      list.append(h("li", { class: `conv-item${c.active ? " current" : ""}`, "data-id": c.id },
        h("div", { class: "hist-text" }, title, meta), actions));
    }
  }

  function openConversations() {
    if (!state.pid) return;
    els.convList.textContent = "";
    if (!els.conv.open) els.conv.showModal();
    loadConversations();
  }

  async function openConversation(c) {
    try {
      const res = await ctx.api("POST", url(`/conversations/${c.id}/open`));
      state.conversations = res.conversations || [];
      els.conv.close();
      await ctx.reload();
      ctx.notice(`Reopened “${res.conversation.title}”. The model is as it is now, not as it was in this ` +
        "conversation; to go back to an earlier model, restore a version from History.");
    } catch (err) {
      ctx.toast(err.message, "error");
    }
  }

  function rename(c, titleEl) {
    const input = ctx.h("input", { class: "conv-rename", value: c.title, maxlength: 120, "aria-label": "Conversation name" });
    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      const title = input.value.trim();
      if (!save || title === c.title) { renderConversations(); return; }
      try {
        const res = await ctx.api("PATCH", url(`/conversations/${c.id}`), { title });
        state.conversations = res.conversations || state.conversations;
      } catch (err) {
        ctx.toast(err.message, "error");
      }
      renderConversations();
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
    titleEl.replaceWith(input);
    input.focus();
    input.select();
  }

  async function removeConversation(c) {
    const what = c.active
      ? `Delete the open conversation “${c.title}”? An empty one takes its place. The model stays as it is.`
      : `Delete the conversation “${c.title}”? This cannot be undone. The model stays as it is.`;
    if (!confirm(what)) return;
    try {
      const res = await ctx.api("DELETE", url(`/conversations/${c.id}`));
      state.conversations = res.conversations || [];
      renderConversations();
      if (c.active) await ctx.reload();
    } catch (err) {
      ctx.toast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // the page
  // ------------------------------------------------------------------
  function build() {
    const h = ctx.h;
    els.root = document.body;
    // composer buttons, next to Undo
    els.redo = h("button", { type: "button", id: "redo", class: "btn hist-arrow", text: "↷", "aria-label": "Redo", disabled: true,
      "aria-keyshortcuts": "Control+Y Control+Shift+Z Meta+Shift+Z", onclick: () => move("redo") });
    els.open = h("button", { type: "button", id: "history-open", class: "btn", text: "History",
      title: "Every version of the model: restore or download one", onclick: openHistory });
    if (ctx.undoButton) {
      ctx.undoButton.after(els.redo, els.open);
      ctx.undoButton.setAttribute("aria-keyshortcuts", "Control+Z Meta+Z");
    }

    // the history panel
    els.hUndo = h("button", { type: "button", class: "btn", text: "Undo", onclick: () => move("undo") });
    els.hRedo = h("button", { type: "button", class: "btn", text: "Redo", onclick: () => move("redo") });
    els.historyList = h("ol", { class: "hist-list", "aria-label": "Versions, newest first" });
    els.historyCount = h("span", { class: "muted small" });
    els.history = h("dialog", { id: "history-dialog", class: "hist-dialog", "aria-labelledby": "history-title" },
      h("div", { class: "hist-head" },
        h("h2", { id: "history-title", text: "Version history" }), els.historyCount,
        h("span", { class: "spacer" }), els.hUndo, els.hRedo,
        h("button", { type: "button", class: "btn", text: "Close", onclick: () => els.history.close() })),
      h("p", { class: "hist-note muted small", text:
        "Every change to the model is kept: the copilot’s replies, toolbar commands, added files and restores. " +
        "Restoring a version adds it as a new version, so nothing is lost; the copilot is told at your next message." }),
      els.historyList);

    // conversations
    els.convList = h("ul", { class: "hist-list conv-list", "aria-label": "Conversations" });
    els.conv = h("dialog", { id: "conversations-dialog", class: "hist-dialog", "aria-labelledby": "conv-title" },
      h("div", { class: "hist-head" },
        h("h2", { id: "conv-title", text: "Conversations" }), h("span", { class: "spacer" }),
        h("button", { type: "button", class: "btn", text: "New conversation", onclick: async () => {
          els.conv.close();
          await ctx.newConversation();
        } }),
        h("button", { type: "button", class: "btn", text: "Close", onclick: () => els.conv.close() })),
      h("p", { class: "hist-note muted small", text:
        "Each conversation is a chat about this project’s one model. Opening one brings back its messages and " +
        "its summary for the copilot; the model stays as it is now. To get an earlier model back, restore a " +
        "version from History." }),
      els.convList);
    document.body.append(els.history, els.conv);
  }

  function wireKeys() {
    document.addEventListener("keydown", (e) => {
      if (e.defaultPrevented || e.isComposing || e.altKey || !state.pid) return;
      const mod = MAC ? e.metaKey : e.ctrlKey;
      if (!mod) return;
      const key = e.key.toLowerCase();
      const undo = key === "z" && !e.shiftKey;
      const redo = (key === "z" && e.shiftKey) || (key === "y" && !e.shiftKey && !MAC);
      if (!undo && !redo) return;
      if (inTextField(e.target)) return;  // the text's own undo
      const dialog = document.querySelector("dialog[open]");
      if (dialog && dialog !== els.history) return;
      e.preventDefault();
      move(undo ? "undo" : "redo");
    });
  }

  window.CopilotHistory = {
    /** opts: {api, h, toast, notice(text), modelChanged(), reload(), newConversation(), undoButton} */
    init(opts) {
      ctx = opts;
      build();
      wireKeys();
      renderButtons();
    },
    /** A project was opened (or reloaded): ``p`` is GET /api/projects/<id>. */
    project(p) {
      const switched = !p || p.id !== state.pid;
      state.pid = p ? p.id : null;
      if (switched) { state.versions = []; state.conversations = []; }
      setSummary(p ? p.history : null);
      if (switched && els.history.open) els.history.close();
      if (switched && els.conv.open) els.conv.close();
    },
    changed,
    busy(on) {
      state.busy = on;
      renderButtons();
      if (els.history.open) renderVersions();
      if (els.conv.open) renderConversations();
    },
    undo: () => move("undo"),
    redo: () => move("redo"),
    openHistory,
    openConversations,
    canUndo: () => !!(state.summary && state.summary.can_undo),
    canRedo: () => !!(state.summary && state.summary.can_redo),
  };
})();
