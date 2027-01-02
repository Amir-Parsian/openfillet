// Draws sketches by hand in Chromium (Playwright), on the app served with a real FreeCAD.
// Run by test_sketch_editor_browser.py with URL, LOGIN (the sign-in address `serve` prints), PID and OUT (a
// folder for screenshots) in the environment. Prints one line per part that worked.
"use strict";
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const { URL: BASE, LOGIN, PID, OUT } = process.env;
const log = (...a) => console.log(...a);
let page = null;

async function main() {
  const browser = await chromium.launch();
  page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(8000);
  const errors = [];
  const dialogs = [];
  page.on("pageerror", (e) => errors.push(String(e.stack || e)));
  // (the refused steps below are 422 answers, which the console reports as failed resources)
  page.on("console", (m) => { if (m.type() === "error" && !/status of 422/.test(m.text())) errors.push(m.text()); });
  page.on("dialog", (d) => { dialogs.push(d.message()); d.accept(); });
  if (LOGIN) await page.goto(LOGIN);
  await page.locator("#new-project").waitFor();
  await page.goto(`${BASE}#/p/${PID}`);
  const shot = (name) => page.screenshot({ path: `${OUT}/${name}.png` });

  const api = (path, body) => page.evaluate(async ([p, b]) => {
    const res = await fetch(p, b ? { method: "POST", headers: { "X-OpenFillet": "1", "Content-Type": "application/json" }, body: JSON.stringify(b) } : {});
    return res.json();
  }, [`/api/projects/${PID}${path}`, body]);
  const state = async () => {
    const sid = await page.evaluate((pid) => JSON.parse(sessionStorage.getItem("openfillet.sketch"))[pid], PID);
    return api("/sketch", { action: "state", session: sid });
  };
  /** The editor's own view: where a place of the sketch is on the page (from the axes it draws). */
  const at = (x, y) => page.evaluate(([px, py]) => {
    const svg = document.querySelector(".sk-canvas").getBoundingClientRect();
    const o = document.querySelector(".sk-canvas .origin");
    const step = parseFloat(document.querySelector(".sk-place").textContent.match(/grid ([\d.]+) mm/)[1]);
    const xs = [...document.querySelector(".sk-grid .minor").getAttribute("d").matchAll(/M([-\d.]+) ([-\d.]+)L([-\d.]+) ([-\d.]+)/g)]
      .filter((m) => m[1] === m[3]).map((m) => +m[1]);
    const gaps = xs.slice(1).map((v, i) => v - xs[i]).sort((a, b) => a - b);
    const scale = gaps[0] / step;
    return [svg.left + +o.getAttribute("cx") + px * scale, svg.top + +o.getAttribute("cy") - py * scale];
  }, [x, y]);
  const move = async (x, y) => page.mouse.move(...await at(x, y), { steps: 3 });
  const click = async (x, y, options) => { await move(x, y); await page.mouse.click(...await at(x, y), options); };
  const key = (k) => page.keyboard.press(k);
  const tool = (id) => page.locator(`[data-sk="${id}"]`).click();
  const rule = (id) => page.locator(`[data-rule="${id}"]`).click();
  const status = () => page.locator(".sk-state").innerText();
  const message = () => page.locator(".sk-message").innerText();
  const until = async (test, what) => {
    let s = null;
    for (let k = 0; k < 60; k += 1) { s = await state(); if (test(s)) return s; await page.waitForTimeout(50); }
    throw new Error(`never: ${what}\n${JSON.stringify(s)}\nmessage: ${await message()}`);
  };
  const near = (a, b, tol = 1e-3) => assert.ok(a.length === b.length && a.every((v, i) => Math.abs(v - b[i]) < tol), `${a} is not ${b}`);
  const item = (name) => page.locator(`[role=treeitem][data-name="${name}"] > .tree-row`);
  const gone = () => page.locator("#sketch-editor").waitFor({ state: "hidden" });

  // ---- a new sketch: a rectangle with a typed size, a hole in the middle of it
  await page.locator('[data-command="newsketch"]').click();
  await page.locator(".ribbon-pop button[type=submit]").click();
  await page.locator("#sketch-editor").waitFor();
  await key("r");
  await click(0, 0);
  await move(30, 15);
  await shot("1-rectangle");
  await page.keyboard.type("40 x 20");
  await key("Enter");
  let s = await until((x) => x.geometry.length === 4, "a rectangle");
  near(s.geometry[0].p, [0, 0, 40, 0]);
  near(s.geometry[1].p, [40, 0, 40, 20]);
  assert.ok(s.status.fully, "typed sizes and the origin fix the rectangle");
  await key("f");
  await key("c");
  await click(20, 10);
  await page.keyboard.type("8");
  await key("Enter");
  s = await until((x) => x.geometry.length === 5, "a circle");
  assert.match(await status(), /centre of Circle 5 can move any way/);
  log("rectangle and circle drawn by typing sizes");

  // ---- the Dimension tool: from the circle's centre to two sides; then a value in the list
  await key("d");
  await click(20, 10);
  await click(10, 0);
  await page.locator(".sk-value input").waitFor();
  await key("Enter");
  await until((x) => x.constraints.length === 13, "the first distance");
  await click(20, 10);
  await click(0, 5);
  await page.locator(".sk-value input").fill("12");
  await shot("2-dimension");
  await key("Enter");
  s = await until((x) => x.constraints.length === 14, "the second distance");
  near(s.geometry[4].p, [12, 10, 4]);
  assert.ok(s.status.fully);
  assert.match(await status(), /Fully constrained/);
  await key("Escape");
  const width = page.locator(".sk-row", { hasText: "Length of Line 1" }).locator("input");
  await width.fill("2 in");
  await width.press("Enter");
  s = await until((x) => Math.abs(x.geometry[0].p[2] - 50.8) < 1e-6, "a width of 2 in");
  await shot("3-fully-constrained");
  await key("Control+z");
  await until((x) => Math.abs(x.geometry[0].p[2] - 40) < 1e-6, "undo");
  await key("Control+y");
  await until((x) => Math.abs(x.geometry[0].p[2] - 50.8) < 1e-6, "redo");
  await key("Control+z");
  await until((x) => Math.abs(x.geometry[0].p[2] - 40) < 1e-6, "undo again");
  log("dimensions, a value in inches, undo and redo");

  // ---- one constraint too many is told in words, blocks Finish, and can be taken away
  await click(10, 0);
  await rule("DistanceX");
  await page.locator(".sk-value input").fill("35");
  await key("Enter");
  await until((x) => !x.status.ok, "a contradiction");
  assert.match(await status(), /do not go together/);
  await shot("4-conflict");
  await page.locator(".sk-end .btn.primary").click();
  await page.locator(".sk-message.error").waitFor();
  assert.match(await message(), /not finished/);
  await page.locator(".sk-state .sk-row", { hasText: "Horizontal distance" }).locator('button[title="Remove this constraint"]').click();
  await until((x) => x.status.ok && x.constraints.length === 14, "the contradiction gone");
  log("a contradicting dimension is explained and removed");

  // ---- a page reload goes on with the same sketch; the model is still empty
  await page.reload();
  await page.locator("#sketch-editor").waitFor();
  assert.equal((await api("/tree")).objects.length, 0);
  log("the sketch survives a reload");

  // ---- Finish and extrude with the ribbon's own form
  await page.locator(".sk-end .btn", { hasText: "extrude" }).click();
  await page.locator('.ribbon-pop[aria-label="Extrude"] input').first().waitFor();
  await shot("5-extrude");
  await page.locator('.ribbon-pop[aria-label="Extrude"] button[type=submit]').click();
  await item("Pad").waitFor({ timeout: 30000 }).catch(async () => { await item("Body").locator(".twisty").click(); await item("Pad").waitFor(); });
  log("finished and extruded");

  // ---- a sketch on the top face: an edge as reference, a dragged circle, a slot, arcs
  const box = await page.locator("#viewer").boundingBox();
  await page.locator('[data-view="top"]').click();
  await page.waitForTimeout(700);
  await page.mouse.click(box.x + box.width / 2 + 60, box.y + box.height / 2);
  await page.locator('[data-command="facesketch"]:not([aria-disabled])').click();
  await page.locator("#sketch-editor").waitFor();
  s = await state();
  assert.equal(s.scene.refs.length, 5, "the face's edges");
  const xs = s.scene.refs.flatMap((r) => r.p.map((p) => p[0])), ys = s.scene.refs.flatMap((r) => r.p.map((p) => p[1]));
  const [x0, y0] = [Math.min(...xs), Math.min(...ys)];
  await tool("ref");
  await click(x0 + 30, y0);
  await until((x) => x.external.length === 1, "a reference edge");
  await key("c");
  await click(x0 + 30, y0 + 10);
  await click(x0 + 33, y0 + 10);
  s = await until((x) => x.geometry.length === 1, "a circle");
  await key("Escape");
  await key("Escape");
  const c = s.geometry[0].p;
  await move(c[0], c[1]);
  await page.mouse.down();
  await page.mouse.move(...await at(c[0] - 4, c[1] + 2), { steps: 12 });
  await shot("6-dragging");
  await page.mouse.up();
  await until((x) => x.can_undo && Math.hypot(x.geometry[0].p[0] - c[0] + 4, x.geometry[0].p[1] - c[1] - 2) < 0.6, "the circle dragged");
  const now = (await state()).geometry[0].p;
  await key("d");
  await click(now[0], now[1]);
  await click(x0 + 30, y0);
  await page.locator(".sk-value input").fill("9");
  await key("Enter");
  s = await until((x) => x.constraints.some((k) => k.type === "Distance" && Math.abs(k.value - 9) < 1e-6), "a distance to the model's edge");
  assert.ok(Math.abs(s.geometry[0].p[1] - y0 - 9) < 1e-6);
  await shot("7-on-face");
  await page.locator(".sk-end .btn", { hasText: "pocket" }).click();
  await page.locator('.ribbon-pop[aria-label="Pocket"]').waitFor();
  await page.locator('.ribbon-pop[aria-label="Pocket"] input[type=checkbox]').first().check();
  await page.locator('.ribbon-pop[aria-label="Pocket"] button[type=submit]').click();
  await item("Pocket").waitFor({ timeout: 30000 });
  await page.waitForTimeout(600);
  await shot("8-pocket");
  log("a sketch on a face, held to its edge, dragged and pocketed");

  // ---- the other tools, in a sketch that is then cancelled
  const before = JSON.stringify((await api("/tree")).objects.map((o) => o.name));
  await page.evaluate(() => window.CopilotSketch.open({ plane: "XZ", body: "none" }));
  await page.locator("#sketch-editor").waitFor();
  await key("Escape");  // it starts with connected lines
  for (let k = 0; k < 4; k += 1) await key("-");
  await key("p");
  await click(-30, 0);
  await click(-10, 0);
  await until((x) => x.geometry.length === 1, "the first line");
  await key("a");  // a tangent arc goes on from it
  await click(-10, 10);
  await until((x) => x.geometry.length === 2, "a tangent arc");  // then lines again
  await click(-30, 10);
  await until((x) => x.geometry.length === 3, "the second line");
  await click(-30, 0);  // the first point: closes the outline
  s = await until((x) => x.geometry.length === 4, "a closed outline");
  assert.deepEqual([s.status.closed, s.status.open], [1, 0]);
  const types = s.constraints.map((k) => k.type);
  assert.ok(types.filter((t) => t === "Tangent").length === 2 && types.includes("Vertical"), types.join());
  await key("s");
  await click(10, 10);
  await click(30, 10);
  await page.keyboard.type("6");
  await key("Enter");
  s = await until((x) => x.geometry.length === 8, "a slot");
  assert.ok(Math.abs(s.geometry[4].p[2] - 3) < 1e-6, "6 mm wide");
  await key("Shift+R");
  await click(20, -15);
  await click(30, -10);
  s = await until((x) => x.geometry.length === 13, "a rectangle around its centre");
  await key("a");
  await click(-30, -10);
  await click(-10, -10);
  await click(-20, -20);
  s = await until((x) => x.geometry.length === 14, "an arc through three points");
  near(s.geometry[13].p.slice(0, 3), [-20, -10, 10], 0.1);
  await key("Shift+A");
  await click(0, -25);
  await click(5, -25);
  await move(4, -21);
  await click(0, -20);
  s = await until((x) => x.geometry.length === 15, "an arc around its centre");
  near(s.geometry[14].p, [0, -25, 5, 0, Math.PI / 2], 1e-3);
  await shot("9-tools");
  await key("l");
  await click(25, -20);
  await click(25, -5);
  await until((x) => x.geometry.length === 16, "a line across the rectangle");
  await key("t");
  await click(25, -7);  // the piece above the rectangle
  s = await until((x) => x.geometry.length === 16 && Math.abs(Math.max(x.geometry[15].p[1], x.geometry[15].p[3]) + 10) < 0.05, "the line trimmed");
  await key("Escape");
  await click(25, -15);
  await key("Delete");
  await until((x) => x.geometry.length === 15, "the line deleted");
  await click(15, -10);  // the rectangle's top: construction geometry
  await key("x");
  await until((x) => x.geometry.filter((g) => g.x).length === 2, "a construction line");
  log("lines, arcs, slot, rectangles, trim, delete and construction");

  // ---- constraints from the panel, for two new lines
  await key("l");
  await click(-30, 25);
  await click(-10, 27);
  await until((x) => x.geometry.length === 16, "a line");
  await click(-30, 30);
  await click(-12, 35);
  await until((x) => x.geometry.length === 17, "another line");
  await key("Escape");
  await click(-20, 26);
  await page.keyboard.down("Shift");
  await click(-21, 32.5);
  await page.keyboard.up("Shift");
  await rule("Parallel");
  s = await until((x) => x.constraints.some((k) => k.type === "Parallel"), "parallel lines");
  const slope = (g) => (g.p[3] - g.p[1]) / (g.p[2] - g.p[0]);
  assert.ok(Math.abs(slope(s.geometry[15]) - slope(s.geometry[16])) < 1e-6);
  await page.emulateMedia({ colorScheme: "dark" });
  await shot("10-dark");
  await page.emulateMedia({ colorScheme: "light" });
  log("constraints for a selection");

  // ---- drawing with the keyboard only
  const count = s.geometry.length;
  await page.locator(".sk-canvas").focus();
  await key("l");
  await key("ArrowRight");
  await key("Space");
  for (let k = 0; k < 4; k += 1) await key("ArrowUp");
  await key("Space");
  await until((x) => x.geometry.length === count + 1, "a line drawn with the arrow keys");
  await key("Escape");

  // ---- Cancel asks, and leaves the model as it was
  await page.locator(".sk-end .btn", { hasText: "Cancel" }).click();
  await gone();
  assert.match(dialogs.at(-1), /without keeping what you drew/);
  assert.equal(JSON.stringify((await api("/tree")).objects.map((o) => o.name)), before);
  log("cancelled: the model is as it was");

  // ---- a double-click in the design tree opens a sketch again; one version per edit
  const versions = (await api("/history")).versions.length;
  await page.locator('[role=treeitem][data-name="Pad"] > .tree-row .twisty').click();
  await item("Sketch").dblclick();
  await page.locator("#sketch-editor").waitFor();
  const size = page.locator(".sk-row", { hasText: "Length of Line 1" }).locator("input");
  await size.fill("60");
  await size.press("Enter");
  await until((x) => Math.abs(x.geometry[0].p[2] - 60) < 1e-6, "a width of 60");
  await size.fill("44");
  await size.press("Enter");
  await until((x) => Math.abs(x.geometry[0].p[2] - 44) < 1e-6, "a width of 44");
  await page.locator(".sk-end .btn.primary").click();
  await gone();
  assert.equal((await api("/history")).versions.length, versions + 1);
  log("an edit from the design tree is one version");

  assert.deepEqual(errors, []);
  await browser.close();
  log("done");
}

main().catch(async (err) => {
  if (page) await page.screenshot({ path: `${OUT}/failure.png` }).catch(() => {});
  console.error(err);
  process.exit(1);
});
