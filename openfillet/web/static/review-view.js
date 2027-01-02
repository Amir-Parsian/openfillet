/* OpenFillet: the review window. The 3D view of a version with its comments pinned to it, the comments and
 * approvals beside it, and two versions shown over each other with a list of what changed.
 *
 * The same window serves three places, which differ only in where its data lives (``host``):
 * a project in the app and a review received from someone (review.js), and the page inside a review file,
 * which works without OpenFillet (review-page.js).
 *
 * host: {
 *   title, note: who sent it and what they wrote ("" in a project)
 *   versions: [{id, hash, time, label, current}] newest first; shown: id, baseline: id or 0
 *   entries: the review's entries; canDelete(entry)
 *   load(id) -> {id, hash, totals, scene}; compare(before, after) -> the comparison
 *   add(entry) -> the entry as saved; remove(entry) -> the ids that are gone
 *   name(text?): the user's name, read or remembered
 *   actions: [{text, title, primary, run(view)}]; ask(text)?: put a request into the copilot's message box
 *   toast(text, kind), close()?
 * }
 *
 * Names, comments and labels may come from other people: they are only ever set as text.
 */
"use strict";

(() => {
  const RM = window.CopilotReviewMath;
  const STATUS = { added: "Added", removed: "Removed", changed: "Changed", moved: "Moved", edited: "Edited" };
  const ABSENT = "—";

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

  const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "");
  const button = (text, run, attrs = {}) => h("button", { type: "button", class: "btn rv-small", text, onclick: run, ...attrs });
  const where = (a) => (a && a.object ? (a.element ? `${a.label} · ${a.element}` : a.label) : "The whole version");
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many || `${one}s`}`;

  class ReviewView {
    constructor(root, host) {
      this.root = root;
      this.shown = null; // {id, hash, scene, totals} in the 3D view
      this.before = null; // the version it is compared with
      this.comparison = null;
      this.sources = null; // what the objects of the overlay are made from (reviewmath.js)
      this.mode = "both";
      this.tab = "comments";
      this.filter = "open";
      this.anchor = {}; // what a new comment will be pinned to
      this.anchorSide = "after";
      this.active = null; // the thread that is open
      this.drafts = new Map(); // what is typed: "new" and replies by thread, kept while the lists are drawn again
      this.seq = 0;
      this.build();
      if (host) this.open(host);
    }

    // -------------------------------------------------------------- the window
    build() {
      const el = this.el = {};
      el.title = h("h2", { class: "rv-title", id: "review-title" });
      el.version = h("select", { class: "rv-select", "aria-label": "Version", onchange: () => this.show(Number(el.version.value), this.before ? this.before.id : 0) });
      el.baseline = h("select", { class: "rv-select", "aria-label": "Compare with", onchange: () => this.show(this.shown ? this.shown.id : Number(el.version.value), Number(el.baseline.value), true) });
      el.actions = h("div", { class: "rv-actions" });
      el.note = h("div", { class: "rv-note" });
      el.view = h("div", { class: "viewer rv-viewer" });
      el.modes = h("div", { class: "rv-modes", role: "group", "aria-label": "Which version to show" });
      for (const [id, text, title] of [["before", "Before", "The earlier version alone"],
        ["both", "Both", "One over the other, in colours"],
        ["after", "After", "The later version alone"]]) {
        el.modes.append(h("button", { type: "button", class: `vbtn rv-mode-${id}`, "data-mode": id, text, title, onclick: () => this.setMode(id) }));
      }
      const views = h("div", { class: "rv-views", role: "group", "aria-label": "View" });
      for (const v of ["fit", "iso", "front", "top", "right"]) {
        views.append(h("button", { type: "button", class: "vbtn", text: v.charAt(0).toUpperCase() + v.slice(1),
          onclick: () => { if (this.viewer) { if (v === "fit") this.viewer.fit(); else this.viewer.setView(v); } } }));
      }
      el.section = h("button", { type: "button", class: "vbtn", text: "Section", "aria-pressed": "false", title: "Cut the model with a section plane",
        onclick: () => { if (this.viewer) this.viewer.setSection(!this.viewer.section.on); } });
      views.append(el.section);
      el.tabs = {};
      const tabs = h("div", { class: "rv-tabs", role: "tablist" });
      for (const [id, text] of [["comments", "Comments"], ["changes", "Changes"]]) {
        el.tabs[id] = h("button", { type: "button", role: "tab", class: "rv-tab", id: `rv-tab-${id}`, "aria-controls": `rv-${id}`, text,
          onclick: () => this.setTab(id) });
        tabs.append(el.tabs[id]);
      }
      el.comments = h("div", { class: "rv-panel", role: "tabpanel", id: "rv-comments", "aria-labelledby": "rv-tab-comments" });
      el.changes = h("div", { class: "rv-panel", role: "tabpanel", id: "rv-changes", "aria-labelledby": "rv-tab-changes" });
      el.sheet = h("div", { class: "rv-sheet", hidden: true });
      this.root.classList.add("rv");
      this.root.append(
        h("header", { class: "rv-head" }, el.title, h("label", { class: "rv-pick" }, h("span", { class: "muted small", text: "Version" }), el.version),
          h("label", { class: "rv-pick" }, h("span", { class: "muted small", text: "Compare with" }), el.baseline),
          h("span", { class: "spacer" }), el.actions),
        el.note,
        h("div", { class: "rv-body" },
          h("section", { class: "rv-stage", "aria-label": "3D view" }, h("div", { class: "rv-bar" }, views, h("span", { class: "spacer" }), el.modes), el.view),
          h("section", { class: "rv-side", "aria-label": "Review" }, tabs, el.comments, el.changes)),
        el.sheet);
      try {
        this.viewer = new window.CopilotViewer(el.view, { onSelectionChange: () => this.picked(),
          onToolChange: (t) => el.section.setAttribute("aria-pressed", String(t.section)) });
        el.pins = h("div", { class: "rv-pins" });
        el.view.append(el.pins);
        // the pins follow the view: they are placed each time it is drawn
        const overlays = this.viewer.drawOverlays.bind(this.viewer);
        this.viewer.drawOverlays = (m) => { overlays(m); this.placePins(m); };
      } catch (err) {
        this.viewer = null;
        el.view.append(h("div", { class: "viewer-message", text: `The 3D view could not start: ${err.message}` }));
      }
    }

    /** Show a review. ``pick`` ({object, element, point}) pins the new comment to what was picked elsewhere. */
    async open(host, pick) {
      this.host = host;
      Object.assign(this, { shown: null, before: null, comparison: null, sources: null, anchor: {}, active: null, filter: "open", mode: "both" });
      this.drafts.clear();
      this.closeSheet();
      if (this.viewer) this.viewer.clear();
      const el = this.el;
      el.title.textContent = host.title;
      el.note.textContent = "";
      el.note.hidden = !host.note;
      if (host.note) el.note.append(...host.note.map(([cls, text]) => h("p", { class: cls, text })));
      el.actions.textContent = "";
      for (const a of host.actions) {
        el.actions.append(h("button", { type: "button", class: `btn${a.primary ? " primary" : ""}`, text: a.text, title: a.title, onclick: () => a.run(this) }));
      }
      if (host.close) el.actions.append(h("button", { type: "button", class: "btn", text: "Close", onclick: () => host.close() }));
      this.setTab(host.baseline ? "changes" : "comments");
      await this.show(host.shown, host.baseline || 0);
      if (pick && this.shown && this.host === host) {
        this.pin(RM.anchorFor(this.shown.scene, pick.object, pick.element, pick.point), "after");
        this.mark(this.anchor.object ? RM.findAnchor(this.shown.scene, this.anchor, true) : null);
      }
    }

    /** Is something typed that was not added? */
    writing() { return [...this.drafts.values()].some((t) => t.trim()); }

    /** The window was closed: free what the 3D view holds. */
    leave() {
      this.seq++; // a version still loading is not shown
      this.drafts.clear();
      this.closeSheet();
      Object.assign(this, { shown: null, before: null, comparison: null, sources: null });
      if (this.viewer) this.viewer.clear();
    }

    version(id) { return this.host.versions.find((v) => v.id === id) || null; }

    renderPickers() {
      const { version, baseline } = this.el;
      const shown = this.shown ? this.shown.id : this.host.shown;
      const approved = new Set(RM.approvals(this.host.entries).filter((a) => !a.withdrawn).map((a) => `${a.version.id} ${a.version.hash}`));
      const name = (v) => `v${v.id}${v.current ? " (current)" : ""}${approved.has(`${v.id} ${v.hash}`) ? " ✓" : ""}${v.label ? ` · ${v.label.length > 50 ? `${v.label.slice(0, 49)}…` : v.label}` : v.time ? ` · ${when(v.time)}` : ""}`;
      version.textContent = "";
      baseline.textContent = "";
      baseline.append(h("option", { value: 0, text: "nothing" }));
      for (const v of this.host.versions) {
        version.append(h("option", { value: v.id, text: name(v), selected: v.id === shown }));
        if (v.id !== shown) baseline.append(h("option", { value: v.id, text: name(v), selected: this.before && v.id === this.before.id }));
      }
      const fixed = this.host.versions.length < 2;
      baseline.parentElement.hidden = fixed;
    }

    /** Show version ``id``, compared with version ``against`` (0: with nothing). */
    async show(id, against, toChanges) {
      const seq = ++this.seq;
      const host = this.host;
      if (against === id) against = 0;
      if (this.viewer) this.viewer.showMessage("Loading the version…", true);
      try {
        const shown = this.shown && this.shown.id === id ? this.shown : await host.load(id);
        const before = against ? (this.before && this.before.id === against ? this.before : await host.load(against)) : null;
        const comparison = before ? await host.compare(against, id) : null;
        if (seq !== this.seq || host !== this.host) return;
        const other = !this.shown || this.shown.id !== shown.id;
        Object.assign(this, { shown, before, comparison });
        if (other || this.anchorSide === "before") this.pin({}, "after");
        if (toChanges) this.setTab(before ? "changes" : "comments");
        this.draw(other);
      } catch (err) {
        if (seq !== this.seq || host !== this.host) return;
        if (this.viewer) { if (this.shown) this.viewer.hideMessage(); else this.viewer.showMessage(err.message); }
        host.toast(err.message, "error");
      }
      this.render();
    }

    /** Load the 3D view with the version, or with the two that are compared. */
    draw(fit) {
      if (!this.viewer || !this.shown) return;
      const scene = (s, key) => ({ version: 1, environment: null, key, triangles: 0, coarsened: s.coarsened, skipped: s.skipped || [], bounds: s.bounds,
        objects: s.objects.map((o) => ({ key: `${o.name}${key}`, ...o })) });
      this.sources = null;
      this.marking = true; // (the pin of a comment being written stays)
      this.viewer.clearSelection();
      this.marking = false;
      this.viewer.setMarks(null);
      if (this.before) {
        const made = RM.overlayScene(this.before.scene, this.shown.scene, this.comparison, this.mode);
        this.sources = made.sources;
        this.viewer.load(scene(made.scene, `${this.before.hash}${this.shown.hash}${this.mode}`), { keepCamera: !fit });
      } else {
        this.viewer.load(scene(this.shown.scene, this.shown.hash), { keepCamera: !fit });
      }
    }

    setMode(mode) {
      this.mode = mode;
      this.draw(false);
      this.render();
    }

    setTab(id) {
      this.tab = id;
      for (const [k, t] of Object.entries(this.el.tabs)) {
        t.setAttribute("aria-selected", String(k === id));
        this.el[k].hidden = k !== id;
      }
    }

    render() {
      if (!this.host) return;
      this.el.modes.hidden = !this.before;
      for (const b of this.el.modes.children) b.setAttribute("aria-pressed", String(b.dataset.mode === this.mode));
      this.renderPickers();
      this.renderComments();
      this.renderChanges();
      if (this.viewer) this.viewer.render();
    }

    // -------------------------------------------------------------- pins and picks
    /** A pick in the view: what the comment being written is pinned to. */
    picked() {
      if (!this.shown || this.marking) return;
      const now = this.viewer.current();
      if (!now) { this.pin({}, "after"); return; }
      const selected = this.viewer.selection().find((s) => s.object === now.object);
      const point = now.element && selected ? selected.points[now.element] : null;
      const at = this.sources ? RM.source(this.sources, now.object, now.element) : { side: "after", object: now.object, element: now.element };
      if (!at) return;
      const from = at.side === "before" ? this.before : this.shown;
      this.viewer.setMarks(null);
      this.pin(RM.anchorFor(from.scene, at.object, at.element, point), at.side);
      if (this.tab !== "comments") this.setTab("comments");
    }

    pin(anchor, side) {
      this.anchor = anchor || {};
      this.anchorSide = side;
      this.renderPinned();
    }

    /** Colour what a comment is about (``at`` from findAnchor), without selecting it. */
    mark(at) {
      if (!this.viewer) return;
      this.marking = true;
      this.viewer.clearSelection();
      this.marking = false;
      this.viewer.setMarks(at && at.object && at.state === "here" && !this.sources ? { [at.object]: at.element ? [at.element] : [] } : null);
    }

    /** The scene a thread is looked for in, and where it is there. */
    locate(t) {
      if (!t.root || !this.shown) return null;
      const v = t.root.version;
      if (this.before && RM.sameVersion(v, this.before)) return RM.findAnchor(this.before.scene, t.root.anchor, true);
      return RM.findAnchor(this.shown.scene, t.root.anchor, RM.sameVersion(v, this.shown));
    }

    placePins(m) {
      const pins = this.el.pins;
      if (!pins || !this.pinned) return;
      for (const { node, point } of this.pinned) {
        const s = m ? this.viewer.project(point, m) : null;
        node.hidden = !s;
        if (s) { node.style.left = `${s[0]}px`; node.style.top = `${s[1]}px`; }
      }
    }

    activate(t, scroll) {
      const same = this.active === t.id;
      this.active = same ? null : t.id;
      const at = same ? null : this.locate(t);
      if (!same && this.tab !== "comments") this.setTab("comments");
      if (!same && t.resolved && this.filter === "open") this.filter = "all";
      this.mark(at);
      if (at && at.object && !this.sources) {
        this.viewer.fitSelection(new Map([[at.object, { elements: new Set(at.element ? [at.element] : []) }]]), null);
      }
      this.render();
      if (scroll) {
        const row = this.el.comments.querySelector(".rv-thread.active");
        if (row) row.scrollIntoView({ block: "nearest" });
      }
    }

    // -------------------------------------------------------------- comments
    renderPinned() {
      if (!this.el.pinnedTo) return;
      const box = this.el.pinnedTo;
      const a = this.anchor;
      const v = this.anchorSide === "before" && this.before ? ` in v${this.before.id}` : "";
      box.textContent = "";
      box.append(h("span", { class: "rv-where", text: a.object ? `${where(a)}${v}` : "The whole version" }));
      if (a.element) {
        box.append(button("Whole part", () => {
          const from = this.anchorSide === "before" ? this.before : this.shown;
          this.pin(RM.anchorFor(from.scene, a.object, null, null), this.anchorSide);
        }, { class: "icon-btn", title: `Pin the comment to ${a.label} instead` }));
      }
      if (a.object) box.append(button("Unpin", () => { this.pin({}, "after"); this.mark(null); }, { class: "icon-btn", title: "Comment on the whole version" }));
      else box.append(h("span", { class: "muted small", text: "Click a face or an edge to pin it there." }));
    }

    field(key, attrs) {
      const t = h("textarea", { class: "rv-text", rows: 2, maxlength: 5000, ...attrs, oninput: () => this.drafts.set(key, t.value) });
      t.value = this.drafts.get(key) || "";
      return t;
    }

    /** The name field: shown until there is a name, then a line with a way to change it. */
    nameRow() {
      const name = this.host.name();
      if (name) {
        const row = h("p", { class: "rv-name muted small" }, h("span", { text: `As ${name}` }),
          button("Change", () => {
            this.typedName = name;
            this.host.name("");
            if (this.el.sheet.contains(row)) row.replaceWith(this.nameRow()); // (render draws only the lists)
            this.render();
          }, { class: "icon-btn" }));
        return row;
      }
      return h("label", { class: "rv-name" }, h("span", { class: "small", text: "Your name" }),
        h("input", { class: "rv-input", maxlength: 80, autocomplete: "name", placeholder: "Shown with your comments",
          oninput: (e) => { this.typedName = e.target.value; }, value: this.typedName || "" }));
    }

    author() {
      if (this.host.name()) return this.host.name();
      const typed = (this.typedName || "").trim();
      if (!typed) {
        this.host.toast("Say who you are first: the others see this name with your comments.", "error");
        const input = this.root.querySelector(".rv-sheet:not([hidden]) .rv-name input, .rv-side .rv-name input");
        if (input) input.focus();
        return null;
      }
      this.host.name(typed);
      return typed;
    }

    /** Save an entry; true when it was. */
    async add(entry, draft) {
      const author = this.author();
      if (!author) return false;
      const host = this.host;
      try {
        const saved = await host.add({ ...entry, author });
        host.entries.push(saved);
        if (draft) this.drafts.delete(draft);
        if (saved.kind === "comment") { this.active = saved.id; this.filter = this.filter === "resolved" ? "all" : this.filter; this.pin({}, "after"); }
        if (host === this.host) this.render();
        return true;
      } catch (err) {
        host.toast(err.message, "error");
        return false;
      }
    }

    async remove(entry, question) {
      if (!window.confirm(question)) return;
      try {
        const gone = new Set(await this.host.remove(entry));
        this.host.entries = this.host.entries.filter((e) => !gone.has(e.id));
        if (gone.has(this.active)) { this.active = null; this.mark(null); }
        this.render();
      } catch (err) {
        this.host.toast(err.message, "error");
      }
    }

    renderComments() {
      const box = this.el.comments;
      const top = box.scrollTop;
      const focus = document.activeElement && box.contains(document.activeElement) ? document.activeElement.dataset.key : null;
      const all = RM.threads(this.host.entries);
      const open = all.filter((t) => !t.resolved);
      this.el.tabs.comments.textContent = `Comments${all.length ? ` (${open.length} open)` : ""}`;
      box.textContent = "";
      this.pinned = [];
      if (this.el.pins) this.el.pins.textContent = "";
      if (!this.shown) return;

      box.append(...this.approvalRows());
      const text = this.field("new", { placeholder: "Write a comment…", "aria-label": "New comment", "data-key": "new" });
      this.el.pinnedTo = h("div", { class: "rv-pinned" });
      box.append(h("form", { class: "rv-new", onsubmit: (e) => { e.preventDefault(); this.comment(); } },
        this.el.pinnedTo, text, this.nameRow(), h("div", { class: "rv-row" }, h("span", { class: "spacer" }),
          h("button", { type: "submit", class: "btn primary rv-small", text: "Add comment" }))));
      this.renderPinned();

      if (all.length) {
        const filters = h("div", { class: "rv-filters", role: "group", "aria-label": "Which comments to show" });
        for (const [id, label, n] of [["open", "Open", open.length], ["resolved", "Resolved", all.length - open.length], ["all", "All", all.length]]) {
          filters.append(h("button", { type: "button", class: "vbtn", text: `${label} ${n}`, "aria-pressed": String(this.filter === id), onclick: () => { this.filter = id; this.render(); } }));
        }
        box.append(filters);
      } else {
        box.append(h("p", { class: "muted small rv-empty", text: "No comments yet." }));
      }
      const list = h("ol", { class: "rv-threads" });
      all.forEach((t, i) => {
        if (this.filter === "all" || (this.filter === "resolved") === t.resolved) {
          const at = this.locate(t);
          list.append(this.threadRow(t, i + 1, at));
          if (at && at.point && this.el.pins) {
            const pin = h("button", { type: "button", class: `rv-pin${t.resolved ? " resolved" : ""}${at.state === "here" ? "" : " lost"}${t.id === this.active ? " active" : ""}`,
              "data-n": i + 1, title: `${t.root.author}: ${t.root.text.slice(0, 120)}`, "aria-label": `Comment ${i + 1}`, onclick: () => this.activate(t, true) });
            this.el.pins.append(pin);
            this.pinned.push({ node: pin, point: at.point });
          }
        }
      });
      box.append(list);
      box.scrollTop = top;
      if (focus) {
        const again = [...box.querySelectorAll("[data-key]")].find((n) => n.dataset.key === focus);
        if (again) { again.focus({ preventScroll: true }); if (again.setSelectionRange) again.setSelectionRange(again.value.length, again.value.length); }
      }
    }

    comment() {
      const text = (this.drafts.get("new") || "").trim();
      if (!text) { this.host.toast("Write something first.", "error"); return; }
      const v = this.anchorSide === "before" && this.before ? this.before : this.shown;
      this.add({ kind: "comment", text, anchor: this.anchor, version: { id: v.id, hash: v.hash } }, "new");
    }

    threadRow(t, n, at) {
      const active = t.id === this.active;
      const c = t.root;
      const row = h("li", { class: `rv-thread${active ? " active" : ""}${t.resolved ? " resolved" : ""}`, "data-id": t.id });
      const about = c ? where(c.anchor) : "";
      row.append(h("button", { type: "button", class: "rv-open", "aria-expanded": String(active), onclick: () => this.activate(t) },
        h("span", { class: "rv-number", text: String(n) }),
        h("span", { class: "rv-about" }, h("strong", { text: c ? c.author : "A comment that is not here" }),
          h("span", { class: "muted small", text: c ? ` ${about} · v${c.version.id} · ${when(c.time)}` : " Only the replies to it are." }))));
      if (c) row.append(h("p", { class: "rv-said", text: c.text }));
      if (c && at && at.state !== "here") {
        const v = this.version(c.version.id);
        const has = v && v.hash === c.version.hash;
        row.append(h("p", { class: "rv-lost small" }, h("span", { text: at.state === "gone"
          ? `${c.anchor.label} is not in v${this.shown.id}.`
          : `${c.anchor.element} of ${c.anchor.label} is not in v${this.shown.id} as it was; the pin shows where it used to be.` }),
        has ? button(`Show v${v.id}`, () => this.show(v.id, 0), { class: "icon-btn" }) : null));
      }
      for (const r of t.replies) {
        row.append(h("div", { class: "rv-reply" }, h("p", { class: "small" }, h("strong", { text: r.author }), h("span", { class: "muted", text: ` ${when(r.time)}` }),
          active && this.host.canDelete(r) ? button("Delete", () => this.remove(r, "Delete this reply?"), { class: "icon-btn" }) : null),
        h("p", { class: "rv-said", text: r.text })));
      }
      if (t.resolved) row.append(h("p", { class: "rv-state small", text: `Resolved by ${t.by.author}, ${when(t.by.time)}` }));
      else if (!active && t.states.length) row.append(h("p", { class: "muted small", text: "Opened again" }));
      if (!active) return row;

      const text = this.field(t.id, { placeholder: "Reply…", "aria-label": "Reply", "data-key": t.id });
      const reply = async () => {
        const said = (this.drafts.get(t.id) || "").trim();
        if (!said) { this.host.toast("Write something first.", "error"); return; }
        await this.add({ kind: "reply", thread: t.id, text: said }, t.id);
      };
      row.append(text, ...(this.host.name() ? [] : [this.nameRow()]), h("div", { class: "rv-row" },
        button("Reply", reply),
        button(t.resolved ? "Open again" : "Resolve", () => this.add({ kind: "state", thread: t.id, resolved: !t.resolved, seen: RM.seenIn(t) }),
          { title: t.resolved ? "This is not done yet" : "This is done; a later reply opens it again" }),
        this.host.ask && c ? button("Ask the copilot", () => this.host.ask(this.request(c)), { title: "Put this comment into the message box, to send to the copilot" }) : null,
        h("span", { class: "spacer" }),
        c && this.host.canDelete(c) ? button("Delete", () => this.remove(c, t.replies.length
          ? `Delete this comment and ${plural(t.replies.length, "reply", "replies")} to it?` : "Delete this comment?"), { class: "btn rv-small danger" }) : null));
      return row;
    }

    /** A comment as a request to the copilot. It says whose words they are: the comment may be from a file. */
    request(c) {
      const a = c.anchor;
      const about = a.object ? `${a.label}${a.element ? `, ${a.element}` : ""} (object ${a.object})` : "the whole model";
      const old = this.version(c.version.id);
      const note = old && old.current ? "" : ` The comment was made on version ${c.version.id}, so face and edge numbers may differ now.`;
      return `A reviewer, ${c.author}, commented on ${about}:\n“${c.text}”\n\nChange the model to address this comment.${note}`;
    }

    // -------------------------------------------------------------- approvals
    approvalRows() {
      const v = this.shown;
      const mine = RM.approvals(this.host.entries).filter((a) => RM.sameVersion(a.version, v));
      const rows = mine.map((a) => h("div", { class: `rv-approval${a.withdrawn ? " withdrawn" : ""}` },
        h("p", {}, h("strong", { text: a.withdrawn ? `v${v.id} was approved by ${a.author}` : `✓ v${v.id} approved by ${a.author}` }),
          h("span", { class: "muted small", text: ` ${when(a.time)}` })),
        a.text ? h("p", { class: "rv-said", text: a.text }) : null,
        a.withdrawn ? h("p", { class: "small", text: `Withdrawn by ${a.withdrawn.author}, ${when(a.withdrawn.time)}${a.withdrawn.text ? `: ${a.withdrawn.text}` : ""}` })
          : button("Withdraw", () => this.withdraw(a), { class: "icon-btn" })));
      rows.push(h("div", { class: "rv-row" }, button(`Approve v${v.id}…`, () => this.approve(), { title: "Note that this version is approved, by whom and when" })));
      return rows;
    }

    approve() {
      const v = this.shown;
      const open = RM.threads(this.host.entries).filter((t) => !t.resolved).length;
      const text = this.field("approval", { placeholder: "A note (optional)", "aria-label": "Note" });
      this.sheet(`Approve version ${v.id}`, [
        open ? h("p", { class: "rv-warn", text: `${plural(open, "comment is", "comments are")} still open.` }) : null,
        h("p", { text: "This notes that the version is approved, with your name and the time. The version then stays in the history." }),
        h("p", { class: "muted small", text: "It is a note, not a signature: OpenFillet does not check who you are, and anyone who has the project or the review file could have written it." }),
        text, this.nameRow(),
      ], `Approve v${v.id}`, () => this.add({ kind: "approval", version: { id: v.id, hash: v.hash }, text: (this.drafts.get("approval") || "").trim() }, "approval"));
    }

    withdraw(a) {
      const text = this.field("withdrawal", { placeholder: "Why (optional)", "aria-label": "Why" });
      this.sheet("Withdraw the approval", [
        h("p", { text: `${a.author} approved version ${a.version.id}. Both the approval and its withdrawal stay on record.` }), text, this.nameRow(),
      ], "Withdraw", () => this.add({ kind: "withdrawal", target: a.id, text: (this.drafts.get("withdrawal") || "").trim() }, "withdrawal"));
    }

    // -------------------------------------------------------------- what changed
    renderChanges() {
      const box = this.el.changes;
      const c = this.comparison;
      this.el.tabs.changes.textContent = c ? `Changes (${c.parts.length + c.parameters.length})` : "Changes";
      this.el.tabs.changes.hidden = this.host.versions.length < 2;
      box.textContent = "";
      if (!c) {
        box.append(h("p", { class: "muted rv-empty", text: "Choose a version under “Compare with” to see what changed since then." }));
        return;
      }
      const [a, b] = [`v${this.before.id}`, `v${this.shown.id}`];
      const table = (rows, first) => h("table", { class: "rv-table" },
        h("thead", {}, h("tr", {}, h("th", { text: first }), h("th", { text: a }), h("th", { text: b }))),
        h("tbody", {}, ...rows.map((r) => h("tr", { class: r[1] === r[2] ? "same" : "" }, h("th", { text: r[0] }), h("td", { text: r[1] }), h("td", { text: r[2] })))));
      if (this.mode === "both") {
        box.append(h("p", { class: "rv-legend small" }, h("span", { class: "rv-key before", text: `only in ${a}` }), h("span", { class: "rv-key after", text: `only in ${b}` }),
          h("span", { class: "rv-key overlap", text: "where a changed face covers both" }), h("span", { class: "rv-key same", text: "the same" })));
      }
      box.append(h("h3", { text: "The whole model" }), table(c.totals, ""));
      for (const n of c.notes) box.append(h("p", { class: "muted small", text: n }));

      box.append(h("h3", { text: "Parts" }));
      if (!c.parts.length) box.append(h("p", { class: "muted", text: "No part differs." }));
      for (const p of c.parts) {
        const plain = p.details.filter((d) => d[1] === ABSENT || d[2] === ABSENT).length === p.details.length;
        box.append(h("details", { class: "rv-change", open: c.parts.length <= 6 },
          h("summary", {}, h("span", { class: `rv-chip ${p.status}`, text: STATUS[p.status] }), h("strong", { text: p.label }),
            button("Show", (e) => { e.preventDefault(); this.zoomTo(p); }, { class: "icon-btn", title: "Zoom to it in the 3D view" })),
          plain ? h("p", { class: "small", text: p.details.map((d) => `${d[0]} ${d[1] === ABSENT ? d[2] : d[1]}`).join(" · ") })
            : table(p.details, "")));
      }
      if (c.unchanged) box.append(h("p", { class: "muted small", text: `${plural(c.unchanged, "part is", "parts are")} the same.` }));

      box.append(h("h3", { text: "Features and parameters" }));
      if (!c.parameters.length) box.append(h("p", { class: "muted", text: "No parameter differs." }));
      for (const p of c.parameters) {
        if (!p.rows.length) {
          box.append(h("p", { class: "rv-feature" }, h("span", { class: `rv-chip ${p.status}`, text: STATUS[p.status] }), h("strong", { text: p.label }),
            h("span", { class: "muted small", text: p.type })));
        } else {
          box.append(h("details", { class: "rv-change", open: c.parameters.length <= 8 },
            h("summary", {}, h("span", { class: `rv-chip ${p.status}`, text: STATUS[p.status] }), h("strong", { text: p.label })), table(p.rows, "")));
        }
      }
    }

    zoomTo(p) {
      if (!this.viewer || !this.sources) return;
      const items = new Map([...this.sources].filter(([, s]) => s.object === p.name).map(([name]) => [name, { elements: new Set() }]));
      if (items.size) this.viewer.fitSelection(items, null);
      else this.host.toast(`${p.label} is only in the ${p.status === "removed" ? "earlier" : "later"} version: choose Both.`, "info");
    }

    // -------------------------------------------------------------- a question over the window
    /** ``run`` returns (a promise of) true to close it. */
    sheet(title, body, ok, run, cancel = "Cancel") {
      const box = this.el.sheet;
      const back = document.activeElement;
      box.textContent = "";
      const go = h("button", { type: "submit", class: "btn primary", text: ok });
      const form = h("form", { class: "rv-card", role: "dialog", "aria-modal": "true", "aria-label": title,
        onsubmit: async (e) => {
          e.preventDefault();
          go.disabled = true;
          try { if (await run()) this.closeSheet(); } catch (err) { this.host.toast(err.message, "error"); } finally { go.disabled = false; }
        } },
      h("h2", { text: title }), ...body.filter(Boolean), h("div", { class: "dialog-buttons" }, button(cancel, () => this.closeSheet(), { class: "btn" }), go));
      form.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); this.closeSheet(); } });
      box.append(form);
      box.hidden = false;
      this.sheetBack = back;
      const first = form.querySelector("input:not([type=checkbox]), textarea, select") || go;
      first.focus();
      return form;
    }

    closeSheet() {
      if (this.el.sheet.hidden) return false;
      this.el.sheet.hidden = true;
      this.el.sheet.textContent = "";
      if (this.sheetBack && this.sheetBack.isConnected) this.sheetBack.focus();
      return true;
    }
  }

  /** What a file with these entries tells its reader, as lines for a sheet. */
  function contents(entries) {
    const names = [...new Set(entries.map((e) => e.author))];
    const said = entries.filter((e) => e.kind !== "state");
    const KIND = { comment: "", reply: "reply: ", approval: "approves: ", withdrawal: "withdraws an approval: " };
    return [
      h("p", {}, h("span", { text: `${plural(names.length, "name")}: ` }), h("strong", { text: names.join(", ") || "none" })),
      h("ul", { class: "rv-contents" }, ...said.map((e) => h("li", { text: `${e.author}, ${KIND[e.kind]}${e.text || "(no text)"}` })),
        entries.length > said.length ? h("li", { class: "muted", text: `${plural(entries.length - said.length, "mark")} of comments as resolved or open` }) : null),
    ];
  }

  window.CopilotReviewView = { ReviewView, h, when, plural, contents };
})();
