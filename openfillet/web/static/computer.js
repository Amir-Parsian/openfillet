/* OpenFillet: Settings > This computer (the desktop app only).
 *
 * How OpenFillet is installed, adding its MCP server to other AI apps, and uninstalling it. These work
 * on the installed program, not on FreeCAD, so the page asks the desktop app itself through its private
 * control address (state.info.control; EngineControl in desktop/engine.py), never the engine. The
 * launcher's side is desktop/computer.py. */
"use strict";

(() => {
  const $ = (sel) => document.querySelector(sel);
  let deps = null; // { h, toast, control: () => {url, key} | null, onUninstall }
  let info = null;
  let busy = false;

  const f = {
    about: $("#pc-about"), root: $("#pc-root"), python: $("#pc-python"), clients: $("#pc-clients"),
    entry: $("#pc-entry"), result: $("#pc-result"), removeData: $("#pc-remove-data"), projects: $("#pc-projects"),
    freecadRow: $("#pc-freecad-row"), removeFreecad: $("#pc-remove-freecad"), uninstall: $("#pc-uninstall"),
  };

  /** POST <control>/<action>?<query> with the key as the body; the app answers {ok, result} or {error}. */
  async function ask(action, query) {
    const c = deps.control();
    if (!c) throw new Error("only the desktop app can do this");
    const qs = new URLSearchParams(query || {}).toString();
    const res = await fetch(`${c.url}/${action}${qs ? "?" + qs : ""}`, { method: "POST", body: c.key, cache: "no-store" });
    let body = {};
    try { body = await res.json(); } catch (err) { /* no JSON: the status says it */ }
    if (!res.ok) throw new Error(body.error || `${res.status} ${res.statusText}`);
    return body.result;
  }

  function setResult(text, kind) {
    f.result.textContent = text || "";
    f.result.className = "small" + (kind === "error" ? " error" : kind === "ok" ? " ok" : "");
  }

  function available() {
    return Boolean(deps && deps.control());
  }

  function renderClients() {
    const { h } = deps;
    f.clients.textContent = "";
    const shown = info.clients.filter((c) => c.available || c.connected);
    const missing = info.clients.filter((c) => !c.available && !c.connected);
    for (const c of shown) {
      const button = h("button", {
        type: "button", class: "btn", disabled: busy,
        text: c.connected ? "Remove" : "Add",
        "aria-label": `${c.connected ? "Remove OpenFillet from" : "Add OpenFillet to"} ${c.label}`,
        onclick: () => (c.connected ? disconnect(c) : connect(c)),
      });
      f.clients.append(h("li", {},
        h("span", { class: "pc-name", text: c.label }),
        h("span", { class: "muted small", text: c.connected ? "added" : "" }),
        button));
    }
    if (!shown.length) {
      f.clients.append(h("li", { class: "muted small", text: "None of the AI apps OpenFillet knows was found on this computer." }));
    }
    if (missing.length) {
      f.clients.append(h("li", { class: "muted small", text: `Not found here: ${missing.map((c) => c.label).join(", ")}.` }));
    }
  }

  function render() {
    const inst = info.installation;
    f.about.textContent = `OpenFillet ${info.version}, installed with ${inst.description}` + (inst.where ? ` (${inst.where})` : "") + ".";
    if (!f.root.value) f.root.value = info.root;
    f.entry.textContent = JSON.stringify({ mcpServers: { openfillet: info.entry } }, null, 2);
    f.projects.textContent = `(${info.project_count} project${info.project_count === 1 ? "" : "s"} in ${info.projects})`;
    f.freecadRow.hidden = !info.freecad.length;
    renderClients();
  }

  async function load(keepResult) {
    if (!available()) return;
    if (!keepResult) setResult("");
    try {
      info = await ask("computer");
      render();
    } catch (err) {
      setResult(`Could not read how OpenFillet is installed: ${err.message}`, "error");
    }
  }

  async function connect(c) {
    if (busy) return;
    busy = true;
    renderClients();
    try {
      const done = await ask("mcp-connect", { client: c.id, root: f.root.value.trim(), python: f.python.checked ? "1" : "0" });
      setResult(`Added OpenFillet to ${done.label}. ${done.restart}`, "ok");
    } catch (err) {
      setResult(`Could not add OpenFillet to ${c.label}: ${err.message}`, "error");
    }
    busy = false;
    await load(true);
  }

  async function disconnect(c) {
    if (busy) return;
    busy = true;
    renderClients();
    try {
      await ask("mcp-disconnect", { client: c.id });
      setResult(`Removed OpenFillet from ${c.label}.`, "ok");
    } catch (err) {
      setResult(`Could not remove OpenFillet from ${c.label}: ${err.message}`, "error");
    }
    busy = false;
    await load(true);
  }

  async function uninstall() {
    if (busy) return;
    const data = f.removeData.checked;
    const freecad = !f.freecadRow.hidden && f.removeFreecad.checked;
    const lines = ["Uninstall OpenFillet from this computer? OpenFillet closes first."];
    lines.push(data ? `Your ${info.project_count} project(s), your settings and API keys are deleted too. This cannot be undone.`
      : "Your projects and settings are kept, so a later install finds them again.");
    if (freecad) lines.push("The FreeCAD that OpenFillet installed is removed too.");
    if (!confirm(lines.join("\n\n"))) return;
    busy = true;
    f.uninstall.disabled = true;
    try {
      await ask("uninstall", { data: data ? "1" : "0", freecad: freecad ? "1" : "0" });
      deps.onUninstall();
    } catch (err) {
      busy = false;
      f.uninstall.disabled = false;
      deps.toast(`Could not uninstall: ${err.message}`, "error");
    }
  }

  function init(dependencies) {
    deps = dependencies;
    f.uninstall.addEventListener("click", uninstall);
  }

  window.CopilotComputer = { init, load, available };
})();
