/* OpenFillet: reviews in the app. Opens the review window (review-view.js) for a project or for a review
 * somebody sent, makes the file to send after showing what is in it, and adds the files that come back.
 * The server side is openfillet/web/review.py. app.js starts this with CopilotReview.init({...}). */
"use strict";

(() => {
  const NAME_KEY = "openfillet-review-name"; // stays in this browser until a comment carries it
  let ctx = null; // what app.js passes to init()
  let view = null;
  let open = null; // {project} or {review}: what the window shows
  let received = [];
  const els = {};
  const { h, plural, when, contents } = window.CopilotReviewView;
  const KINDS = /\.(ofreview|html?)$/i;

  const isReview = (file) => KINDS.test(file.name);

  function toast(text, kind = "info", ms = 7000) {
    if (!els.dialog.open) { ctx.toast(text, kind, ms); return; }
    const t = h("div", { class: `toast ${kind}`, role: kind === "error" ? "alert" : "status", text }); // over the dialog
    els.toasts.append(t);
    setTimeout(() => t.remove(), ms);
  }

  function name(text) {
    try {
      if (text !== undefined) {
        els.name = text.trim().slice(0, 80);
        if (els.name) localStorage.setItem(NAME_KEY, els.name); else localStorage.removeItem(NAME_KEY);
      } else if (els.name === undefined) {
        els.name = localStorage.getItem(NAME_KEY) || "";
      }
    } catch (_) { els.name = els.name || ""; } // storage is off: remembered while the page is open
    return els.name;
  }

  async function post(url, file) {
    const res = await fetch(url, { method: "POST", headers: { "X-OpenFillet": "1", "Content-Type": "application/octet-stream" }, body: file });
    let data = null;
    try { data = await res.json(); } catch (_) { /* not JSON */ }
    if (!res.ok) throw new Error((data && data.error) || `${res.status} ${res.statusText}`);
    return data;
  }

  /** Save a file the server has ready. */
  function save(url) {
    const a = h("a", { href: url, download: "" });
    document.body.append(a);
    a.click();
    a.remove();
  }

  // ------------------------------------------------------------------ the window
  function show() {
    if (!view) view = new window.CopilotReviewView.ReviewView(els.root, null);
    if (!els.dialog.open) els.dialog.showModal();
  }

  function close() {
    if (view && view.writing() && !window.confirm("Close the review? What you typed but did not add is lost.")) return;
    els.dialog.close();
    open = null;
    if (view) view.leave();
  }

  const common = (base) => {
    const loaded = new Map();
    return {
      toast, name, close,
      add: (entry) => ctx.api("POST", `${base}/entries`, entry),
      remove: async (entry) => (await ctx.api("DELETE", `${base}/entries/${entry.id}`)).deleted,
      keep: async (key, get) => { // the two versions looked at last: going back and forth does not wait
        if (!loaded.has(key)) { loaded.set(key, await get()); if (loaded.size > 3) loaded.delete(loaded.keys().next().value); }
        return loaded.get(key);
      },
    };
  };

  /** The review of the open project. ``version`` and ``baseline`` choose what is shown (0: the current one). */
  async function openProjectReview(version = 0, baseline = 0) {
    const pid = ctx.projectId();
    if (!pid) return;
    const base = `/api/projects/${pid}/review`;
    const main = ctx.viewer();
    const now = !version && !baseline && main ? main.current() : null;
    const picked = now ? main.selection().find((s) => s.object === now.object) : null;
    const pick = now ? { object: now.object, element: now.element, point: now.element && picked ? picked.points[now.element] : null } : null;
    let data;
    try {
      data = await ctx.api("GET", base);
    } catch (err) { ctx.toast(err.message, "error"); return; }
    if (pid !== ctx.projectId()) return;
    if (!data.versions.length) { ctx.toast("There is nothing to review yet: the model is empty.", "info"); return; }
    const current = data.versions.find((v) => v.current) || data.versions[0];
    open = { project: pid, base };
    show();
    const shared = common(base);
    await view.open({
      ...shared,
      title: `Review: ${data.title}`,
      note: null,
      versions: data.versions,
      shown: version || current.id,
      baseline,
      entries: data.entries,
      canDelete: () => true,
      load: (id) => shared.keep(id, () => ctx.api("GET", `${base}/versions/${id}`)),
      compare: (a, b) => shared.keep(`${a} ${b}`, () => ctx.api("GET", `${base}/compare/${a}/${b}`)),
      ask: (text) => { els.dialog.close(); open = null; view.leave(); ctx.ask(text); },
      actions: [
        { text: "Add a reply file…", title: "Add the comments of an .ofreview file that came back", run: () => els.input.click() },
        { text: "Send for review…", title: "Make one file to send: it opens in any browser, and in OpenFillet", primary: true, run: (v) => send(v, data.title) },
      ],
    }, pick);
  }

  async function openReceived(rid) {
    const base = `/api/reviews/${rid}`;
    let data;
    try {
      data = await ctx.api("GET", base);
    } catch (err) { ctx.toast(err.message, "error"); refresh(); return; }
    const sent = new Set(data.sent);
    const versions = [data.version, data.baseline].filter(Boolean);
    const shared = common(base);
    open = { review: rid, base };
    show();
    await view.open({
      ...shared,
      title: `Review: ${data.title}`,
      note: [["rv-from", `${data.sender ? `From ${data.sender}, ` : ""}${when(data.created)}. Comment, then save the reply and send it back.`],
        ...(data.message ? [["rv-said", data.message]] : [])],
      versions: versions.map((v) => ({ id: v.id, hash: v.hash, time: v.time, label: "", current: false })),
      shown: data.version.id,
      baseline: data.baseline ? data.baseline.id : 0,
      entries: data.entries,
      canDelete: (e) => !sent.has(e.id),
      load: async (id) => versions.find((v) => v.id === id),
      compare: async () => data.comparison,
      actions: [
        { text: "Delete review", title: "Remove this review from this computer", run: () => removeReceived(rid, data.title) },
        { text: "Save the reply…", title: "Save a file with what you wrote, to send back", primary: true, run: (v) => reply(v, base, data.sender, sent) },
      ],
    });
  }

  function reply(v, base, sender, sent) {
    const entries = v.host.entries.filter((e) => !sent.has(e.id));
    if (!entries.length) { toast("There is nothing to send back yet: write a comment or approve the version first."); return; }
    v.sheet("Save the reply", [
      h("p", { text: `Send the saved file back to ${sender || "the person who sent you this review"}. It holds:` }),
      ...contents(entries),
      h("p", { class: "muted small", text: "OpenFillet sends nothing itself." }),
    ], "Save the file", () => { save(`${base}/reply`); toast("Saved. Send the .ofreview file back.", "ok"); return true; });
  }

  async function removeReceived(rid, title) {
    if (!window.confirm(`Delete the review of ${title}, with the comments you wrote in it?`)) return;
    try {
      await ctx.api("DELETE", `/api/reviews/${rid}`);
      view.drafts.clear();
      close();
    } catch (err) { toast(err.message, "error"); }
    refresh();
  }

  // ------------------------------------------------------------------ sending
  function send(v, title) {
    if (!v.shown) return;
    const version = v.shown;
    const field = (label, input) => h("label", { class: "rv-field" }, h("span", { text: label }), input);
    const inputs = {
      title: h("input", { class: "rv-input", value: title, maxlength: 120, required: true }),
      sender: h("input", { class: "rv-input", value: name(), maxlength: 80, autocomplete: "name", placeholder: "Optional" }),
      baseline: h("select", { class: "rv-select" }, h("option", { value: 0, text: "nothing" })),
      message: h("textarea", { class: "rv-text", rows: 3, maxlength: 5000, placeholder: "What should they look at? (optional)" }),
      comments: h("input", { type: "checkbox", checked: v.host.entries.length > 0, disabled: !v.host.entries.length }),
    };
    for (const o of v.host.versions) {
      if (o.id === version.id) continue;
      inputs.baseline.append(h("option", { value: o.id, text: `v${o.id} · ${when(o.time)}`, selected: v.before && v.before.id === o.id }));
    }
    v.sheet(`Send version ${version.id} for review`, [
      h("p", { text: "This makes one file to send by e-mail or chat. It opens in any browser without OpenFillet or FreeCAD, and in OpenFillet. What they write comes back as a small file, which you add here." }),
      field("Title", inputs.title), field("Your name", inputs.sender), field("Show what changed since", inputs.baseline), field("Message", inputs.message),
      h("label", { class: "rv-check" }, inputs.comments, h("span", { text: v.host.entries.length
        ? `Include the comments and approvals so far, with their authors’ names (${v.host.entries.filter((e) => e.kind !== "state").length})` : "There are no comments to include" })),
    ], "Next: check what it holds", async () => {
      const made = await ctx.api("POST", `${open.base}/package`, { version: version.id, baseline: Number(inputs.baseline.value) || undefined,
        title: inputs.title.value, sender: inputs.sender.value, message: inputs.message.value, comments: inputs.comments.checked });
      if (inputs.sender.value.trim() && !name()) name(inputs.sender.value);
      check(v, made);
      return false; // the next question took its place
    });
  }

  /** What is in the file, read back from it by the server, before it can be saved. */
  function check(v, made) {
    const c = made.contents;
    const url = `${open.base}/package/${made.token}`;
    const size = c.bytes < 1048576 ? `${Math.max(1, Math.round(c.bytes / 1024))} KB` : `${(c.bytes / 1048576).toFixed(1)} MB`;
    const list = (title, items) => (items.length ? h("details", { class: "rv-holds", open: items.length <= 8 }, h("summary", { text: title }),
      h("ul", { class: "rv-contents" }, ...items.slice(0, 500).map((text) => h("li", { text })),
        items.length > 500 ? h("li", { class: "muted", text: `and ${items.length - 500} more` }) : null)) : null);
    const SAYS = { comment: "", reply: "reply: ", approval: "approves: ", withdrawal: "withdraws an approval: " };
    v.sheet("What the file holds", [
      h("p", {}, h("strong", { text: made.name }), h("span", { class: "muted", text: ` ${size}` })),
      h("ul", { class: "rv-contents" },
        h("li", { text: `Title: ${c.title}` }),
        h("li", { text: c.sender ? `Sender: ${c.sender}` : "No sender’s name" }),
        h("li", { text: c.message ? `Message: ${c.message}` : "No message" }),
        h("li", { text: `Version ${c.version} as a 3D picture of ${plural(c.triangles, "triangle")}, with its size, volume and mass${c.baseline ? `; the same of version ${c.baseline}` : ""}` })),
      list(`${plural(c.parts.length, "part name")}`, c.parts),
      list(`${plural(c.changed_parts.length, "changed part")}`, c.changed_parts.map(([label, status]) => `${label}: ${status}`)),
      list(`${plural(c.parameters.length, "changed parameter")}`, c.parameters.map(([label, what, a, b]) => `${label}, ${what}: ${a} → ${b}`)),
      list(`${plural(c.entries.length, "comment, reply or approval", "comments, replies and approvals")} from ${c.people.join(", ")}`,
        c.entries.map((e) => `${e.author}, ${SAYS[e.kind]}${e.text || "(no text)"}`)),
      h("p", { class: "muted small", text: "The FreeCAD model, your files, the conversation and what you asked the copilot for are not in it. But anyone who gets the file can measure the shape from its triangles, and can pass it on." }),
    ], "Save the file", () => {
      save(url);
      toast(`Saved ${made.name}. Send it, and add the .ofreview file you get back with “Add a reply file”.`, "ok", 10000);
      return true;
    });
  }

  // ------------------------------------------------------------------ files that come in
  function tell(m) {
    const more = [];
    if (m.known) more.push(`${m.known} ${m.known === 1 ? "was" : "were"} here already`);
    if (m.deleted) more.push(`${m.deleted} you deleted earlier ${m.deleted === 1 ? "stays" : "stay"} deleted`);
    if (m.unreadable) more.push(`${m.unreadable} could not be read`);
    const tail = more.length ? ` (${more.join(", ")})` : "";
    toast(m.added ? `Added ${plural(m.added, "entry", "entries")} from ${m.people.join(", ")}${tail}.` : `Nothing new in this file${tail}.`, m.added ? "ok" : "info", 10000);
  }

  /** A review file the user chose or dropped. */
  async function openFile(file) {
    const max = 256 * 1048576;
    try {
      if (file.size > max) throw new Error("it is larger than 256 MB");
      if (open && /\.ofreview$/i.test(file.name)) { // the window is open: it is for what the window shows
        const here = open;
        const merged = await post(`${here.base}/file`, file);
        if (open === here) {
          view.host.entries = (await ctx.api("GET", here.base)).entries;
          view.render();
        }
        tell(merged);
        return;
      }
      const got = await post("/api/reviews", file);
      await refresh();
      if (open) { view.drafts.clear(); close(); }
      if (got.review) await openReceived(got.review);
      else {
        if (ctx.projectId() !== got.project) await ctx.openProject(got.project);
        await openProjectReview();
      }
      if (got.merged) tell(got.merged);
    } catch (err) {
      toast(`Could not open ${file.name}: ${err.message}`, "error", 10000);
    }
  }

  async function refresh() {
    try { received = (await ctx.api("GET", "/api/reviews")).reviews; } catch (_) { return; }
    els.section.hidden = !received.length;
    els.list.textContent = "";
    for (const r of received) {
      els.list.append(h("li", {}, h("button", { type: "button", class: "rv-item", title: `Received ${when(r.received)}`, onclick: () => openReceived(r.id) },
        h("span", { text: r.title }), h("span", { class: "muted small", text: `${r.sender ? `from ${r.sender}, ` : ""}v${r.version}` }))));
    }
  }

  /** Commands for the search box. */
  function commands() {
    return [
      { id: "review", title: "Review: comments, compare and approve…", run: () => openProjectReview(), project: true,
        detail: "Comment on faces and parts, compare two versions, approve one, send it to someone",
        keywords: ["review", "comment", "approve", "compare", "diff", "share", "send", "team", "changes"] },
      { id: "open-review", title: "Open a review file…", run: () => els.input.click(),
        detail: "A review somebody sent you, or a reply to yours",
        keywords: ["review", "open", "ofreview", "html", "comments", "reply", "merge"] },
    ];
  }

  function init(options) {
    ctx = options;
    els.toasts = h("div", { class: "toasts", "aria-live": "assertive" });
    els.root = h("div", { class: "rv-root" });
    els.input = h("input", { type: "file", id: "review-input", accept: ".ofreview,.html,.htm", hidden: true, onchange: () => {
      const file = els.input.files[0];
      els.input.value = "";
      if (file) openFile(file);
    } });
    els.dialog = h("dialog", { id: "review-dialog", class: "review-dialog", "aria-labelledby": "review-title" }, els.root, els.toasts);
    els.dialog.addEventListener("cancel", (e) => { e.preventDefault(); if (!view || !view.closeSheet()) close(); });
    document.body.append(els.dialog, els.input);

    ctx.head.prepend(h("button", { type: "button", id: "review-open", class: "btn", text: "Review",
      title: "Comment on the model, compare versions, approve one, and send it to someone for review", onclick: () => openProjectReview() }));
    ctx.importButton.after(h("button", { type: "button", id: "review-file", class: "btn block", text: "Open review…",
      title: "Open a review somebody sent you, or the reply to one you sent", onclick: () => els.input.click() }));
    els.list = h("ul", { class: "rv-items" });
    els.section = h("nav", { class: "rv-received", "aria-label": "Reviews you received", hidden: true }, h("h2", { text: "Reviews received" }), els.list);
    ctx.projects.after(els.section);
    refresh();
  }

  window.CopilotReview = { init, isReview, openFile, open: openProjectReview, commands };
})();
