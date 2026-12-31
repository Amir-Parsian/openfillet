// Drives the web app's 3D view in Chromium (Playwright for node) and prints what it saw as JSON.
//
//   node tests/js/viewer_browser.js <base url> <project id> <folder for screenshots> [fake|freecad]
//
// Used by tests/test_web_viewer.py (a stand-in engine whose model is a 40 x 30 x 10 box and a
// cylinder r5 x 10 at (60, 15)) and tests/freecad/test_web_viewer_freecad.py (a real FreeCAD with a
// 40 x 30 x 10 box). The Python tests make the assertions; this script only acts and reports. When
// Chromium cannot start, it prints {"skip": reason}.
"use strict";

const path = require("node:path");

async function main() {
  const [base, pid, out, scenario = "fake"] = process.argv.slice(2);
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
    if (scenario === "freecad") await freecad(browser, base, pid, out, r);
    else if (scenario === "results") await results(browser, base, pid, out, r);
    else if (scenario === "looks") await looks(browser, base, pid, out, r);
    else await fake(browser, base, pid, out, r);
  } catch (err) {
    r.errors.push(`script: ${err.stack || err}`);
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(r));
}

async function open(browser, base, pid, r, width = 1440, height = 900, context = null) {
  const ctx = context || await browser.newContext({ viewport: { width, height } });
  const page = await ctx.newPage();
  page.on("pageerror", (e) => r.errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") r.errors.push(`console: ${m.text()}`); });
  await page.goto(`${base}/#/p/${pid}`);
  await page.waitForFunction(() => {
    const v = document.querySelector("#viewer").copilotViewer;
    return v && v.objects.length > 0 && v.camera;
  }, null, { timeout: 30000 });
  await page.waitForTimeout(400);
  return { page, ctx };
}

/** Helpers bound to a page: run code with the viewer as ``v``, find model points on the screen. */
function helpers(page) {
  const V = (body, arg) => page.evaluate(([b, a]) => {
    const v = document.querySelector("#viewer").copilotViewer;
    return new Function("v", "arg", b)(v, a); // eslint-disable-line no-new-func
  }, [body, arg]);
  const at = async (p) => {
    const box = await page.locator("#viewer canvas").boundingBox();
    const s = await V("return v.project(arg)", p);
    return [box.x + s[0], box.y + s[1]];
  };
  const panel = () => page.evaluate(() => document.querySelector(".measure-panel").innerText);
  const dir = () => V("return v.cameraState().direction.map((x) => Math.round(x * 1000) / 1000)");
  const settle = async () => { // until the view has turned (its animation takes 280 ms)
    await page.waitForTimeout(300);
    await page.waitForFunction(() => !document.querySelector("#viewer").copilotViewer.anim, null, { timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(100);
  };
  // wait (a while, on a busy machine) until the measure panel says something; the test then checks what
  const panelSays = (re) => page.waitForFunction((src) => new RegExp(src).test(document.querySelector(".measure-panel").innerText),
    re.source, { timeout: 15000 }).catch(() => {});
  const shown = (sel, state = "visible") => page.locator(sel).waitFor({ state, timeout: 5000 }).catch(() => {});
  // the label in the 3D view is drawn with the next frame, after the panel: wait for its new text
  const dimSays = (re) => page.waitForFunction((src) => {
    const dim = document.querySelector(".viewer-dim");
    return !dim.hidden && new RegExp(src).test(dim.textContent);
  }, re.source, { timeout: 15000 }).catch(() => {});
  return { V, at, panel, dir, settle, panelSays, shown, dimSays };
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
    return [...g.getImageData(Math.round(px), Math.round(py), 1, 1).data.slice(0, 3)];
  }, [png.toString("base64"), x, y]);
}

async function layout(page) {
  return page.evaluate(() => {
    const box = (s) => {
      const e = document.querySelector(s);
      if (!e || e.hidden || !e.offsetParent) return null;
      const b = e.getBoundingClientRect();
      return { x: Math.round(b.x), width: Math.round(b.width), height: Math.round(b.height) };
    };
    return { window: [innerWidth, innerHeight], viewer: box("#viewer"), chat: box(".workspace > .chat"),
      sidebar: box(".sidebar"), files: box("#files-pane"), split: box("#workspace-split"),
      overflow: document.documentElement.scrollWidth > innerWidth };
  });
}

async function fake(browser, base, pid, out, r) {
  const { page, ctx } = await open(browser, base, pid, r);
  const { V, at, panel, dir, settle, panelSays, shown, dimSays } = helpers(page);
  r.layout1440 = await layout(page);
  await page.screenshot({ path: path.join(out, "1440.png") });

  // -- view cube: faces, edges and corners turn the view, as the standard views do
  const cell = async (key) => {
    const b = await page.locator(`.viewer-cube [data-key="${key}"]`).first().boundingBox();
    await page.mouse.click(b.x + b.width / 2, b.y + b.height / 2);
    await settle();
    return dir();
  };
  r.cubeLabels = await page.evaluate(() => [...document.querySelectorAll(".viewer-cube text")].map((t) => t.textContent).sort());
  r.cubeTop = await cell("0,0,1");
  r.cubeTopUp = await V("return v.cameraState().up.map((x) => Math.round(x * 1000) / 1000)");
  r.cubeEdge = await cell("0,-1,1");
  r.cubeCorner = await cell("1,-1,1");
  await page.locator("#viewer canvas").focus();
  await page.keyboard.press("1");
  await settle();
  r.key1 = await dir();
  await page.keyboard.press("0");
  await settle();

  // -- grid
  await shown(".viewer-grid-label");
  r.grid = { label: await page.locator(".viewer-grid-label").innerText(), pressed: await page.getAttribute("#grid-btn", "aria-pressed") };
  await page.keyboard.press("g");
  await shown(".viewer-grid-label", "hidden");
  r.gridOff = { hidden: await page.locator(".viewer-grid-label").isHidden(), pressed: await page.getAttribute("#grid-btn", "aria-pressed") };
  await page.keyboard.press("g");

  // -- picking in both projections, zooming to the pointer
  let [x, y] = await at([20, 15, 10]);
  await page.mouse.click(x, y);
  r.pickOrtho = await V("return v.selection()");
  await page.keyboard.press("Escape");
  await page.click("#persp-btn");
  await settle();
  r.persp = { projection: await V("return v.projection"), pressed: await page.getAttribute("#persp-btn", "aria-pressed") };
  [x, y] = await at([20, 15, 10]);
  await page.mouse.click(x, y);
  r.pickPersp = await V("return v.selection()");
  await page.keyboard.press("Escape");
  const zoomed = async () => {
    const [zx, zy] = await at([30, 22, 10]);
    const before = await V("const b = v.canvas.getBoundingClientRect(); return { p: v.surfacePoint(arg[0] - b.x, arg[1] - b.y), h: v.camera.height }", [zx, zy]);
    await page.mouse.move(zx, zy);
    await page.mouse.wheel(0, -400);
    await page.waitForFunction((h) => document.querySelector("#viewer").copilotViewer.camera.height < h, before.h, { timeout: 5000 })
      .catch(() => {});
    await page.waitForTimeout(150);
    const [ax, ay] = await at(before.p);
    return { drift: Math.hypot(ax - zx, ay - zy), before: before.h, after: await V("return v.camera.height") };
  };
  r.zoomPersp = await zoomed();
  await page.screenshot({ path: path.join(out, "perspective.png") });
  await page.locator("#viewer canvas").focus();
  await page.keyboard.press("p");
  r.ortho = await V("return v.projection");
  await page.keyboard.press("0");
  await settle();
  r.zoomOrtho = await zoomed();
  await page.keyboard.press("0");
  await settle();

  // -- section plane
  [x, y] = await at([20, 15, 10]);
  const box = await page.locator("#viewer canvas").boundingBox();
  r.capAt = [x - box.x, y - box.y];
  const pickHere = () => V("const e = v.pickTable[v.pickAt(arg[0], arg[1])]; return e ? `${e.obj.name}:${e.kind}${e.index + 1}` : null", r.capAt);
  r.pickBefore = await pickHere();
  const shotOff = await page.locator("#viewer canvas").screenshot({ path: path.join(out, "section-off.png") });
  await page.click("#section-btn");
  await settle();
  r.section1 = await V("return { ...v.section }");
  r.sectionPressed = await page.getAttribute("#section-btn", "aria-pressed");
  await page.click(".section-panel .vp-btn >> text=Z");
  await page.locator(".section-panel .vp-number").fill("5");
  await page.locator(".section-panel .vp-number").press("Enter");
  await settle();
  r.section2 = await V("return { ...v.section, clip: v.clipPlane() }");
  r.pickCut = await pickHere();
  const shotCut = await page.locator("#viewer canvas").screenshot({ path: path.join(out, "section-z5.png") });
  r.capColor = { off: await pixel(page, shotOff, ...r.capAt), cut: await pixel(page, shotCut, ...r.capAt) };
  await page.screenshot({ path: path.join(out, "section.png") });
  await page.click(".section-panel .vp-btn >> text=Flip");
  await settle();
  r.pickFlip = await pickHere();
  await page.click(".section-panel [aria-label='Turn the section off']");
  await shown(".section-panel", "hidden");
  r.sectionOff = { on: await V("return v.section.on"), pressed: await page.getAttribute("#section-btn", "aria-pressed"),
    hidden: await page.locator(".section-panel").isHidden() };

  // -- measuring
  await page.click("#measure-btn");
  r.measureOn = { on: await V("return v.measuring()"), pressed: await page.getAttribute("#measure-btn", "aria-pressed"),
    hint: await panel() };
  [x, y] = await at([40, 0, 10]);
  await page.mouse.move(x + 5, y - 4);
  await shown(".viewer-snap");
  r.snapLabel = await page.locator(".viewer-snap").innerText();
  await page.mouse.click(x + 5, y - 4);
  [x, y] = await at([40, 30, 10]);
  await page.mouse.click(x - 4, y + 4);
  await panelSays(/Distance/);
  await dimSays(/mm/);
  r.vertexVertex = { panel: await panel(), dim: await page.locator(".viewer-dim").innerText() };
  await page.screenshot({ path: path.join(out, "measure-distance.png") });
  await page.keyboard.press("Escape");
  await shown(".viewer-dim", "hidden");
  r.afterEsc = { panel: await panel(), on: await V("return v.measuring()"), dimHidden: await page.locator(".viewer-dim").isHidden() };
  // the cylinder's top circle: centre snap, then the edge itself (FreeCAD's exact values)
  [x, y] = await at([60, 15, 10]);
  await page.mouse.move(x + 3, y + 2);
  await page.waitForFunction(() => document.querySelector(".viewer-snap").textContent === "Centre", null, { timeout: 5000 }).catch(() => {});
  r.centreSnap = await page.locator(".viewer-snap").innerText();
  await page.mouse.click(x + 3, y + 2);
  [x, y] = await at([20, 15, 10]);
  await page.mouse.click(x, y);
  await panelSays(/Distance/);
  r.centreFace = await panel();
  await page.keyboard.press("Escape");
  [x, y] = await at([62.5, 15 - 4.33, 10]); // on the top circle, away from the seam
  await page.mouse.click(x, y);
  await panelSays(/Exact values/);
  await dimSays(/^R /);
  r.edge = { panel: await panel(), dim: await page.locator(".viewer-dim").innerText() };
  await page.screenshot({ path: path.join(out, "measure-edge.png") });
  await page.keyboard.press("Escape");
  // two faces of the box: top and front
  [x, y] = await at([10, 8, 10]);
  await page.mouse.click(x, y);
  [x, y] = await at([20, 0, 4]);
  await page.mouse.click(x, y);
  await panelSays(/Exact values/);
  r.faces = await panel();
  await page.screenshot({ path: path.join(out, "measure-faces.png") });
  // Esc from elsewhere on the page clears, then stops measuring; clicks never selected anything
  await page.locator(".ribbon").click({ position: { x: 5, y: 5 } });
  await page.keyboard.press("Escape");
  r.escElsewhere = await V("return v.measure.picks.length");
  await page.keyboard.press("Escape");
  r.measureOff = { on: await V("return v.measuring()"), pressed: await page.getAttribute("#measure-btn", "aria-pressed") };
  r.selectionAfterMeasure = await V("return v.selection().length");

  // -- layout: the splitter, kept across reloads, and the keyboard
  const split = await page.locator("#workspace-split").boundingBox();
  const chatBefore = (await layout(page)).chat.width;
  await page.mouse.move(split.x + split.width / 2, split.y + 200);
  await page.mouse.down();
  await page.mouse.move(split.x + split.width / 2 + 150, split.y + 200, { steps: 5 });
  await page.mouse.up();
  const dragged = await layout(page);
  await page.reload();
  await page.waitForFunction(() => document.querySelector("#viewer").copilotViewer.objects.length > 0);
  const reloaded = await layout(page);
  await page.locator("#workspace-split").focus();
  await page.keyboard.press("ArrowLeft");
  const keyed = await layout(page);
  const aria = await page.evaluate(() => {
    const s = document.querySelector("#workspace-split");
    return { role: s.getAttribute("role"), now: s.getAttribute("aria-valuenow"), text: s.getAttribute("aria-valuetext") };
  });
  await page.keyboard.press("Enter");
  const reset = await layout(page);
  r.split = { before: chatBefore, dragged: dragged.chat.width, reloaded: reloaded.chat.width, keyed: keyed.chat.width,
    reset: reset.chat.width, aria };
  // the sidebar folds away and stays so
  await page.click("#sidebar-collapse");
  const folded = await layout(page);
  await page.reload();
  await page.waitForFunction(() => document.querySelector("#viewer").copilotViewer.objects.length > 0);
  const foldedReloaded = await layout(page);
  await page.screenshot({ path: path.join(out, "sidebar-collapsed.png") });
  await page.click("#sidebar-expand");
  r.sidebar = { folded: folded.sidebar, viewer: folded.viewer, reloaded: foldedReloaded.sidebar, unfolded: (await layout(page)).sidebar,
    focus: await page.evaluate(() => document.activeElement && document.activeElement.id) };
  await ctx.close();

  // -- other window sizes, on a first visit
  for (const [w, h] of [[1920, 1080], [1280, 800]]) {
    const o = await open(browser, base, pid, r, w, h);
    r[`layout${w}`] = await layout(o.page);
    await o.page.screenshot({ path: path.join(out, `${w}.png`) });
    await o.ctx.close();
  }
}

/** An analysis result on the block (ResultsBackend in tests/test_web_viewer.py): colours, legend, marker,
 *  and turning them off and on. */
async function results(browser, base, pid, out, r) {
  const { page, ctx } = await open(browser, base, pid, r);
  const { V } = helpers(page);
  await page.waitForFunction(() => document.querySelector("#viewer").copilotViewer.result, null, { timeout: 15000 })
    .catch(() => {});
  await V("v.setView('top', true)");
  await page.waitForTimeout(500);
  r.result = await V("return v.result ? { object: v.result.object, on: v.resultOn } : null");
  r.legend = await page.evaluate(() => document.querySelector(".result-panel").innerText);
  r.peak = await page.evaluate(() => { const p = document.querySelector(".viewer-peak"); return p.hidden ? null : p.textContent; });
  const canvas = page.locator("#viewer canvas");
  const spot = async (p) => V("return v.project(arg)", p);
  const hotAt = await spot([35, 15, 10]);
  const coldAt = await spot([2, 15, 10]);
  await V("v.setView('iso', true)");
  await page.waitForTimeout(500);
  await page.screenshot({ path: path.join(out, "results-page.png") });
  await V("v.setView('top', true)");
  await page.waitForTimeout(500);
  let shot = await canvas.screenshot({ path: path.join(out, "results-on.png") });
  r.colors = { hot: await pixel(page, shot, ...hotAt), cold: await pixel(page, shot, ...coldAt) };
  await page.click(".result-panel .vp-icon");
  await page.waitForTimeout(300);
  shot = await canvas.screenshot({ path: path.join(out, "results-off.png") });
  r.colors.off = await pixel(page, shot, ...hotAt);
  r.off = await page.evaluate(() => ({
    panel: !document.querySelector(".result-panel").hidden,
    show: document.querySelector(".result-show").hidden ? null : document.querySelector(".result-show").textContent,
    peak: !document.querySelector(".viewer-peak").hidden,
  }));
  await page.click(".result-show");
  await page.waitForTimeout(300);
  shot = await canvas.screenshot({ path: path.join(out, "results-again.png") });
  r.colors.again = await pixel(page, shot, ...hotAt);
  r.again = await V("return v.resultOn && !document.querySelector('.result-panel').hidden");
  await ctx.close();
}

/** The colours at many points of a PNG screenshot (each the mean of 3 x 3 pixels), read back through a canvas. */
async function colours(page, png, points) {
  return page.evaluate(async ([data, pts]) => {
    const img = new Image();
    img.src = `data:image/png;base64,${data}`;
    await img.decode();
    const c = document.createElement("canvas");
    c.width = img.width;
    c.height = img.height;
    const g = c.getContext("2d");
    g.drawImage(img, 0, 0);
    return pts.map(([x, y]) => {
      const d = g.getImageData(Math.round(x) - 1, Math.round(y) - 1, 3, 3).data;
      const sum = [0, 0, 0];
      for (let i = 0; i < d.length; i += 4) for (let k = 0; k < 3; k++) sum[k] += d[i + k];
      return sum.map((s) => Math.round(s / 9));
    });
  }, [png.toString("base64"), points]);
}

/** Appearances and environments (LooksBackend in tests/test_web_viewer.py: an oak block, a chrome pin and a
 *  red see-through cover): the Environment menu, and the picture of the 3D view at a lattice of points, which
 *  the Python test compares with what openfillet/scene/render.py draws for the same camera. */
async function looks(browser, base, pid, out, r) {
  const { page, ctx } = await open(browser, base, pid, r);
  const { V } = helpers(page);
  const canvas = page.locator("#viewer canvas");
  const state = () => V(`return { env: v.env.id, floor: v.floorShown(), shadow: v.shadow.on, grid: !!v.grid,
    surfaces: v.objects.map((o) => o.surface.name), gl: v.gl.getError() }`);
  const buttons = () => page.evaluate(() => ({ edges: document.querySelector("#edges-btn").disabled,
    grid: document.querySelector("#grid-btn").disabled, title: document.querySelector("#grid-btn").title }));
  const picture = async (name) => {
    await page.waitForFunction(() => !document.querySelector(".toast"), null, { timeout: 10000 }).catch(() => {});
    await page.mouse.move(5, 5); // nothing under the pointer is highlighted
    await page.waitForTimeout(300);
    const shot = await canvas.screenshot({ path: path.join(out, `${name}.png`) });
    const size = await V("return [v.canvas.width, v.canvas.height]");
    const points = [];
    for (let j = 1; j < 16; j++) for (let i = 1; i < 20; i++) points.push([(size[0] * i) / 20, (size[1] * j) / 16]);
    const named = {};
    for (const [key, p] of Object.entries({ block: [12, 8, 10], pin: [60, 15, 10], cover: [20, 15, 30] })) {
      named[key] = (await colours(page, shot, [await V("return v.project(arg)", p)]))[0];
    }
    return { camera: await V("return v.cameraState()"), size, points, colours: await colours(page, shot, points), named };
  };
  r.plain = await state();
  r.plainButtons = await buttons();

  // the menu: Plain, the ready-made environments, and a way to describe one
  await page.click("#env-btn");
  r.menu = await page.evaluate(() => [...document.querySelectorAll("#env-menu button")].map((b) => ({
    text: b.innerText.replace(/\s+/g, " ").trim(), checked: b.getAttribute("aria-checked") })));
  await page.click('#env-menu button:has-text("Studio")');
  await page.waitForFunction(() => document.querySelector("#viewer").copilotViewer.env.id === "studio", null, { timeout: 15000 })
    .catch(() => {});
  r.studio = await state();
  r.studioButtons = await buttons();
  r.studioPicture = await picture("studio");

  await page.click("#env-btn");
  r.menuStudio = await page.evaluate(() => [...document.querySelectorAll('#env-menu button[aria-checked="true"]')]
    .map((b) => b.innerText.replace(/\s+/g, " ").trim()));
  await page.click('#env-menu button:has-text("Dark showroom")');
  await page.waitForFunction(() => document.querySelector("#viewer").copilotViewer.env.id === "showroom", null, { timeout: 15000 })
    .catch(() => {});
  r.showroom = await state();
  r.showroomPicture = await picture("showroom");

  // from below there is no floor to look at; in perspective the picture is still drawn without errors
  await V("v.setView('bottom', true)");
  await page.waitForTimeout(600);
  await V("v.setProjection('perspective'); v.setView('iso', true)");
  await page.waitForTimeout(600);
  await canvas.screenshot({ path: path.join(out, "showroom-perspective.png") });
  r.perspective = await state();

  // one's own: the request goes to the message box
  await page.click("#env-btn");
  await page.click('#env-menu button:has-text("Describe your own")');
  r.describe = await page.evaluate(() => ({ text: document.querySelector("#input").value,
    focused: document.activeElement === document.querySelector("#input"), menu: document.querySelector("#env-menu").hidden }));

  // back to plain: the grid and the edges again
  await page.click("#env-btn");
  await page.click('#env-menu button:has-text("Plain")');
  await page.waitForFunction(() => document.querySelector("#viewer").copilotViewer.env.id === "plain", null, { timeout: 15000 })
    .catch(() => {});
  await page.waitForTimeout(300);
  r.back = await state();
  r.backButtons = await buttons();
  await ctx.close();
}

async function freecad(browser, base, pid, out, r) {
  const { page, ctx } = await open(browser, base, pid, r);
  const { V, at, panel, panelSays } = helpers(page);
  r.closed = await V("return v.objects.map((o) => o.closed)");
  // FreeCAD measures an edge exactly; two vertices are measured from their positions
  await page.click("#measure-btn");
  let [x, y] = await at([10, 0, 10]); // a quarter along the top front edge: not a snap point
  await page.mouse.click(x, y);
  await page.waitForFunction(() => /Exact values/.test(document.querySelector(".measure-panel").innerText), null, { timeout: 20000 })
    .catch(() => {});
  r.edge = await panel();
  await page.keyboard.press("Escape");
  [x, y] = await at([0, 0, 10]);
  await page.mouse.click(x + 3, y + 3);
  [x, y] = await at([40, 30, 10]);
  await page.mouse.click(x - 3, y + 3);
  await panelSays(/Distance/);
  r.diagonal = await panel();
  // top and front faces: FreeCAD's angle
  await page.keyboard.press("Escape");
  [x, y] = await at([10, 8, 10]);
  await page.mouse.click(x, y);
  [x, y] = await at([20, 0, 4]);
  await page.mouse.click(x, y);
  await page.waitForFunction(() => /Exact values/.test(document.querySelector(".measure-panel").innerText), null, { timeout: 20000 })
    .catch(() => {});
  r.faces = await panel();
  await page.screenshot({ path: path.join(out, "freecad-measure.png") });
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  // a capped section through the solid
  [x, y] = await at([20, 15, 10]);
  const box = await page.locator("#viewer canvas").boundingBox();
  const here = [x - box.x, y - box.y];
  const shotOff = await page.locator("#viewer canvas").screenshot({ path: path.join(out, "freecad-section-off.png") });
  await page.click("#section-btn");
  await page.click(".section-panel .vp-btn >> text=Z");
  await page.locator(".section-panel .vp-number").fill("5");
  await page.locator(".section-panel .vp-number").press("Enter");
  await page.waitForTimeout(400);
  r.capAt = here;
  r.pickCut = await V("const e = v.pickTable[v.pickAt(arg[0], arg[1])]; return e ? e.kind : null", here);
  const shotCut = await page.locator("#viewer canvas").screenshot({ path: path.join(out, "freecad-section-z5.png") });
  r.capColor = { off: await pixel(page, shotOff, ...here), cut: await pixel(page, shotCut, ...here) };
  await ctx.close();
}

main().catch((err) => { console.log(JSON.stringify({ errors: [String(err.stack || err)] })); });
