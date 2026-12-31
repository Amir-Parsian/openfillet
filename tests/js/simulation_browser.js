// Drives the web app's simulation playback, chart and Simulations list in Chromium (Playwright for node)
// and prints what it saw as JSON.
//
//   node tests/js/simulation_browser.js <base url> <project id> <folder for screenshots>
//
// Used by tests/test_simulation_app.py with a stand-in engine: "arm.step" is a 200 mm arm hinged at the
// origin about Y with a dynamics run of it falling onto a stop at 60° (1 s, 50 steps), "block.step" a
// block with a stress result; both are saved studies. The copilot's answer to the message sent below
// changes the arm's stop to 30°. The Python test makes the assertions; this script only acts and
// reports. When Chromium cannot start, it prints {"skip": reason}.
"use strict";

const path = require("node:path");

const ARM = "arm.step";

async function main() {
  const [base, pid, out] = process.argv.slice(2);
  let chromium;
  try {
    ({ chromium } = require("playwright"));
  } catch (err) {
    console.log(JSON.stringify({ skip: `Playwright is not installed: ${err.message}` }));
    return;
  }
  let browser;
  try {
    browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader", "--use-angle=swiftshader", "--no-proxy-server"] });
  } catch (err) {
    console.log(JSON.stringify({ skip: `Chromium did not start: ${err.message.split("\n")[0]}` }));
    return;
  }
  const r = { errors: [] };
  try {
    await run(browser, base, pid, out, r);
  } catch (err) {
    r.errors.push(`script: ${err.stack || err}`);
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(r));
}

/** The colour at (x, y) of a PNG screenshot, read back through a canvas in the page. */
async function pixel(page, png, x, y) {
  return page.evaluate(async ([data, px, py]) => {
    const img = new Image();
    img.src = `data:image/png;base64,${data}`;
    await img.decode();
    const c = document.createElement("canvas");
    c.width = img.width;
    c.height = img.height;
    const g = c.getContext("2d");
    g.drawImage(img, 0, 0);
    return [...g.getImageData(Math.round(px), Math.round(py), 1, 1).data.slice(0, 3)].join(",");
  }, [png.toString("base64"), x, y]);
}

async function run(browser, base, pid, out, r) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  page.on("pageerror", (e) => r.errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") r.errors.push(`console: ${m.text()}`); });
  const dialogs = [];
  let accept = false;
  page.on("dialog", (d) => { dialogs.push(d.message()); if (accept) d.accept(); else d.dismiss(); });
  await page.goto(`${base}/#/p/${pid}`);
  await page.waitForFunction(() => {
    const v = document.querySelector("#viewer").copilotViewer;
    return v && v.objects.length > 0 && v.camera;
  }, null, { timeout: 30000 });

  const V = (body, arg) => page.evaluate(([b, a]) => {
    const v = document.querySelector("#viewer").copilotViewer;
    return new Function("v", "arg", b)(v, a); // eslint-disable-line no-new-func
  }, [body, arg]);
  const S = () => page.evaluate(() => window.CopilotSimulation.state());
  const sim = (body) => page.evaluate((b) => new Function("sim", b)(window.CopilotSimulation), body); // eslint-disable-line no-new-func
  const text = (sel) => page.evaluate((s) => { const e = document.querySelector(s); return e ? e.textContent : null; }, sel);
  const texts = (sel) => page.evaluate((s) => [...document.querySelectorAll(s)].map((e) => e.textContent), sel);
  const hidden = (sel) => page.evaluate((s) => { const e = document.querySelector(s); return !e || e.hidden; }, sel);
  const tip = () => V(`const o = v.objects.find((x) => x.name === "${ARM}"); return v.shown(o, [200, 0, 0]);`);
  const settle = async () => {
    await page.waitForTimeout(350);
    await page.waitForFunction(() => !document.querySelector("#viewer").copilotViewer.anim, null, { timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(150);
  };
  const canvas = page.locator("#viewer canvas");
  const shotAt = async (name, points) => { // the colours of model points (where they are drawn) in one screenshot
    await page.mouse.move(5, 5); // nothing under the pointer is lit up
    await page.waitForTimeout(200);
    const png = await canvas.screenshot({ path: path.join(out, `${name}.png`) });
    const seen = {};
    for (const [key, p] of Object.entries(points)) {
      const s = await V("return v.project(arg)", p);
      seen[key] = await pixel(page, png, s[0], s[1]);
    }
    return seen;
  };
  const studies = () => page.evaluate(() => [...document.querySelectorAll("#studies .study")].map((li) => ({
    id: li.dataset.id,
    name: (li.querySelector(".study-name") || {}).textContent || "",
    summary: li.querySelector(".study-summary").textContent,
    stale: li.classList.contains("stale"),
    badge: (li.querySelector(".study-badge") || {}).textContent || "",
    changes: (li.querySelector(".study-changes") || {}).textContent || "",
    meta: li.querySelector(".study-meta").textContent,
  })));
  const act = (id, name) => page.click(`#studies .study[data-id="${id}"] [data-act="${name}"]`);
  const idle = () => page.waitForFunction(() => !window.CopilotSimulation.state().running
    && !document.querySelector("#studies .study.running"), null, { timeout: 30000 });

  // ---- a run is there: its timeline opens
  await page.waitForSelector("#sim-dock:not([hidden])", { timeout: 15000 });
  await page.waitForSelector("#studies:not([hidden]) .study", { timeout: 15000 });
  // from the front, with room below for the arm to fall into
  await V("v.setView('front', true)");
  await settle();
  await V("v.camera = Object.assign({}, v.camera, { height: v.camera.height * 3.4 }); v.pickDirty = true; v.render();");
  await page.waitForTimeout(300);
  let s = await S();
  r.opened = {
    dock: !(await hidden("#sim-dock")), time: await text("#sim-time"), title: await text("#sim-title"),
    play: await page.getAttribute("#sim-play", "aria-label"), t: s.t, playing: s.playing, tip: await tip(),
    speeds: await texts("#sim-speed option"),
  };
  r.pixels = await shotAt("sim-start", { tipBefore: [190, -10, 0], background: [260, -10, 0] });

  // ---- playing (a quarter of the speed, so that a slow machine does not reach the end)
  await page.selectOption("#sim-speed", "0.25");
  await page.click("#sim-play");
  await page.waitForFunction(() => window.CopilotSimulation.state().t > 0.03, null, { timeout: 15000 }).catch(() => {});
  s = await S();
  r.played = { playing: s.playing, t: s.t, label: await page.getAttribute("#sim-play", "aria-label"), tip: await tip() };
  // how fast the run's time passes, measured in the page
  const rate = await page.evaluate(() => new Promise((resolve) => {
    const from = window.CopilotSimulation.state().t;
    const began = performance.now();
    setTimeout(() => resolve((window.CopilotSimulation.state().t - from) / ((performance.now() - began) / 1000)), 400);
  }));
  await page.click("#sim-play");
  s = await S();
  r.speed = { value: s.speed, rate, playing: s.playing };
  await page.screenshot({ path: path.join(out, "sim-playing.png") });

  // ---- to the end at full speed: it stops there
  await page.selectOption("#sim-speed", "1");
  await sim("sim.seek(0.9)");
  await page.click("#sim-play");
  await page.waitForFunction(() => !window.CopilotSimulation.state().playing, null, { timeout: 15000 });
  s = await S();
  r.ended = { playing: s.playing, t: s.t, time: await text("#sim-time"), tip: await tip(),
    scrub: await page.inputValue("#sim-scrub") };
  const moved = await V(`const o = v.objects.find((x) => x.name === "${ARM}"); return [v.shown(o, [190, -10, 0]), v.shown(o, [190, -10, 0])];`);
  Object.assign(r.pixels, await shotAt("sim-end", {
    tipWhileMoved: [190, -10, 0], movedTip: moved[0], movedBackground: [moved[0][0] + 60, -10, moved[0][2]] }));
  await page.screenshot({ path: path.join(out, "sim-end-page.png") });

  // ---- scrubbing with the pointer and the keyboard
  await page.locator("#sim-scrub").click(); // its middle
  s = await S();
  r.scrubbed = { t: s.t, time: await text("#sim-time"), playing: s.playing, tip: await tip() };
  await page.focus("#sim-scrub");
  r.keyed = {};
  await page.keyboard.press("Home");
  r.keyed.home = (await S()).t;
  await page.keyboard.press("End");
  r.keyed.end = (await S()).t;
  await page.keyboard.press("Home");
  await page.keyboard.press("ArrowRight");
  r.keyed.right = (await S()).t;

  // ---- Space: plays from the timeline, types in the message box, presses a button
  r.space = {};
  await page.selectOption("#sim-speed", "0.1");
  await page.focus("#sim-scrub");
  await page.keyboard.press("Space");
  r.space.onScrubber = (await S()).playing;
  await page.keyboard.press("Space");
  r.space.again = (await S()).playing;
  await page.focus("#input");
  await page.keyboard.type("a b");
  r.space.inMessage = { playing: (await S()).playing, text: await page.inputValue("#input") };
  await page.fill("#input", "");
  await page.focus("#sim-loop");
  await page.keyboard.press("Space");
  s = await S();
  r.space.onLoopButton = { playing: s.playing, loop: s.loop };

  // ---- loop: at the end it starts again
  await page.selectOption("#sim-speed", "1");
  await sim("sim.seek(0.97)");
  await page.click("#sim-play");
  const wrapped = await page.waitForFunction(() => {
    const now = window.CopilotSimulation.state();
    return now.playing && now.t < 0.9;
  }, null, { timeout: 15000 }).then(() => true, () => false);
  r.loop = { pressed: await page.getAttribute("#sim-loop", "aria-pressed"), wrapped };
  await page.click("#sim-play");
  await page.click("#sim-loop");

  // ---- events: ticks on the bar
  const tick = page.locator(".sim-tick").first();
  r.ticks = { count: await page.locator(".sim-tick").count(), title: await tick.getAttribute("title"),
    t: Number(await tick.getAttribute("data-t")) };
  await tick.click();
  r.ticks.after = (await S()).t;

  // ---- the chart
  const cursor = () => page.evaluate(() => Number(document.querySelector("#sim-plot .sim-cursor").getAttribute("x1")));
  r.chart = { legend: await texts("#sim-legend .sim-label"), lines: await page.locator("#sim-plot .sim-line").count(),
    path: await page.getAttribute("#sim-plot .sim-line", "d"), unitLabels: await texts("#sim-plot .sim-unit") };
  await sim("sim.seek(1)");
  r.chart.valueAtEnd = await text("#sim-legend .sim-value");
  r.chart.cursorAtEnd = await cursor();
  await sim("sim.seek(0)");
  r.chart.valueAtStart = await text("#sim-legend .sim-value");
  r.chart.cursorAtStart = await cursor();
  s = await S();
  r.chart.plot = s.plot;
  r.chart.width = s.plot.width;
  let box = await page.locator("#sim-plot").boundingBox();
  r.chart.svgWidth = box.width;
  // drag the cursor from a quarter to three quarters of the run
  const px = (f) => box.x + s.plot.x0 + f * (s.plot.x1 - s.plot.x0);
  await page.mouse.move(px(0.25), box.y + 60);
  await page.mouse.down();
  await page.mouse.move(px(0.5), box.y + 70, { steps: 4 });
  await page.mouse.move(px(0.75), box.y + 60, { steps: 4 });
  await page.mouse.up();
  s = await S();
  r.drag = { t: s.t, time: await text("#sim-time"), tip: await tip() };

  // more quantities
  r.more = { groups: await page.evaluate(() => [...document.querySelectorAll("#sim-add optgroup")].map((g) => g.label)),
    options: await texts("#sim-add option") };
  for (const name of ["Hinge_deg_s", "kinetic_J", "total_J"]) await page.selectOption("#sim-add", name);
  r.more.legend = await texts("#sim-legend .sim-label");
  r.more.lines = await page.locator("#sim-plot .sim-line").count();
  r.more.addDisabled = await page.isDisabled("#sim-add");
  r.more.units = await texts("#sim-plot .sim-unit");
  r.more.note = (await texts("#sim-plot .sim-axis")).join(" | ");
  r.more.colours = await page.evaluate(() => [...document.querySelectorAll("#sim-plot .sim-line")].map((p) => getComputedStyle(p).stroke));
  await page.screenshot({ path: path.join(out, "sim-chart.png") });
  await page.click('#sim-legend .sim-key[data-name="Hinge_deg_s"] .sim-remove');
  r.more.afterRemove = await texts("#sim-legend .sim-label");

  // light and dark
  const stroke = () => page.evaluate(() => getComputedStyle(document.querySelector("#sim-plot .sim-line")).stroke);
  r.theme = { light: await stroke() };
  await page.emulateMedia({ colorScheme: "dark" });
  await page.waitForTimeout(200);
  r.theme.dark = await stroke();
  await page.screenshot({ path: path.join(out, "sim-dark.png") });
  await page.emulateMedia({ colorScheme: "light" });

  // a narrow panel
  await page.setViewportSize({ width: 900, height: 700 });
  await page.waitForTimeout(500);
  r.narrow = await page.evaluate(() => ({
    pane: document.querySelector("#viewer-pane").clientWidth,
    svg: Math.round(document.querySelector("#sim-plot").getBoundingClientRect().width),
    overflow: document.querySelector("#sim-dock").scrollWidth > document.querySelector("#sim-dock").clientWidth + 1,
    lines: document.querySelectorAll("#sim-plot .sim-line").length,
  }));
  await page.screenshot({ path: path.join(out, "sim-narrow.png") });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForTimeout(500);

  // the CSV
  r.csv = await page.evaluate(async () => {
    const a = document.querySelector("#sim-csv");
    const res = await fetch(a.href);
    const body = await res.text();
    return { href: a.href, hasDownload: a.hasAttribute("download"), lines: body.trim().split("\n").length, head: body.split("\n")[0],
      disposition: res.headers.get("Content-Disposition") };
  });

  // ---- selecting and hiding while the run is shown (the arm hangs on its stop)
  await sim("sim.seek(1)");
  await page.waitForTimeout(200);
  box = await canvas.boundingBox();
  const at = await V(`const o = v.objects.find((x) => x.name === "${ARM}"); return v.project(v.shown(o, [150, -10, 0]));`);
  await page.mouse.click(box.x + at[0], box.y + at[1]);
  await page.waitForTimeout(300);
  let picked = await V("return v.selection()");
  r.select = { picked: picked.map((p) => p.object), face: (picked[0] || { elements: [""] }).elements[0],
    point: picked[0] ? Object.values(picked[0].points)[0] : null, chips: await page.locator("#selection-chips li").count() };
  await page.screenshot({ path: path.join(out, "sim-selected.png") });
  await page.keyboard.press("Escape");
  await page.click(`#design-tree [role=treeitem][data-name="${ARM}"] .tlabel`).catch(async () => {
    await page.click(`#design-tree [role=treeitem][data-name="${ARM}"]`);
  });
  await page.waitForTimeout(200);
  r.select.tree = (await V("return v.selection()")).map((p) => p.object);
  await page.click("#objects-btn");
  await page.click(`#objects-menu label[title="${ARM}"] input`);
  r.select.hidden = await V(`return v.hidden.has("${ARM}")`);
  await page.click(`#objects-menu label[title="${ARM}"] input`);
  r.select.shownAgain = await V(`return !v.hidden.has("${ARM}") && v.poses.has("${ARM}")`);
  await page.keyboard.press("Escape");
  await page.click("#selection-clear").catch(() => {});

  // ---- measuring shows the model as the document has it
  await page.click("#measure-btn");
  r.measure = { posed: await V(`return v.pose({ name: "${ARM}" }) !== null`), note: await text("#sim-note") };
  await page.click("#measure-btn");
  r.measure.after = await V(`return v.pose({ name: "${ARM}" }) !== null`);
  r.measure.noteAfter = (await hidden("#sim-note")) ? "" : await text("#sim-note");

  // ---- closing puts everything back
  await V("v.clearSelection()");
  await page.click("#sim-close");
  await page.waitForTimeout(200);
  r.closed = { dock: !(await hidden("#sim-dock")), poses: await V("return v.poses ? v.poses.size : 0"), tip: await tip() };
  r.closed.pixel = (await shotAt("sim-closed", { p: [190, -10, 0] })).p;

  // ---- the Simulations list
  let list = await studies();
  r.studies = { title: await text("#studies-title"), names: list.map((x) => x.name), summaries: list.map((x) => x.summary),
    stale: list.map((x) => x.stale), rerunStale: (await page.locator("#studies-rerun-stale").count()) > 0,
    buttons: await texts(`#studies .study[data-id="${list[0].id}"] .study-act`) };
  const dyn = list.find((x) => x.name.startsWith("Dynamics")).id;
  const stress = list.find((x) => x.name.startsWith("Stress")).id;
  await V("v.setResultsShown(false)");
  await act(dyn, "show");
  await page.waitForSelector("#sim-dock:not([hidden])", { timeout: 5000 });
  await act(stress, "show");
  await page.waitForTimeout(300);
  list = await studies();
  r.show = { dock: !(await hidden("#sim-dock")), badge: list.find((x) => x.id === dyn).badge,
    results: await V("return !!(v.result && v.resultOn)") };
  await page.screenshot({ path: path.join(out, "sim-studies.png") });

  // ---- the copilot changes the arm (the scripted answer to this message)
  await page.fill("#input", "Stop the arm at 30 degrees.");
  await page.click("#send");
  await page.waitForSelector("#studies .study.stale", { timeout: 30000 });
  const toast = page.locator(".toast", { hasText: "playback was closed" });
  await toast.waitFor({ timeout: 10000 }).catch(() => {});
  r.stale = { toast: (await toast.count()) ? await toast.first().textContent() : "" };
  await page.waitForFunction(() => !document.querySelector("#send").disabled, null, { timeout: 30000 });
  await page.waitForTimeout(500);
  list = await studies();
  Object.assign(r.stale, { dock: !(await hidden("#sim-dock")), badges: list.map((x) => x.badge),
    rerunStale: await text("#studies-rerun-stale"), what: await text("#studies-what") });

  // ---- Show on the stale study: its playback is gone, so it runs again and says so
  await act(dyn, "show");
  const again = page.locator(".toast", { hasText: "not kept any more" });
  await again.waitFor({ timeout: 10000 }).catch(() => {});
  r.rerun = { toast: (await again.count()) ? await again.first().textContent() : "" };
  await idle();
  await page.waitForSelector("#sim-dock:not([hidden])", { timeout: 15000 });
  await page.waitForFunction((id) => {
    const li = document.querySelector(`#studies .study[data-id="${id}"] .study-badge`);
    return li && li.textContent === "playing";
  }, dyn, { timeout: 15000 }).catch(() => {});
  await sim("sim.seek(1)");
  list = await studies();
  Object.assign(r.rerun, { badges: list.map((x) => x.badge), dock: !(await hidden("#sim-dock")),
    changes: list.find((x) => x.id === dyn).changes, endTip: await tip() });
  await page.screenshot({ path: path.join(out, "sim-rerun.png") });

  // ---- Rerun on a study that is up to date: the same numbers
  await act(stress, "rerun");
  await page.waitForFunction((id) => !!document.querySelector(`#studies .study[data-id="${id}"] .study-changes`), stress, { timeout: 30000 });
  await idle();
  list = await studies();
  const one = list.find((x) => x.id === stress);
  r.rerunOne = { changes: one.changes, runs: (one.meta.match(/run \d+ times/) || [""])[0] };

  // ---- rename in place: Enter saves, Esc leaves it
  await act(dyn, "rename");
  await page.fill("#studies .study-rename", "Arm on its stop");
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => [...document.querySelectorAll("#studies .study-name")].some((e) => e.textContent === "Arm on its stop"),
    null, { timeout: 15000 });
  r.rename = { names: (await studies()).map((x) => x.name) };
  await act(dyn, "rename");
  await page.fill("#studies .study-rename", "Something else");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(300);
  r.rename.escaped = (await studies()).map((x) => x.name);

  // ---- delete asks first
  await act(stress, "delete"); // dismissed
  await page.waitForTimeout(300);
  r.delete = { kept: (await studies()).map((x) => x.name) };
  accept = true;
  await act(stress, "delete");
  await page.waitForFunction(() => document.querySelectorAll("#studies .study").length === 1, null, { timeout: 15000 });
  r.delete.names = (await studies()).map((x) => x.name);
  r.delete.asked = dialogs[0] || "";

  // ---- folded away
  await page.click("#studies-toggle");
  r.folded = { body: !(await hidden("#studies-body")), what: await text("#studies-what"),
    expanded: await page.getAttribute("#studies-toggle", "aria-expanded") };
  await page.click("#studies-toggle");

  // ---- found with Ctrl+K
  await page.click("#sim-close");
  r.search = {};
  await page.keyboard.press("Control+k");
  await page.waitForSelector("#search-dialog[open]", { timeout: 5000 });
  await page.fill("#search-input", "stale simulations");
  await page.waitForTimeout(200);
  r.search.stale = await page.evaluate(() => document.querySelector("#search-list").innerText);
  await page.fill("#search-input", "play dynamics run");
  await page.waitForTimeout(200);
  r.search.play = await page.evaluate(() => document.querySelector("#search-list").innerText);
  await page.keyboard.press("Enter");
  r.search.ran = await page.waitForFunction(() => {
    const now = window.CopilotSimulation.state();
    return now.open && (now.playing || now.t > 0);
  }, null, { timeout: 15000 }).then(() => true, () => false);
  await sim("sim.pause()");
  await page.screenshot({ path: path.join(out, "sim-final.png") });

  // ---- hands-on mode moves the parts too, so one of the two is on at a time
  const armPosed = () => V(`return v.pose({ name: "${ARM}" }) !== null`);
  r.handsOn = { before: { open: (await S()).open, posed: await armPosed() } };
  await page.click("#handson-btn");
  r.handsOn.started = await page.waitForFunction(() => {
    const v = document.querySelector("#viewer").copilotViewer;
    return v.tools().handsOn && v.floor !== null; // its floor is there once the parts are weighed
  }, null, { timeout: 15000 }).then(() => true, () => false);
  r.handsOn.during = { open: (await S()).open, dock: !(await hidden("#sim-dock")),
    pressed: await page.getAttribute("#handson-btn", "aria-pressed") };
  await sim(`sim.commands().find((c) => c.id === "sim-play").run()`);
  await sim("sim.pause()");
  await page.waitForTimeout(200);
  r.handsOn.after = { open: (await S()).open, on: await V("return v.tools().handsOn"), floor: await V("return v.floor"),
    pressed: await page.getAttribute("#handson-btn", "aria-pressed"), posed: await armPosed() };
  await page.screenshot({ path: path.join(out, "sim-after-hands-on.png") });
  await ctx.close();
}

main();
