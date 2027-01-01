/* OpenFillet: the Settings dialog (model profiles, API keys, behaviour).
 *
 * The server never sends an API key. A profile says whether one is saved (has_saved_key) or comes
 * from the environment (env_key; env_pending until the user allowed the profile's service, because the
 * environment is not read before that); the page sends api_key only when the user typed a new one or
 * removed the saved one. Saved keys live in the system's secure storage (draft.key_storage says which).
 * A saved key stays only while the base URL points to the same server (scheme, host, port); the server
 * drops it otherwise, and the page says so before saving. */
"use strict";

(() => {
  const $ = (sel) => document.querySelector(sel);
  const KIND_LABELS = {
    anthropic: "Anthropic (Claude)",
    openai: "OpenAI-compatible Chat Completions (Ollama, LM Studio, OpenRouter, …)",
    openai_responses: "OpenAI Responses API (GPT-6.1 and later)",
    gemini: "Google Gemini",
  };
  const PROFILE_KEYS = ["id", "name", "kind", "model", "base_url", "preset", "api_key_env", "max_tokens", "stream",
    "timeout", "options", "extra_headers", "context_window"];

  let deps = null; // { api, toast, h, onSaved }
  let draft = null; // the settings being edited
  let current = -1; // index of the profile in the form
  let busy = false;
  let shown = []; // the models in the open list
  let active = -1; // index in `shown` of the highlighted one

  const dialog = $("#settings-dialog");
  const f = {
    form: $("#settings-form"), list: $("#st-profiles"), add: $("#st-add"), addMenu: $("#st-add-menu"),
    duplicate: $("#st-duplicate"), remove: $("#st-remove"), name: $("#st-name"), kind: $("#st-kind"),
    url: $("#st-url"), model: $("#st-model"), modelList: $("#st-model-list"), modelToggle: $("#st-model-toggle"),
    fetch: $("#st-fetch"),
    key: $("#st-key"), keyRemove: $("#st-key-remove"), keyNote: $("#st-key-note"), keyEnv: $("#st-key-env"),
    maxTokens: $("#st-max-tokens"), window: $("#st-window"), stream: $("#st-stream"), options: $("#st-options"),
    headers: $("#st-headers"), test: $("#st-test"), isDefault: $("#st-default"), result: $("#st-result"),
    note: $("#st-note"), auto: $("#st-auto"), context: $("#st-context"), steps: $("#st-steps"),
    instructions: $("#st-instructions"), compact: $("#st-compact"), keep: $("#st-keep"),
    threshold: $("#st-threshold"), summary: $("#st-summary"), tools: $("#st-tools"), error: $("#st-error"),
    path: $("#st-path"), save: $("#st-save"), cancel: $("#st-cancel"),
    tabs: [$("#st-tab-models"), $("#st-tab-behaviour"), $("#st-tab-computer")],
    panels: [$("#st-panel-models"), $("#st-panel-behaviour"), $("#st-panel-computer")],
  };

  // Cost and limits (Behaviour tab): input id -> setting
  const BUDGET_FIELDS = [["st-budget-turn-usd", "budget_turn_usd"], ["st-budget-turn-tokens", "budget_turn_tokens"],
    ["st-budget-day-usd", "budget_day_usd"], ["st-budget-day-tokens", "budget_day_tokens"],
    ["st-budget-project-usd", "budget_project_usd"], ["st-budget-project-tokens", "budget_project_tokens"]];

  function fillCost() {
    for (const [id, key] of BUDGET_FIELDS) if ($(`#${id}`)) $(`#${id}`).value = draft[key] || 0;
    if ($("#st-loop-guard")) $("#st-loop-guard").checked = draft.loop_guard !== false;
    if ($("#st-lean")) $("#st-lean").checked = draft.tool_set === "lean";
  }

  function storeCost() {
    for (const [id, key] of BUDGET_FIELDS) if ($(`#${id}`)) draft[key] = Math.max(0, Number($(`#${id}`).value) || 0);
    if ($("#st-loop-guard")) draft.loop_guard = $("#st-loop-guard").checked;
    if ($("#st-lean")) draft.tool_set = $("#st-lean").checked ? "lean" : "full";
  }

  function costBody() {
    const body = { loop_guard: draft.loop_guard !== false, tool_set: draft.tool_set === "lean" ? "lean" : "full" };
    for (const [, key] of BUDGET_FIELDS) {
      const value = Number(draft[key]) || 0;
      body[key] = key.endsWith("_tokens") ? Math.round(value) : value;
    }
    return body;
  }

  const newId = () => [...crypto.getRandomValues(new Uint8Array(4))].map((b) => b.toString(16).padStart(2, "0")).join("");
  const clone = (v) => JSON.parse(JSON.stringify(v));

  function showError(text) {
    f.error.textContent = text || "";
    f.error.hidden = !text;
  }

  function setResult(text, kind) {
    f.result.textContent = text || "";
    f.result.className = `small${kind ? ` ${kind}` : ""}`;
  }

  // ------------------------------------------------------------------
  // tabs
  // ------------------------------------------------------------------
  function showTab(index) {
    if (index === 1 && !storeProfile()) return;
    f.tabs.forEach((tab, i) => {
      tab.setAttribute("aria-selected", String(i === index));
      tab.tabIndex = i === index ? 0 : -1;
      f.panels[i].hidden = i !== index;
    });
    if (index === 1) {
      renderSummaryChoices();
      refreshConsent();
    }
    if (index === 2 && window.CopilotComputer) window.CopilotComputer.load();  // computer.js
  }

  /** The allowed model services, fresh: a question answered while the dialog was open may have added one. */
  async function refreshConsent() {
    if (!window.CopilotConsent) return;
    try {
      draft.consent = await deps.api("GET", "/api/consent");
    } catch (_) { /* keep what the dialog opened with */ }
    window.CopilotConsent.renderSettings($("#st-consent"), draft.consent, deps.api, deps.toast);
  }

  // ------------------------------------------------------------------
  // profiles
  // ------------------------------------------------------------------
  /** The server a profile's key goes to; the same rule as endpoint_origin in config.py. */
  function origin(kind, url) {
    if (!url) return `default:${kind}`;
    try {
      const u = new URL(url);
      return `${u.protocol}//${u.host}`;
    } catch (_) {
      return url.toLowerCase();
    }
  }

  function keyState(p) {
    if (typeof p.api_key === "string") return p.api_key ? "new" : "removed";
    if (p.has_saved_key && p.savedOrigin && origin(p.kind, p.base_url) !== p.savedOrigin) return "moved";
    if (p.has_saved_key) return "saved";
    if (p.env_pending) return "env-pending";
    return p.env_key ? "env" : "none";
  }

  function isReady(p) {
    return !p.needs_key || ["new", "saved", "env", "env-pending"].includes(keyState(p));
  }

  /** Where saved keys are kept, in words: "in the macOS Keychain", or the settings file. */
  function keyPlace() {
    const ks = draft.key_storage || {};
    return ks.secure ? `in the ${ks.label}` : "in the settings file, readable only by you";
  }

  function renderList() {
    const { h } = deps;
    f.list.textContent = "";
    draft.profiles.forEach((p, i) => {
      const badges = [];
      if (p.id === draft.active_profile) badges.push(h("span", { class: "st-badge", text: "default" }));
      if (!isReady(p)) badges.push(h("span", { class: "st-badge warn", text: "no key" }));
      f.list.append(h("li", {},
        h("button", { type: "button", class: "st-profile", "aria-current": i === current ? "true" : null,
          onclick: () => selectProfile(i) },
        h("span", { class: "st-pname", text: p.name || "(no name)" }),
        h("span", { class: "st-pmodel muted small", text: p.model }),
        ...badges)));
    });
    f.remove.disabled = draft.profiles.length <= 1;
  }

  function fillForm() {
    const p = draft.profiles[current];
    f.name.value = p.name;
    f.kind.value = p.kind;
    f.url.value = p.base_url;
    f.model.value = p.model;
    refreshModelPicker();
    f.keyEnv.value = p.api_key_env;
    f.maxTokens.value = p.max_tokens;
    f.window.value = p.context_window || 0;
    f.stream.checked = !!p.stream;
    f.options.value = JSON.stringify(p.options || {}, null, 1);
    f.headers.value = p.extra_headers && Object.keys(p.extra_headers).length ? JSON.stringify(p.extra_headers) : "";
    f.isDefault.checked = p.id === draft.active_profile;
    f.note.textContent = p.note || "";
    setResult("");
    fillKey();
  }

  function fillKey() {
    const p = draft.profiles[current];
    const state = keyState(p);
    f.key.value = state === "new" ? p.api_key : "";
    f.key.placeholder = {
      saved: "A key is saved. Type a new one to replace it.",
      env: `Using ${p.api_key_env} from the environment`,
      "env-pending": `Paste your API key, or allow this service to use ${p.api_key_env}`,
      none: p.needs_key ? "Paste your API key" : "Not needed for this provider",
      removed: p.needs_key ? "Paste your API key" : "Not needed for this provider",
      moved: "Paste the API key for the new server",
      new: "",
    }[state];
    f.keyRemove.hidden = state !== "saved";
    const ks = draft.key_storage || {};
    const warn = ks.secure ? "" : ` ${ks.note || ""}`;
    f.keyNote.classList.toggle("key-storage-warn", !ks.secure && ["saved", "new"].includes(state));
    f.keyNote.textContent = {
      saved: ks.secure ? `The saved key is kept on this computer ${keyPlace()}.` : `The saved key is kept on this computer.${warn}`,
      env: "",
      "env-pending": `OpenFillet reads ${p.api_key_env} from the environment only after you allow `
        + `${p.service || "this service"}; it asks before the first request.`,
      removed: "The saved key will be removed when you save.",
      moved: "The base URL now points to another server, so the saved key will not be sent there: it is "
        + "removed when you save. Enter the key again.",
      none: p.needs_key
        ? `This provider needs a key${p.api_key_env ? `, here or in the environment variable ${p.api_key_env}` : ""}.`
        : "",
      new: ks.secure ? `The key is saved on this computer ${keyPlace()}.` : `The key is saved on this computer.${warn}`,
    }[state];
  }

  /** Copy the form into the draft. Returns false (and says why) when a field cannot be read. */
  function storeProfile() {
    if (current < 0 || !draft) return true;
    const p = draft.profiles[current];
    let options;
    let headers;
    try {
      options = JSON.parse(f.options.value.trim() || "{}");
      headers = JSON.parse(f.headers.value.trim() || "{}");
      const isObject = (v) => v && typeof v === "object" && !Array.isArray(v);
      if (!isObject(options) || !isObject(headers)) throw new Error("write a JSON object, for example {}");
    } catch (err) {
      showError(`${p.name}: the provider options or extra headers are not valid JSON (${err.message}).`);
      return false;
    }
    p.name = f.name.value.trim();
    p.kind = f.kind.value;
    p.base_url = f.url.value.trim();
    p.model = f.model.value.trim();
    p.api_key_env = f.keyEnv.value.trim();
    p.max_tokens = Number(f.maxTokens.value) || 0;
    p.context_window = Number(f.window.value) || 0;
    p.stream = f.stream.checked;
    p.options = options;
    p.extra_headers = headers;
    if (f.key.value.trim()) p.api_key = f.key.value.trim();
    else if (keyState(p) === "new") delete p.api_key;
    if (f.isDefault.checked) draft.active_profile = p.id;
    showError("");
    return true;
  }

  function selectProfile(index) {
    if (index !== current && !storeProfile()) return;
    current = index;
    fillForm();
    renderList();
  }

  function addProfile(preset) {
    if (!storeProfile()) return;
    const p = {
      id: newId(), name: preset.label, kind: preset.kind, model: preset.model, base_url: preset.base_url,
      preset: preset.id, api_key_env: preset.api_key_env, max_tokens: preset.max_tokens, stream: true, timeout: 600,
      options: clone(preset.options || {}), extra_headers: {}, context_window: 0,
      has_saved_key: false, env_key: false, needs_key: preset.needs_key, note: preset.note,
    };
    const names = new Set(draft.profiles.map((x) => x.name));
    for (let n = 2; names.has(p.name); n++) p.name = `${preset.label} ${n}`;
    draft.profiles.push(p);
    current = draft.profiles.length - 1;
    fillForm();
    renderList();
    f.name.focus();
  }

  function duplicateProfile() {
    if (current < 0 || !storeProfile()) return;
    const source = draft.profiles[current];
    const p = clone(source);
    p.id = newId();
    p.name = `${source.name} copy`;
    // The saved key belongs to the original profile; the copy needs its own (or the environment's).
    delete p.api_key;
    p.has_saved_key = false;
    if (typeof source.api_key === "string" && source.api_key) p.api_key = source.api_key;
    draft.profiles.push(p);
    current = draft.profiles.length - 1;
    fillForm();
    renderList();
  }

  function removeProfile() {
    if (current < 0 || draft.profiles.length <= 1) return;
    const [gone] = draft.profiles.splice(current, 1);
    if (draft.active_profile === gone.id) draft.active_profile = draft.profiles[0].id;
    if (draft.summary_profile === gone.id) draft.summary_profile = "";
    current = Math.min(current, draft.profiles.length - 1);
    showError("");
    fillForm();
    renderList();
  }

  function profileBody(p) {
    const body = {};
    for (const key of PROFILE_KEYS) body[key] = p[key];
    if (typeof p.api_key === "string") body.api_key = p.api_key;
    return body;
  }

  async function probe(button, url, done) {
    if (busy || !storeProfile()) return;
    busy = true;
    const label = button.textContent;
    button.disabled = true;
    button.textContent = "Working…";
    setResult("");
    try {
      done(await deps.api("POST", url, { profile: profileBody(draft.profiles[current]) }));
    } catch (err) {
      setResult(err.message, "error");
    } finally {
      busy = false;
      button.disabled = false;
      button.textContent = label;
    }
  }

  // ------------------------------------------------------------------
  // the Model field: any text, or one of the models "Fetch models" listed
  // ------------------------------------------------------------------
  // The list is the page's own: a <datalist> shows only the entries that match the text already in the
  // field, so a preset's model name hid every model the endpoint really has.
  const fetched = () => (current >= 0 && draft && draft.profiles[current].fetched_models) || [];
  const listOpen = () => !f.modelList.hidden;

  function refreshModelPicker() {
    closeModels();
    const any = fetched().length > 0;
    f.modelToggle.hidden = !any;
    f.model.parentElement.classList.toggle("has-list", any);
  }

  /** The list belongs to the server it came from: a new base URL or protocol drops it. */
  function forgetModels() {
    delete draft.profiles[current].fetched_models;
    refreshModelPicker();
  }

  function setActive(index) {
    active = index;
    [...f.modelList.children].forEach((li, i) => li.classList.toggle("active", i === index));
    const li = index >= 0 ? f.modelList.children[index] : null;
    if (li) {
      f.model.setAttribute("aria-activedescendant", li.id);
      // not scrollIntoView: that would scroll the dialog too
      if (li.offsetTop < f.modelList.scrollTop) f.modelList.scrollTop = li.offsetTop;
      else if (li.offsetTop + li.offsetHeight > f.modelList.scrollTop + f.modelList.clientHeight) {
        f.modelList.scrollTop = li.offsetTop + li.offsetHeight - f.modelList.clientHeight;
      }
    } else f.model.removeAttribute("aria-activedescendant");
  }

  /** Open the list: every fetched model, or with `filter` only those that contain that text. */
  function openModels(filter) {
    const { h } = deps;
    const all = fetched();
    if (!all.length) return;
    const text = (filter || "").toLowerCase();
    const value = f.model.value.trim();
    shown = text ? all.filter((m) => m.toLowerCase().includes(text)) : all;
    f.modelList.textContent = "";
    shown.forEach((m, i) => {
      f.modelList.append(h("li", { role: "option", id: `st-model-option-${i}`, text: m,
        "aria-selected": String(m === value),
        onmousedown: (e) => e.preventDefault(), // the field keeps the focus
        onmousemove: () => { if (active !== i) setActive(i); },
        onclick: () => pickModel(m) }));
    });
    if (!shown.length) {
      f.modelList.append(h("li", { class: "empty", role: "presentation", onmousedown: (e) => e.preventDefault(),
        text: `None of the ${all.length} models here contains “${filter}”.` }));
    }
    f.modelList.hidden = false;
    f.modelList.scrollTop = 0;
    f.model.setAttribute("aria-expanded", "true");
    setActive(shown.indexOf(value));
  }

  function closeModels() {
    f.modelList.hidden = true;
    f.modelList.textContent = "";
    shown = [];
    active = -1;
    f.model.setAttribute("aria-expanded", "false");
    f.model.removeAttribute("aria-activedescendant");
  }

  function pickModel(model) {
    f.model.value = model;
    draft.profiles[current].model = model;
    closeModels();
    renderList();
    if (f.result.classList.contains("warn")) setResult(""); // "... is not one of them" no longer holds
  }

  function modelKey(e) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!fetched().length) return;
      e.preventDefault();
      if (!listOpen()) { openModels(""); return; }
      if (!shown.length) return;
      const step = e.key === "ArrowDown" ? 1 : -1;
      setActive(active < 0 ? (step > 0 ? 0 : shown.length - 1) : (active + step + shown.length) % shown.length);
    } else if (e.key === "Enter" && listOpen()) {
      e.preventDefault(); // not "Save"
      if (active >= 0) pickModel(shown[active]);
      else closeModels();
    } else if (e.key === "Escape" && listOpen()) {
      e.preventDefault(); // close the list, not the dialog
      e.stopPropagation();
      closeModels();
    }
  }

  const fetchModels = () => probe(f.fetch, "/api/settings/models", ({ models }) => {
    const p = draft.profiles[current];
    p.fetched_models = models;
    refreshModelPicker();
    const count = models.length === 1 ? "1 model" : `${models.length} models`;
    if (!models.length) setResult("The endpoint lists no models.");
    else if (p.model && !models.includes(p.model)) {
      setResult(`${count} available; “${p.model}” is not one of them. Pick one from the list.`, "warn");
    } else setResult(`${count} available. Pick one from the list.`, "ok");
    f.model.focus();
    openModels("");
  });

  const testConnection = () => probe(f.test, "/api/settings/test", (res) => {
    if (res.ok) setResult(`It works: ${res.model} replied “${res.reply}”.`, "ok");
    else setResult(`The request failed: ${res.error}`, "error");
  });

  // ------------------------------------------------------------------
  // behaviour
  // ------------------------------------------------------------------
  function renderSummaryChoices() {
    const { h } = deps;
    f.summary.textContent = "";
    f.summary.append(h("option", { value: "", text: "The model in use" }));
    for (const p of draft.profiles) f.summary.append(h("option", { value: p.id, text: `${p.name} · ${p.model}` }));
    const chosen = draft.profiles.find((p) => p.id === draft.summary_profile || p.name === draft.summary_profile);
    f.summary.value = chosen ? chosen.id : "";
  }

  function fillBehaviour() {
    const { h } = deps;
    f.auto.checked = draft.auto_approve_python;
    f.auto.disabled = !draft.auto_approve_python; // only the settings file switches it on
    f.context.checked = draft.include_context;
    f.steps.value = draft.max_steps;
    f.instructions.value = draft.custom_instructions;
    f.compact.checked = draft.context_management;
    f.keep.value = draft.keep_recent_turns;
    f.threshold.value = Math.round(draft.compact_threshold * 100);
    fillCost();
    renderSummaryChoices();
    if (window.CopilotConsent) window.CopilotConsent.renderSettings($("#st-consent"), draft.consent, deps.api, deps.toast);
    f.tools.textContent = "";
    const off = new Set(draft.disabled_tools);
    for (const t of draft.tools) {
      const box = h("input", { type: "checkbox", value: t.name });
      box.checked = !off.has(t.name);
      f.tools.append(h("li", {}, h("label", { class: "check", title: t.summary },
        box, h("span", { class: "st-tname", text: t.name }),
        h("span", { class: "muted small", text: t.approval ? `${t.summary} (asks first)` : t.summary }))));
    }
  }

  function storeBehaviour() {
    draft.auto_approve_python = f.auto.checked;
    draft.include_context = f.context.checked;
    draft.max_steps = Number(f.steps.value) || 0;
    draft.custom_instructions = f.instructions.value;
    draft.context_management = f.compact.checked;
    draft.keep_recent_turns = Number(f.keep.value) || 0;
    draft.compact_threshold = (Number(f.threshold.value) || 0) / 100;
    draft.summary_profile = f.summary.value;
    storeCost();
    draft.disabled_tools = [...f.tools.querySelectorAll("input[type=checkbox]")]
      .filter((box) => !box.checked).map((box) => box.value);
  }

  // ------------------------------------------------------------------
  // open, save
  // ------------------------------------------------------------------
  async function open(tab) {
    const { api, toast, h } = deps;
    let settings;
    try {
      settings = await api("GET", "/api/settings");
    } catch (err) {
      toast(`The settings could not be read: ${err.message}`, "error");
      return;
    }
    draft = settings;
    for (const p of draft.profiles) p.savedOrigin = origin(p.kind, p.base_url);
    current = Math.max(0, draft.profiles.findIndex((p) => p.id === draft.active_profile));
    f.kind.textContent = "";
    for (const kind of draft.kinds) f.kind.append(h("option", { value: kind, text: KIND_LABELS[kind] || kind }));
    f.addMenu.textContent = "";
    for (const preset of draft.presets) {
      f.addMenu.append(h("li", { role: "none" }, h("button", { type: "button", role: "menuitem", text: preset.label,
        onclick: () => { closeAddMenu(); addProfile(preset); } })));
    }
    showError(draft.warning || "");  // e.g. the settings file was damaged and set aside
    fillForm();
    renderList();
    fillBehaviour();
    f.path.textContent = draft.writable ? `Saved in ${draft.path}` : "These settings are read-only here.";
    f.save.disabled = !draft.writable;
    // This computer: the desktop app only (the page reaches the app through its control address)
    f.tabs[2].hidden = !(window.CopilotComputer && window.CopilotComputer.available());
    f.tabs.forEach((t, i) => { t.setAttribute("aria-selected", String(i === 0)); t.tabIndex = i === 0 ? 0 : -1; });
    f.panels.forEach((p, i) => { p.hidden = i !== 0; });
    if (tab === "behaviour") showTab(1);
    if (tab === "computer" && !f.tabs[2].hidden) showTab(2);
    dialog.showModal();
    const problems = (draft.key_storage && draft.key_storage.problems) || [];
    if (problems.length) toast(`API key storage: ${problems.join("; ")}`, "error", 12000);
    // first use: go straight to the key of the model that will be used
    const p = draft.profiles[current];
    if (!isReady(p)) f.key.focus();
  }

  async function save(e) {
    e.preventDefault();
    if (busy || !storeProfile()) return;
    storeBehaviour();
    const body = {
      profiles: draft.profiles.map(profileBody),
      active_profile: draft.active_profile,
      summary_profile: draft.summary_profile,
      auto_approve_python: draft.auto_approve_python,
      include_context: draft.include_context,
      max_steps: draft.max_steps,
      custom_instructions: draft.custom_instructions,
      context_management: draft.context_management,
      keep_recent_turns: draft.keep_recent_turns,
      compact_threshold: draft.compact_threshold,
      disabled_tools: draft.disabled_tools,
      ...costBody(),
    };
    const moved = draft.profiles.filter((p) => keyState(p) === "moved").map((p) => p.name);
    busy = true;
    f.save.disabled = true;
    try {
      await deps.api("PUT", "/api/settings", body);
      dialog.close();
      deps.toast(moved.length
        ? `Settings saved. The saved API key of ${moved.join(", ")} was removed because the base URL now `
          + "points to another server; enter the key again." : "Settings saved.", "ok");
      deps.onSaved();
    } catch (err) {
      showError(err.message);
    } finally {
      busy = false;
      f.save.disabled = false;
    }
  }

  function closeAddMenu() {
    f.addMenu.hidden = true;
    f.add.setAttribute("aria-expanded", "false");
  }

  function init(dependencies) {
    deps = dependencies;
    f.form.addEventListener("submit", save);
    f.cancel.addEventListener("click", () => dialog.close());
    f.tabs.forEach((tab, i) => {
      tab.addEventListener("click", () => showTab(i));
      tab.addEventListener("keydown", (e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        let next = i;
        do next = (next + (e.key === "ArrowRight" ? 1 : f.tabs.length - 1)) % f.tabs.length;
        while (f.tabs[next].hidden && next !== i);
        showTab(next);
        if (f.tabs[next].getAttribute("aria-selected") === "true") f.tabs[next].focus();
      });
    });
    f.add.addEventListener("click", (e) => {
      e.stopPropagation();
      const opening = f.addMenu.hidden;
      f.addMenu.hidden = !opening;
      f.add.setAttribute("aria-expanded", String(opening));
      if (opening) f.addMenu.querySelector("button").focus();
    });
    dialog.addEventListener("click", (e) => { if (!e.target.closest("#st-add-menu")) closeAddMenu(); });
    dialog.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !f.addMenu.hidden) { e.preventDefault(); closeAddMenu(); f.add.focus(); }
    });
    f.duplicate.addEventListener("click", duplicateProfile);
    f.remove.addEventListener("click", removeProfile);
    f.fetch.addEventListener("click", fetchModels);
    f.test.addEventListener("click", testConnection);
    f.keyRemove.addEventListener("click", () => {
      draft.profiles[current].api_key = "";
      fillKey();
      renderList();
    });
    f.key.addEventListener("input", () => {
      const p = draft.profiles[current];
      if (f.key.value.trim()) p.api_key = f.key.value.trim();
      else if (keyState(p) === "new") delete p.api_key;
      f.keyRemove.hidden = keyState(p) !== "saved";
      renderList();
    });
    for (const input of [f.name, f.model]) {
      input.addEventListener("input", () => {
        const p = draft.profiles[current];
        p.name = f.name.value.trim();
        p.model = f.model.value.trim();
        renderList();
      });
    }
    f.model.addEventListener("input", () => openModels(f.model.value.trim()));
    f.model.addEventListener("keydown", modelKey);
    f.model.addEventListener("click", () => { if (!listOpen()) openModels(""); });
    f.model.addEventListener("blur", closeModels);
    f.modelToggle.addEventListener("mousedown", (e) => e.preventDefault()); // no blur, which would close the list first
    f.modelToggle.addEventListener("click", () => {
      if (listOpen()) closeModels();
      else { f.model.focus(); openModels(""); }
    });
    // Esc with the list open closes the list only (where the key event does not reach the page first)
    dialog.addEventListener("cancel", (e) => { if (listOpen()) { e.preventDefault(); closeModels(); } });
    // a new base URL or protocol can move the profile to another server, which drops its saved key
    f.url.addEventListener("input", () => {
      draft.profiles[current].base_url = f.url.value.trim();
      forgetModels();
      fillKey();
      renderList();
    });
    f.kind.addEventListener("change", () => {
      draft.profiles[current].kind = f.kind.value;
      forgetModels();
      fillKey();
      renderList();
    });
    f.isDefault.addEventListener("change", () => {
      if (f.isDefault.checked) draft.active_profile = draft.profiles[current].id;
      renderList();
    });
  }

  window.CopilotSettings = { init, open };
})();
