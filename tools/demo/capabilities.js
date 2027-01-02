// Record one capability film: drive the real OpenFillet app in Chromium the way a person would and keep
// what the window shows.
//
// Started by make_capabilities.py, which starts the scripted model (capabilities_model.py) and the app's
// engine (FreeCAD running `openfillet serve`, as the desktop app does) first.
// Usage: node capabilities.js URL OUT_DIR FILM.json
//
// FILM.json holds the window and a list of actions (see ACTIONS below): a new project, requests typed into
// the chat, orbits of the 3D view, a file's preview, the dynamics timeline, the Simulations list, the
// environment menu. Every click and key press is a real one on the page.
//
// Writes OUT_DIR/frames/*.jpg (the browser's own screencast) and OUT_DIR/timeline.json in the format of
// record.js, so make_demo.py's compositor draws the film: when each frame was shown, where the mouse was,
// the clicks, the captions, the stretches to play faster, and what the page said along the way
// (make_capabilities.py checks those).

"use strict";

const fs = require("fs");
const path = require("path");

function loadPlaywright() {
  const tries = ["playwright", "/opt/node-tools/node_modules/playwright"];
  if (process.env.PLAYWRIGHT_MODULE) tries.unshift(process.env.PLAYWRIGHT_MODULE);
  for (const t of tries) {
    try { return require(t); } catch (_) { /* next */ }
  }
  throw new Error("Playwright for Node is needed: npm install playwright && npx playwright install chromium");
}

const [base, out, filmFile] = process.argv.slice(2);
const film = JSON.parse(fs.readFileSync(filmFile, "utf-8"));
const { width: W, height: H, scale: SCALE } = film.window;
const QUICK = Boolean(film.quick);

const timeline = { window: film.window, frames: [], mouse: [], clicks: [], captions: [], speeds: [], scenes: [], seen: {} };
const now = () => Date.now() / 1000;
const sleep = (ms) => new Promise((r) => setTimeout(r, QUICK ? Math.min(ms, 60) : ms));

function hookViewer() {
  let V;
  Object.defineProperty(window, "CopilotViewer", {
    configurable: true,
    get() { return V; },
    set(Base) {
      V = class extends Base {
        constructor(...args) { super(...args); window.__viewer = this; }
      };
    },
  });
}

let failPage = null;

async function main() {
  const { chromium } = loadPlaywright();
  fs.mkdirSync(path.join(out, "frames"), { recursive: true });
  const browser = await chromium.launch({
    args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--font-render-hinting=none",
      `--force-device-scale-factor=${SCALE}`, `--window-size=${W},${H}`, "--hide-scrollbars"],
  });
  const context = await browser.newContext({ viewport: null, colorScheme: "light", acceptDownloads: true });
  await context.addInitScript(hookViewer);
  const page = await context.newPage();
  failPage = page;
  page.on("pageerror", (e) => console.error("page error:", e.message));

  const cdp = await context.newCDPSession(page);
  let frameNo = 0;
  const writes = [];
  cdp.on("Page.screencastFrame", (f) => {
    const file = String(frameNo++).padStart(6, "0") + ".jpg";
    timeline.frames.push({ t: f.metadata.timestamp, file });
    writes.push(fs.promises.writeFile(path.join(out, "frames", file), Buffer.from(f.data, "base64")));
    cdp.send("Page.screencastFrameAck", { sessionId: f.sessionId }).catch(() => {});
  });

  // ------------------------------------------------------------------ a person's hands (as in record.js)
  const mouse = { x: W * 0.55, y: H * 0.6 };
  const track = () => timeline.mouse.push({ t: now(), x: mouse.x, y: mouse.y });
  const ease = (u) => (u < 0.5 ? 4 * u * u * u : 1 - Math.pow(-2 * u + 2, 3) / 2);
  const tick = () => new Promise((r) => setTimeout(r, 8));
  const over = async (ms, fn) => {
    if (QUICK || ms <= 0) { await fn(1); return; }
    const t0 = Date.now();
    for (;;) {
      const u = Math.min(1, (Date.now() - t0) / ms);
      await fn(u);
      if (u >= 1) break;
      await tick();
    }
  };
  const moveTo = async (x, y, ms) => {
    const from = { x: mouse.x, y: mouse.y };
    const dist = Math.hypot(x - from.x, y - from.y);
    const bend = Math.min(36, dist * 0.07);
    const nx = dist ? -(y - from.y) / dist : 0;
    const ny = dist ? (x - from.x) / dist : 0;
    await over(ms == null ? Math.min(720, 200 + dist * 0.75) : ms, async (raw) => {
      const u = ease(raw);
      const arc = Math.sin(Math.PI * u) * bend;
      mouse.x = from.x + (x - from.x) * u + nx * arc;
      mouse.y = from.y + (y - from.y) * u + ny * arc;
      await page.mouse.move(mouse.x, mouse.y);
      track();
    });
  };
  const clickAt = async (x, y, opts = {}) => {
    await moveTo(x, y, opts.ms);
    await sleep(110);
    timeline.clicks.push({ t: now(), x, y });
    await page.mouse.down();
    await sleep(70);
    await page.mouse.up();
    track();
    await sleep(opts.after == null ? 300 : opts.after);
  };
  const locate = (target) => (typeof target === "string" ? page.locator(target).first() : target);
  const centre = async (target) => {
    const loc = locate(target);
    await loc.waitFor({ state: "visible", timeout: 30000 });
    await loc.scrollIntoViewIfNeeded().catch(() => {});
    const b = await loc.boundingBox();
    return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
  };
  const click = async (target, opts) => {
    const c = await centre(target);
    await clickAt(c.x, c.y, opts);
  };
  const type = async (text, perChar) => {
    for (const ch of text) {
      await page.keyboard.type(ch);
      if (!QUICK) await new Promise((r) => setTimeout(r, perChar == null ? 22 : perChar));
    }
  };
  const drag = async (from, by, ms) => {
    await moveTo(from.x, from.y);
    await sleep(120);
    await page.mouse.down();
    await over(ms, async (raw) => {
      const u = ease(raw);
      mouse.x = from.x + by.x * u;
      mouse.y = from.y + by.y * u;
      await page.mouse.move(mouse.x, mouse.y);
      track();
    });
    await page.mouse.up();
    await sleep(250);
  };
  const viewerBox = () => page.locator("#viewer canvas").boundingBox();
  const rest = async () => {
    const b = await viewerBox();
    await moveTo(b.x + b.width * 0.16, b.y + b.height * 0.86);
  };

  // ------------------------------------------------------------------ the film's notes
  const caption = (step, text) => timeline.captions.push({ t: now(), step, text });
  const scene = (name) => { timeline.scenes.push({ t: now(), name }); console.log("scene", name); };
  const faster = async (factor, fn) => {
    const t0 = now();
    const result = await fn();
    timeline.speeds.push({ t0, t1: now(), factor });
    return result;
  };
  const busy = () => page.evaluate(() => document.querySelector("#send").disabled);
  const waitTurn = async (limitS) => {
    await page.waitForFunction(() => document.querySelector("#send").disabled, null, { timeout: 15000 }).catch(() => {});
    const until = Date.now() + (limitS || 900) * 1000;
    while (await busy()) {
      if (Date.now() > until) throw new Error("the turn did not finish");
      await new Promise((r) => setTimeout(r, 150));
    }
    await new Promise((r) => setTimeout(r, 1200)); // the 3D view reloads the changed model
  };
  const toEnd = () => page.evaluate(() => { const t = document.querySelector("#transcript"); t.scrollTop = t.scrollHeight; });
  /** The transcript's text from the last user message on: what this turn said. */
  const lastTurn = () => page.evaluate(() => document.querySelector("#transcript").innerText);

  // ------------------------------------------------------------------ the actions
  const ACTIONS = {
    async scene(a) { scene(a.name); },
    async caption(a) { caption(a.step || 0, a.text); },
    async sleep(a) { await sleep(a.ms); },
    async project(a) {
      await click("#new-project");
      await faster(2, async () => {
        await click("#pd-name", { after: 120 });
        await type(a.name, 26);
        await click("#pd-desc", { after: 120 });
        await type(a.description, 12);
      });
      await sleep(250);
      await click("#pd-submit");
      await page.waitForFunction(() => !document.querySelector("#project").hidden);
      await sleep(600);
    },
    /** Type a request, send it, wait for the turn; keep what the transcript said under a.key. */
    async prompt(a) {
      await click("#input");
      await faster(a.typeFactor || 3, () => type(a.text));
      await sleep(400);
      if (a.caption) caption(a.step || 0, a.caption);
      await page.keyboard.press("Enter");
      await rest();
      // the replies stream at a readable pace; the engine's work (meshing, solving) plays much faster, and
      // with a.playIn the whole wait plays in at most that many seconds, however long the engines took
      const t0 = now();
      await waitTurn(a.limit);
      const t1 = now();
      timeline.speeds.push({ t0, t1, factor: Math.max(a.waitFactor || 2, a.playIn ? (t1 - t0) / a.playIn : 0) });
      await toEnd();
      const text = await lastTurn();
      timeline.seen[a.key || "turn"] = text;
      if (a.expect && !text.includes(a.expect)) throw new Error(`the turn did not say ${JSON.stringify(a.expect)}:\n${text.slice(-800)}`);
      if (a.after) caption(a.step || 0, a.after);
      await sleep(a.hold == null ? 1500 : a.hold);
    },
    /** Orbit the 3D view: a drag from near its bottom. */
    async orbit(a) {
      const vb = await viewerBox();
      await drag({ x: vb.x + vb.width * (a.x || 0.5), y: vb.y + vb.height * (a.y || 0.8) }, { x: a.dx || 80, y: a.dy || -10 }, a.ms || 1400);
      if (a.rest !== false) await rest();
    },
    async zoom(a) {
      const vb = await viewerBox();
      await moveTo(vb.x + vb.width * (a.x || 0.5), vb.y + vb.height * (a.y || 0.5));
      for (let i = 0; i < Math.abs(a.steps || 3); i++) {
        await page.mouse.wheel(0, (a.steps || 3) > 0 ? -120 : 120);
        await sleep(90);
      }
      await rest();
      await sleep(300);
    },
    async view(a) { await click(`#viewer-pane button[data-view='${a.name || "iso"}']`, { after: 500 }); },
    async click(a) { await click(a.target, { after: a.after }); },
    async hover(a) {
      const c = await centre(a.target);
      await moveTo(c.x + (a.dx || 0), c.y + (a.dy || 0));
      await sleep(a.ms || 800);
    },
    async press(a) { await page.keyboard.press(a.key); await sleep(a.after || 300); },
    /** Scroll the transcript so a reply's text is in view (the last match of a.text). */
    async reveal(a) {
      await page.evaluate((needle) => {
        const t = document.querySelector("#transcript");
        const all = [...t.querySelectorAll("p, li, td, h1, h2, h3, pre")].filter((n) => n.innerText.includes(needle));
        const n = all[all.length - 1];
        if (n) t.scrollTop = Math.max(0, n.offsetTop - t.offsetTop - 40);
      }, a.text);
      await sleep(a.ms || 800);
    },
    async toend(a) { await toEnd(); await sleep(a.ms || 800); },
    /** Open a file of the project in the preview and look at it. */
    async preview(a) {
      if (await page.locator("#files-expand").isVisible()) await click("#files-expand", { after: 450 });
      timeline.seen[a.key || "files"] = await page.locator("#file-list").innerText();
      const row = page.locator("#file-list li", { hasText: a.file }).first();
      await click(row.locator("button[title='Preview']"), { after: 200 });
      await page.waitForFunction(() => { const i = document.querySelector("#preview-img"); return i && i.complete && i.naturalWidth > 0; }, null, { timeout: 30000 }).catch(() => {});
      const sheet = await page.locator(".preview-body").boundingBox();
      await moveTo(sheet.x + sheet.width * 0.6, sheet.y + sheet.height * 0.55);
      await sleep(a.ms || 2600);
      if (a.scroll) {
        const more = await page.evaluate(() => { const b = document.querySelector(".preview-body"); return b.scrollHeight - b.clientHeight; });
        await over(1100, async (u) => { await page.evaluate((y) => { document.querySelector(".preview-body").scrollTop = y; }, more * ease(u)); });
        await sleep(1600);
      }
      await click("#preview-close", { after: 350 });
      if (await page.locator("#files-collapse").isVisible()) await click("#files-collapse", { after: 450 });
    },
    /** Show the files panel and point at the list. */
    async files(a) {
      if (await page.locator("#files-expand").isVisible()) await click("#files-expand", { after: 450 });
      timeline.seen[a.key || "files"] = await page.locator("#file-list").innerText();
      const c = await centre("#file-list");
      await moveTo(c.x, c.y);
      await sleep(a.ms || 2200);
    },
    /** Let the dynamics timeline play: the chart shown, slowed down (a.speed), looping if asked. */
    async timeline(a) {
      const bar = page.locator("#sim-dock .sim-bar").first();
      await bar.waitFor({ state: "visible", timeout: 30000 });
      const pressed = async (sel) => (await page.locator(sel).getAttribute("aria-pressed")) === "true";
      if (a.chart && !(await pressed("#sim-chart-btn"))) await click("#sim-chart-btn", { after: 500 });
      if (a.chart === false && (await pressed("#sim-chart-btn"))) await click("#sim-chart-btn", { after: 500 });
      if (a.speed) {
        const c = await centre("#sim-speed"); // a native select's list is not in the screencast: point, then choose
        await moveTo(c.x, c.y);
        timeline.clicks.push({ t: now(), x: c.x, y: c.y });
        await page.selectOption("#sim-speed", String(a.speed));
        await sleep(400);
      }
      if (a.loop && !(await pressed("#sim-loop"))) await click("#sim-loop", { after: 300 });
      await click("#sim-play", { after: 200 });
      await rest();
      await sleep(a.ms || 5000);
    },
    /** Show the Simulations list in the sidebar and point at it. */
    async studies(a) {
      const s = page.locator("#studies");
      await s.waitFor({ state: "visible", timeout: 30000 });
      await s.scrollIntoViewIfNeeded();
      const c = await centre("#studies-body");
      await moveTo(c.x + 30, c.y);
      timeline.seen[a.key || "studies"] = await s.innerText();
      await sleep(a.ms || 2200);
    },
    /** Pick an environment from the 3D view's menu. */
    async environment(a) {
      await click("#env-btn", { after: 500 });
      await click(page.locator("#env-menu [role=menuitem], #env-menu button", { hasText: a.name }).first(), { after: 900 });
      await rest();
    },
    async section(a) {
      await click("#section-btn", { after: 600 });
      if (a.off) return;
      const slider = await page.locator(".section-panel .vp-range").boundingBox();
      if (slider) {
        const sy = slider.y + slider.height / 2;
        await drag({ x: slider.x + slider.width * 0.5, y: sy }, { x: slider.width * (a.by || -0.15), y: 0 }, 900);
      }
      await rest();
    },
    async screenshot(a) { await page.screenshot({ path: path.join(out, a.name + ".png") }); },
  };

  await page.goto(base);
  await page.waitForSelector("#new-project");
  await page.evaluate(() => document.querySelector("#cost-bar").style.setProperty("display", "none", "important"));
  await page.mouse.move(mouse.x, mouse.y);
  await page.waitForTimeout(800);
  await cdp.send("Page.startScreencast", { format: "jpeg", quality: 93, everyNthFrame: 1 });
  track();

  for (const a of film.actions) {
    const fn = ACTIONS[a.do];
    if (!fn) throw new Error("unknown action " + a.do);
    if (!a.optional) {
      await fn(a);
      continue;
    }
    try { // a live take can't know beforehand that there is, say, a file to open
      await fn(a);
    } catch (e) {
      console.log("skipped", a.do + ":", String(e.message).split("\n")[0]);
      await page.keyboard.press("Escape");
    }
  }
  await sleep(900);
  scene("end");
  track();
  await sleep(300);

  await cdp.send("Page.stopScreencast");
  await Promise.all(writes);
  timeline.end = now();
  fs.writeFileSync(path.join(out, "timeline.json"), JSON.stringify(timeline));
  await browser.close();
}

main().catch(async (err) => {
  console.error(err);
  fs.writeFileSync(path.join(out, "timeline.json"), JSON.stringify(timeline));
  if (failPage) await failPage.screenshot({ path: path.join(out, "failure.png") }).catch(() => {});
  process.exit(1);
});
