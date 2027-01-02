/* OpenFillet: the design requirements in the sidebar.
 *
 * What the part has to do, kept with the project (GET /api/projects/<id>/requirements,
 * openfillet/tools/requirements_tools.py), with the result of the last check: every limit and load case,
 * what was found, the margin, and whose requirement it is. The user changes them here, and accepts, changes
 * or rejects the load cases the copilot only assumed; "Check now" runs the check. All of it goes through
 * the design_requirements and check_requirements tools (POST /api/projects/<id>/command), so it works
 * without a model or API key. A change made here is the user's own, so it is sent as confirmed.
 *
 * app.js calls init(host) once:
 *   host: {h, api, toast, projectId: () => id, busy: () => bool, changed(), section, toggle, what, body}
 */
"use strict";

(() => {
  const BUSY = "Wait until the copilot has finished";
  const STATUS = { pass: "pass", fail: "fail", "not checked": "unchecked" };

  let host = null;
  const st = { data: {}, loading: false, again: false, running: "", editing: null, collapsed: false };

  const blocked = () => (host.busy() ? BUSY : st.running ? "A check is running" : "");

  async function refresh() {
    const id = host && host.projectId();
    if (!id) return;
    if (st.loading) { st.again = true; return; }
    st.loading = true;
    try {
      const data = await host.api("GET", `/api/projects/${id}/requirements`);
      if (host.projectId() !== id) return;
      st.data = data.requirements || {};
      if (!st.editing) render();
    } catch (_) {
      // the panel is an extra; it is asked for again with the next change
    } finally {
      st.loading = false;
      if (st.again) { st.again = false; refresh(); }
    }
  }

  async function command(tool, args, what) {
    if (blocked()) { host.toast(blocked(), "info"); return; }
    const id = host.projectId();
    st.running = what;
    st.editing = null;
    render();
    try {
      const res = await host.api("POST", `/api/projects/${id}/command`, { tool, args });
      if (res.result && res.result.summary) host.toast(res.result.summary, "ok", 9000);
      if (res.changed) host.changed();
    } catch (err) {
      host.toast(`Could not ${what}: ${err.message}`, "error", 9000);
    } finally {
      st.running = "";
      await refresh();
      render();
    }
  }

  const set = (args, what) => command("design_requirements", { action: "set", user_confirmed: true, reason: "changed in the app", ...args }, what);

  const amount = (r) => `${r.op === "min" ? "at least" : "at most"} ${r.value}${r.unit ? ` ${r.unit}` : ""}`;

  function margin(r) {
    if (r.margin_percent === null || r.margin_percent === undefined) return "";
    return r.margin_percent > 1000 ? "over +1000 %" : `${r.margin_percent > 0 ? "+" : ""}${r.margin_percent} %`;
  }

  /** What is being changed: numbers with Save and Cancel. ``save`` gets the values in the fields' order. */
  function form(fields, save) {
    const h = host.h;
    const inputs = fields.map((f) => h("input", { type: "number", step: "any", min: f.any ? null : "0", value: String(f.value), "aria-label": f.label }));
    const close = () => { st.editing = null; render(); };
    const submit = () => {
      const values = inputs.map((i) => Number(i.value));
      if (inputs.some((i) => i.value.trim() === "") || values.some((v) => !Number.isFinite(v))) { host.toast("Enter a number", "info"); return; }
      save(values);
    };
    const el = h("form", { class: "req-form" },
      ...fields.map((f, i) => h("label", {}, h("span", { text: f.label }), inputs[i])),
      h("button", { type: "submit", class: "btn rp-small", text: "Save" }),
      h("button", { type: "button", class: "btn rp-small", text: "Cancel", onclick: close }));
    el.addEventListener("submit", (e) => { e.preventDefault(); submit(); });
    el.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); } });
    return el;
  }

  const KINDS = [["force", "N"], ["pressure", "MPa"], ["torque", "N·m"]];

  /** The sizes of a load case's loads (and a drop's height) as fields, and the change they make. */
  function caseForm(c) {
    const fields = [], put = [];
    const item = { id: c.id, from_user: true };
    const loads = JSON.parse(JSON.stringify(c.loads || []));
    loads.forEach((load) => {
      for (const [key, unit] of KINDS) {
        if (typeof load[key] !== "number" || load.moment) continue;
        fields.push({ label: `${(load.faces || []).join(", ")} (${unit})`, value: load[key], any: true });
        put.push((v) => { load[key] = v; item.loads = loads; });
      }
    });
    if (c.drop_height_mm) {
      fields.push({ label: "Height (mm)", value: c.drop_height_mm });
      put.push((v) => { item.drop_height_mm = v; });
    }
    for (const [name, label] of [["min_safety_factor", "Safety factor"], ["max_deflection_mm", "Deflection (mm)"]]) {
      if (c.limits[name] === undefined) continue;
      fields.push({ label, value: c.limits[name] });
      put.push((v) => { if (v !== c.limits[name]) item[name] = v; });
    }
    return form(fields, (values) => {
      values.forEach((v, i) => put[i](v));
      set({ cases: [item] }, `change ${c.name}`);
    });
  }

  function button(name, text, title, run) {
    const why = blocked();
    return host.h("button", { type: "button", class: "vbtn req-act", "data-act": name, disabled: !!why, title: why || title, text, onclick: run });
  }

  function badge(status) {
    return status ? host.h("span", { class: `req-badge ${STATUS[status] || ""}`, text: status }) : null;
  }

  function limitItem(limit, row) {
    const h = host.h, editing = st.editing === limit.name;
    return h("li", { class: `req ${row ? STATUS[row.status] : ""}`, "data-id": limit.name },
      h("div", { class: "req-head" }, h("span", { class: "req-name", text: limit.title }),
        h("span", { class: "req-value", text: amount(limit) }), row ? badge(row.status) : null),
      row && row.found ? h("p", { text: `Found ${row.found}${margin(row) ? ` · margin ${margin(row)}` : ""}` }) : null,
      row && row.note ? h("p", { class: "muted small", text: row.note }) : null,
      limit.origin !== "yours" ? h("p", { class: "muted small", text: limit.origin }) : null,
      editing ? form([{ label: limit.title, value: limit.value }], ([v]) => set({ limits: { [limit.name]: v } }, `change ${limit.title.toLowerCase()}`))
        : h("div", { class: "req-buttons" }, button("change", "Change", "Set another limit", () => { st.editing = limit.name; render(); })));
  }

  function plainItem(row) {
    const h = host.h;
    return h("li", { class: `req ${STATUS[row.status]}`, "data-id": row.key },
      h("div", { class: "req-head" }, h("span", { class: "req-name", text: row.requirement }),
        h("span", { class: "req-value", text: row.needed === "yes" ? "" : row.needed }), badge(row.status)),
      row.found && row.found !== "yes" ? h("p", { text: `Found ${row.found}${margin(row) ? ` · margin ${margin(row)}` : ""}` }) : null,
      row.note ? h("p", { class: "muted small", text: row.note }) : null);
  }

  function caseItem(c, rows) {
    const h = host.h, mine = rows.filter((r) => r.case === c.id);
    const worst = mine.some((r) => r.status === "fail") ? "fail" : mine.some((r) => r.status !== "pass") ? "not checked" : mine.length ? "pass" : "";
    const assumed = c.status === "proposed";
    const buttons = h("div", { class: "req-buttons" });
    if (assumed) {
      buttons.append(button("accept", "Accept", "Make this load case one the part has to meet",
        () => command("design_requirements", { action: "accept", items: [c.id], user_confirmed: true }, `accept ${c.name}`)));
    }
    buttons.append(button("change", "Change", assumed ? "Change its size and make it yours" : "Change its size", () => { st.editing = c.id; render(); }));
    buttons.append(c.status === "given"
      ? button("remove", "Remove", "The part no longer has to meet it", () => {
        if (confirm(`Remove the load case “${c.name}”? The part is then no longer checked against it.`)) {
          command("design_requirements", { action: "remove", items: [c.id], user_confirmed: true, reason: "removed in the app" }, `remove ${c.name}`);
        }
      })
      : button("reject", "Reject", "This will not happen to the part: leave it out",
        () => command("design_requirements", { action: "reject", items: [c.id], user_confirmed: true }, `reject ${c.name}`)));
    return h("li", { class: `req ${STATUS[worst] || ""}`, "data-id": c.id },
      h("div", { class: "req-head" }, h("span", { class: "req-name", text: c.name }),
        c.status === "given" ? null : h("span", { class: "req-badge assumed", title: c.origin, text: assumed ? "assumed" : "accepted" }), badge(worst)),
      h("p", { text: c.load }),
      c.why ? h("p", { class: "muted small", text: c.why }) : null,
      c.problem ? h("p", { class: "small", text: c.problem }) : null,
      mine.length ? h("ul", { class: "req-results" }, ...mine.map((r) => h("li", { class: STATUS[r.status], title: r.note || "",
        text: `${r.requirement.split(",")[0]}: ${r.found || "not checked"} (${r.needed}${margin(r) ? `, ${margin(r)}` : ""})` }))) : null,
      st.editing === c.id ? caseForm(c) : buttons);
  }

  function render() {
    if (!host || !host.section) return;
    const h = host.h, d = st.data, body = host.body;
    const any = !!(d.cases && (d.cases.length || d.limits.length || d.other_limits.length || d.process_text));
    host.section.hidden = !any;
    if (!any) { body.textContent = ""; return; }
    const last = d.last_check, rows = (last && last.rows) || [];
    const words = { pass: "met", fail: "not met", incomplete: "not all checked", none: "" };
    host.what.textContent = !last ? "not checked" : last.stale ? "out of date"
      : last.requirements === "pass" && last.assumed_cases === "fail" ? "met, not under every assumed load" : words[last.requirements] || "";
    host.section.classList.toggle("collapsed", st.collapsed);
    host.section.classList.toggle("reqs-stale", !!(last && last.stale));
    host.toggle.setAttribute("aria-expanded", String(!st.collapsed));
    body.hidden = st.collapsed;
    const focused = body.contains(document.activeElement) ? document.activeElement : null;
    const focus = focused && focused.dataset.act ? [(focused.closest("[data-id]") || { dataset: {} }).dataset.id, focused.dataset.act] : null;
    const scroll = body.scrollTop;
    body.textContent = "";
    if (st.collapsed) return;

    const why = blocked();
    body.append(h("div", { class: "reqs-line" },
      h("button", { type: "button", id: "reqs-check", class: "btn rp-small", "data-act": "check", disabled: !!why,
        title: why || "Check the part against all of these with the real analyses",
        text: st.running === "check" ? "Checking…" : "Check now", onclick: () => command("check_requirements", {}, "check") }),
      d.use ? h("button", { type: "button", id: "reqs-propose", class: "btn rp-small", "data-act": "propose", disabled: !!why,
        title: why || `Load cases you may not have thought of, from: ${d.use}`, text: "Propose load cases",
        onclick: () => command("design_requirements", { action: "propose" }, "propose load cases") }) : null,
      last && last.stale ? h("span", { class: "req-badge stale", title: "The part or its requirements changed since the last check", text: "out of date" }) : null));
    if (last) body.append(h("p", { class: "muted small", text: `Last check ${last.at}` }));

    const shown = new Set(["min_safety_factor", "max_deflection_mm", "min_buckling_factor"]);
    const limits = h("ul", { class: "reqs-list" });
    for (const limit of d.limits) {
      shown.add(limit.name);
      limits.append(limitItem(limit, rows.find((r) => r.key === limit.name)));
    }
    for (const row of rows) if (!row.case && !shown.has(row.key)) limits.append(plainItem(row));
    if (limits.children.length) body.append(h("p", { class: "reqs-group", text: "Limits" }), limits);
    const group = (title, cases) => {
      if (!cases.length) return;
      body.append(h("p", { class: "reqs-group", text: title }), h("ul", { class: "reqs-list" }, ...cases.map((c) => caseItem(c, rows))));
    };
    group("Load cases", d.cases.filter((c) => c.status !== "proposed"));
    group("Load cases I assumed, not your requirements", d.cases.filter((c) => c.status === "proposed"));
    if (d.relaxed.length) {
      body.append(h("p", { class: "reqs-group", text: "Relaxed since they were set" }),
        h("ul", { class: "req-results muted small" }, ...d.relaxed.map((r) => h("li", { text: `${r.when}: ${r.change}` }))));
    }
    body.scrollTop = scroll;
    const input = body.querySelector(".req-form input");
    if (input) { input.focus({ preventScroll: true }); input.select(); return; }
    if (focus) {
      const again = body.querySelector(`${focus[0] ? `[data-id="${CSS.escape(focus[0])}"] ` : ""}[data-act="${focus[1]}"]`);
      if (again && !again.disabled) again.focus({ preventScroll: true });
    }
  }

  function init(h_) {
    host = h_;
    host.toggle.addEventListener("click", () => { st.collapsed = !st.collapsed; render(); });
    render();
  }

  /** Another project: nothing of the last one is shown. */
  function reset() {
    st.data = {};
    st.editing = null;
    render();
  }

  /** The copilot started or finished: the buttons follow (not while a number is being typed). */
  function busyChanged() { if (!st.editing) render(); }

  window.CopilotRequirements = { init, reset, refresh, busyChanged, state: st };
})();
