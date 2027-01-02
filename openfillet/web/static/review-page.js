/* OpenFillet: the page inside a review file (openfillet/web/review_package.py). It shows the review that
 * is in the page and keeps what the reader writes in memory until they save it as a file to send back.
 * It never loads or sends anything: the page's Content-Security-Policy forbids it. */
"use strict";

(() => {
  const { ReviewView, h, when, contents } = window.CopilotReviewView;
  const data = JSON.parse(document.getElementById("openfillet-review").textContent);
  const sent = new Set(data.entries.map((e) => e.id));
  let name = "";
  let saved = ""; // the ids of the new entries the last saved file has

  const toasts = h("div", { class: "toasts", "aria-live": "assertive" });
  function toast(text, kind = "info") {
    const t = h("div", { class: `toast ${kind}`, role: kind === "error" ? "alert" : "status", text });
    toasts.append(t);
    setTimeout(() => t.remove(), 7000);
  }

  const newId = () => [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
  const versions = [data.version, data.baseline].filter(Boolean);
  const mine = () => host.entries.filter((e) => !sent.has(e.id));
  const ids = (entries) => entries.map((e) => e.id).join(" ");

  function save(view) {
    const entries = mine();
    if (!entries.length) { toast("There is nothing to send back yet: write a comment or approve the version first."); return; }
    view.sheet("Save your comments", [
      h("p", { text: `Send the saved file back to ${data.sender || "the person who sent you this review"}. It holds:` }),
      ...contents(entries),
      h("p", { class: "muted small", text: "Nothing else is in it, and nothing was sent: this page does not use the network. Your comments are only in this window until you save them." }),
    ], "Save the file", () => {
      const reply = { app: data.app, kind: "reply", format: data.format, made_with: data.made_with, package: data.id, design: data.design,
        title: data.title, created: Date.now() / 1000, entries };
      const url = URL.createObjectURL(new Blob([JSON.stringify(reply, null, 1)], { type: "application/octet-stream" }));
      const stem = `${data.title} v${data.version.id} review - ${[...new Set(entries.map((e) => e.author))].slice(0, 3).join(", ")}`;
      const a = h("a", { href: url, download: `${stem.replace(/[\u0000-\u001f<>:"/\\|?*]/g, " ").slice(0, 150)}.ofreview` });
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      saved = ids(entries);
      toast(`Saved. Send the .ofreview file back to ${data.sender || "the sender"}.`, "ok");
      return true;
    });
  }

  const host = {
    title: data.title,
    note: [["rv-from", `${data.sender ? `From ${data.sender}, ` : ""}${when(data.created)}. Comment, then save the file and send it back.`],
      ...(data.message ? [["rv-said", data.message]] : [])],
    versions: versions.map((v) => ({ id: v.id, hash: v.hash, time: v.time, label: "", current: false })),
    shown: data.version.id,
    baseline: data.baseline ? data.baseline.id : 0,
    entries: data.entries,
    canDelete: (e) => !sent.has(e.id),
    load: async (id) => versions.find((v) => v.id === id),
    compare: async (before, after) => {
      if (after !== data.version.id) throw new Error(`This review compares v${data.version.id} with v${before === data.version.id ? after : before}, not the other way round.`);
      return data.comparison;
    },
    add: async (entry) => ({ ...entry, id: newId(), time: Date.now() / 1000 }),
    remove: async (entry) => [entry.id, ...host.entries.filter((e) => e.thread === entry.id || e.target === entry.id).map((e) => e.id)],
    name: (text) => { if (text !== undefined) name = text.trim().slice(0, 80); return name; },
    actions: [{ text: "Save my comments…", title: "Save a file with what you wrote, to send back", primary: true, run: save }],
    toast,
  };

  document.body.append(toasts);
  const view = new ReviewView(document.getElementById("review-root"), host);
  document.getElementById("review-root").reviewView = view; // for tests and the browser console
  window.addEventListener("beforeunload", (e) => {
    if (ids(mine()) !== saved || view.writing()) { e.preventDefault(); e.returnValue = ""; }
  });
})();
