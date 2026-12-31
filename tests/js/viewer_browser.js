// Drives the web app's 3D view in Chromium (Playwright for node) and prints what it saw as JSON.
//
//   node tests/js/viewer_browser.js <base url> <project id> <folder for screenshots>
//        [fake|freecad|results|handson|nohandson|handson-freecad]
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
    else if (scenario === "handson") await handson(browser, base, pid, out, r);
    else if (scenario === "handson-looks") await handsonLooks(browser, base, pid, out, r);
    else if (scenario === "nohandson") await noHandson(browser, base, pid, out, r);
    else if (scenario === "handson-freecad") await handsonFreecad(browser, base, pid, out, r);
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

/** What hands-on mode shows and has, for the Python tests to look at. */
function handsOnState(page) {
  return page.evaluate(() => {
    const v = document.querySelector("#viewer").copilotViewer;
    const h = v.interaction;
    const w = h && h.world;
    const round = (x, n = 2) => Math.round(x * 10 ** n) / 10 ** n;
    const panel = document.querySelector(".handson-panel");
    const pull = document.querySelector(".viewer-pull");
    const out = { on: v.tools().handsOn, pressed: document.querySelector("#handson-btn").getAttribute("aria-pressed"),
      projection: v.projection, floor: v.floor, poses: v.poses ? v.poses.size : null, panel: !!panel && !panel.hidden,
      hint: document.querySelector("#viewer-hint").textContent, selection: v.selection().length };
    const cam = v.cameraState();
    out.camera = [...cam.direction, ...cam.center, cam.height].map((x) => round(x, 3));
    if (!w) return out;
    out.asleep = w.asleep;
    out.status = document.querySelector(".ho-status").textContent;
    out.pull = pull.hidden ? null : pull.textContent;
    out.newtons = w.hand ? round(w.hand.pull, 4) : null;
    out.bodies = {};
    for (const b of w.bodies) out.bodies[b.label] = { at: b.x.map((x) => round(x * 1000)), moves: b.im > 0 };
    out.speed = round(Math.max(...w.bodies.map((b) => Math.hypot(...b.v))), 4); // m/s, of the fastest
    out.joints = {};
    for (const j of w.joints) for (const a of j.list) out.joints[j.label] = { value: round(a.kind === "angle" ? a.value * 180 / Math.PI : a.value * 1000), mode: a.mode, stop: a.atStop };
    out.rows = [...document.querySelectorAll(".ho-joint-head")].map((e) => e.innerText.replace(/\s+/g, " ").trim());
    return out;
  });
}

/** Helpers for hands-on mode, bound to a page. */
function handsOnHelpers(page) {
  const state = () => handsOnState(page);
  const world = (on) => page.waitForFunction((want) => {
    const h = document.querySelector("#viewer").copilotViewer.interaction;
    return want ? !!(h && h.world) : !h;
  }, on, { timeout: 30000 }).catch(() => {});
  // until everything lies still (or, with ``test``, until it says so): the page computes in real time
  const until = async (test = null, ms = 15000) => {
    const end = Date.now() + ms;
    let s = await state();
    while (Date.now() < end && !(test ? test(s) : s.asleep)) {
      await page.waitForTimeout(100);
      s = await state();
    }
    return s;
  };
  // press the mouse at ``from`` and move it to ``to``; the button stays down
  const drag = async (from, to, steps = 24) => {
    await page.mouse.move(from[0], from[1]);
    await page.waitForTimeout(150);
    await page.mouse.down();
    for (let i = 1; i <= steps; i++) {
      await page.mouse.move(from[0] + ((to[0] - from[0]) * i) / steps, from[1] + ((to[1] - from[1]) * i) / steps);
      await page.waitForTimeout(16);
    }
  };
  return { state, world, until, drag };
}

/** Hands-on mode with the stand-in engine that weighs its parts (HandsOnBackend in tests/test_web_viewer.py):
 *  the block (held), a lever hinged on top of it and a loose steel pin. */
async function handson(browser, base, pid, out, r) {
  const { page, ctx } = await open(browser, base, pid, r);
  const { V, at } = helpers(page);
  const { state, world, until, drag } = handsOnHelpers(page);
  const pickAt = (p) => V("const e = v.pickTable[v.pickAt(arg[0], arg[1])]; return e ? `${e.obj.name}:${e.kind}${e.index}` : null", p);

  r.before = await state();
  const top = await V("return v.project([20, 4, 10])");
  r.pickBefore = await pickAt(top);
  await page.click("#handson-btn");
  await world(true);
  r.entered = await until();
  await page.screenshot({ path: path.join(out, "handson.png") });

  // -- what is under the pointer: the held base says so, a loose part can be taken
  let p = await at([20, 4, 10]);
  await page.mouse.move(p[0], p[1]);
  await page.waitForTimeout(250);
  r.hoverBase = { label: await page.locator(".viewer-label").innerText(), cursor: await V("return v.canvas.style.cursor") };
  p = await at([60, 15, 10]);
  await page.mouse.move(p[0], p[1]);
  await page.waitForTimeout(250);
  r.hoverPin = { label: await page.locator(".viewer-label").innerText(), cursor: await V("return v.canvas.style.cursor") };

  // -- lift the pin: it hangs in the hand, which pulls with its weight; let go and it falls back
  await drag(p, [p[0], p[1] - 160]);
  r.lifted = await until((s) => s.bodies.Pin.at[2] > 12 && s.speed < 0.002 && Math.abs(s.newtons - 0.0605) < 0.002, 8000);
  r.liftedPose = await V("const m = v.poses && v.poses.get('pin.step'); return m ? m[14] : null");
  await page.screenshot({ path: path.join(out, "handson-pin.png") });
  await page.mouse.up();
  r.dropped = await until();

  // -- the lever turns on its hinge as far as its stop, and falls back when it is let go
  p = await at([36, 15, 14]);
  const past = await at([-25, 15, 45]); // far beyond where the stop lets it go
  await drag(p, past, 30);
  r.leverUp = await until((s) => s.joints.Hinge.stop === -1, 8000);
  await page.screenshot({ path: path.join(out, "handson-lever.png") });
  await page.mouse.up();
  r.leverDown = await until();

  // -- "stays where it is put": the joint's friction holds the lever up
  await page.selectOption(".ho-mode", "hold");
  p = await at([36, 15, 14]);
  await drag(p, past, 30);
  await until((s) => s.joints.Hinge.stop === -1, 8000);
  await page.mouse.up();
  r.leverStays = await until();
  await page.click(".handson-panel .vp-btn"); // Put back
  r.putBack = await until((s) => s.asleep && s.joints.Hinge.value > -0.5);
  await page.selectOption(".ho-mode", "free");

  // -- let go of the base: the block can be lifted, and the lever comes with it
  await page.click(".ho-check input");
  r.baseFree = await until();
  p = await at([20, 4, 10]);
  await drag(p, [p[0], p[1] - 300], 40);
  r.blockUp = await until((s) => s.bodies.Block.at[2] > 15 && s.speed < 0.002 && Math.abs(s.newtons - 0.1334) < 0.004, 8000);
  await page.screenshot({ path: path.join(out, "handson-block.png") });
  await page.mouse.up();
  r.blockDown = await until();

  // -- Esc leaves, also from the panel's own controls; everything is drawn where the model has it
  await page.locator(".ho-strength").focus();
  await page.keyboard.press("Escape");
  await world(false);
  await page.waitForTimeout(200);
  r.left = await state();
  r.pickAfter = await pickAt(await V("return v.project([20, 4, 10])"));
  // -- the key H turns the mode on and off
  await page.locator("#viewer canvas").focus();
  await page.keyboard.press("h");
  await world(true);
  r.keyOn = await until();
  await page.keyboard.press("h");
  await world(false);
  r.keyOff = await state();
  await ctx.close();
}

/** Hands-on mode in an environment (HandsOnLooksBackend in tests/test_web_viewer.py: the studio): the
 *  environment's floor is the floor the parts lie on, and a lifted part casts its shadow from where it is. */
async function handsonLooks(browser, base, pid, out, r) {
  const { page, ctx } = await open(browser, base, pid, r);
  const { V, at } = helpers(page);
  const { world, until, drag } = handsOnHelpers(page);
  const view = () => V(`return { env: v.env.id, on: v.tools().handsOn, floor: v.floor, env_floor: v.floorShown(),
    own_box: v.floorBox() !== v.bounds || v.floor !== null, grid: !!v.grid, shadow: v.shadow.on, cached: v.shadow.key !== "",
    gl: v.gl.getError() }`);
  const light = () => V("return Array.from(v.shadow.matrix).map((x) => Math.round(x * 1e4) / 1e4)");
  const canvas = page.locator("#viewer canvas");
  await page.waitForTimeout(300);
  r.before = await view();

  await page.click("#handson-btn");
  await world(true);
  await until();
  await page.waitForTimeout(200);
  r.entered = await view();
  r.floor_z = await V("return v.floorZ()");
  const lightBefore = await light();
  const shotBefore = await canvas.screenshot();
  const box = await canvas.boundingBox();

  // lift the pin and hold it
  const p = await at([60, 15, 10]);
  await drag(p, [p[0], p[1] - 160]);
  r.lifted = await until((s) => s.bodies.Pin.at[2] > 12 && s.speed < 0.002, 8000);
  await page.waitForTimeout(200);
  r.lifted_view = await view();
  r.pin_pose = await V("const m = v.poses && v.poses.get('pin.step'); return m ? m[14] : null");
  r.shadow_moved = JSON.stringify(await light()) !== JSON.stringify(lightBefore);
  const shotLifted = await canvas.screenshot();
  await page.screenshot({ path: path.join(out, "handson-looks.png") });
  // how much of the picture changed: a lattice of points over the view
  const points = [];
  for (let i = 1; i < 60; i++) for (let j = 1; j < 45; j++) points.push([(box.width * i) / 60, (box.height * j) / 45]);
  const a = await colours(page, shotBefore, points);
  const b = await colours(page, shotLifted, points);
  r.changed = a.filter((c, i) => Math.abs(c[0] - b[i][0]) + Math.abs(c[1] - b[i][1]) + Math.abs(c[2] - b[i][2]) > 24).length;
  await page.mouse.up();
  await until();

  await page.click("#handson-btn");
  await world(false);
  await page.waitForTimeout(300);
  r.left = await view();
  await ctx.close();
}

/** Hands-on mode with a real FreeCAD behind it (tests/freecad/test_handson_freecad.py): a press whose lever
 *  turns on a hinge between 0 and -50 degrees; its grip is at (104, 30, 47), the hinge at (20, y, 40). */
async function handsonFreecad(browser, base, pid, out, r) {
  const { page, ctx } = await open(browser, base, pid, r);
  const { at } = helpers(page);
  const { state, world, until, drag } = handsOnHelpers(page);
  await page.click("#handson-btn");
  await world(true);
  r.entered = await until();
  await page.screenshot({ path: path.join(out, "handson-freecad.png") });
  const grip = await at([104, 30, 47]);
  await drag(grip, [grip[0], grip[1] + 120]); // pressed down: it is on its stop already
  r.pressed = await until((s) => s.newtons > 5, 8000);
  const past = await at([35, 30, 123]); // round the hinge, beyond where the other stop lets it go
  for (let i = 1; i <= 30; i++) {
    await page.mouse.move(grip[0] + ((past[0] - grip[0]) * i) / 30, grip[1] + 120 + ((past[1] - grip[1] - 120) * i) / 30);
    await page.waitForTimeout(16);
  }
  r.lifted = await until((s) => s.joints.Hinge.stop === -1, 8000);
  await page.screenshot({ path: path.join(out, "handson-freecad-lever.png") });
  await page.mouse.up();
  r.released = await until();
  await page.keyboard.press("Escape");
  await world(false);
  r.left = await state();
  await ctx.close();
}

/** An engine that cannot weigh the parts: the button says so and the view stays as it is. */
async function noHandson(browser, base, pid, out, r) {
  const { page, ctx } = await open(browser, base, pid, r);
  await page.click("#handson-btn");
  await page.locator(".toast").first().waitFor({ state: "visible", timeout: 10000 }).catch(() => {});
  r.toast = await page.evaluate(() => [...document.querySelectorAll(".toast")].map((t) => t.textContent));
  r.state = await handsOnState(page);
  r.errors = r.errors.filter((e) => !/501/.test(e)); // the refusal itself, as the browser's console reports it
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
