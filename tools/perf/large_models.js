// The browser's part of large_models.py: opens a project in Chromium and prints timings as JSON.
//   node tools/perf/large_models.js <base url> <project id> <set_property arguments as JSON>
"use strict";

const { chromium } = require("playwright");

async function main() {
  const [base, pid, edit] = process.argv.slice(2);
  const browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader", "--use-angle=swiftshader",
    "--no-proxy-server", "--enable-precise-memory-info"] });
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  const r = { errors: [] };
  page.on("pageerror", (e) => r.errors.push(e.message));
  const t0 = Date.now();
  await page.goto(`${base}/#/p/${pid}`);
  await page.waitForFunction(() => {
    const v = document.querySelector("#viewer").copilotViewer;
    return v && v.objects.length > 0 && v.camera && v.lastMatrices;
  }, null, { timeout: 120000, polling: 20 });
  r.shown_ms = Date.now() - t0;
  await page.waitForTimeout(1000);
  Object.assign(r, await page.evaluate(async () => {
    const v = document.querySelector("#viewer").copilotViewer;
    const px = new Uint8Array(4);
    const gl = v.gl;
    const finish = () => gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px); // wait for the picture
    let calls = 0;
    const draw = gl.drawElements.bind(gl);
    gl.drawElements = (...a) => { calls++; draw(...a); };
    v.renderNow(); finish();
    const out = { draw_calls: calls };
    gl.drawElements = draw;
    const time = (n, fn) => { const a = performance.now(); for (let i = 0; i < n; i++) fn(); return (performance.now() - a) / n; };
    out.frame_ms = time(8, () => { v.orbit(4, 1); v.renderNow(); finish(); });
    out.frame_cpu_ms = time(8, () => { v.orbit(4, 1); v.renderNow(); });
    finish();
    out.pick_ms = time(4, () => { v.pickDirty = true; v.pickAt(600, 400); });
    out.load_ms = time(2, () => { v.load(v.data, { keepCamera: true }); v.renderNow(); finish(); });
    out.heap_mb = performance.memory ? performance.memory.usedJSHeapSize / 1e6 : null;
    out.tree_rows = document.querySelectorAll("[role=treeitem]").length;
    return out;
  }));
  // what the page has, for the edit (app.js keeps it to itself)
  await page.evaluate(async (url) => {
    window.perfTag = (await fetch(url, { cache: "no-store" })).headers.get("ETag");
  }, `/api/projects/${pid}/mesh`);
  // an edit as the page makes it, until the 3D view shows it
  r.edit_shown_ms = await page.evaluate(async ([url, args]) => {
    const v = document.querySelector("#viewer").copilotViewer;
    const keys = () => v.objects.map((o) => o.key).join();
    const before = keys();
    const t = performance.now();
    const ping = { longest: 0, on: true };
    const ask = async () => { // is the server still there meanwhile?
      while (ping.on) {
        const a = performance.now();
        await fetch("/api/projects", { cache: "no-store" });
        ping.longest = Math.max(ping.longest, performance.now() - a);
        await new Promise((ok) => setTimeout(ok, 10));
      }
    };
    const asking = ask();
    const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-OpenFillet": "1" },
      body: JSON.stringify({ tool: "set_property", args }) });
    if (!res.ok) throw new Error(await res.text());
    const tag = encodeURIComponent(window.perfTag || "");
    const mesh = await fetch(`${url.replace("command", "mesh")}?base=${tag}`, { cache: "no-store" }); // as app.js does
    v.load(await mesh.json(), { highlightChanges: true });
    v.renderNow();
    if (keys() === before) throw new Error("the edit did not show");
    const took = performance.now() - t;
    ping.on = false;
    await asking;
    window.perfPing = ping.longest;
    return took;
  }, [`/api/projects/${pid}/command`, JSON.parse(edit)]);
  r.server_silent_ms = await page.evaluate(() => window.perfPing);
  await browser.close();
  console.log(JSON.stringify(r));
}

main().catch((e) => { console.error(e); process.exit(1); });
