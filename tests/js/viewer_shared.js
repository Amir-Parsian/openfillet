// The 3D view with parts that share their triangles (PlacedObject) must look and pick like the same parts
// with triangles of their own. Run by tests/test_shared_parts.py:
//   node tests/js/viewer_shared.js <base url> <project id> <JSON: {own, shared, moved, settings}>
"use strict";
const fs = require("fs");
const { chromium } = require("playwright");

async function main() {
  const [base, pid, file] = process.argv.slice(2);
  let browser;
  try {
    browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader", "--use-angle=swiftshader", "--no-proxy-server"] });
  } catch (err) {
    console.log(JSON.stringify({ skip: `Chromium did not start: ${err.message.split("\n")[0]}` }));
    return;
  }
  const page = await (await browser.newContext({ viewport: { width: 1000, height: 700 } })).newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(`${base}/#/p/${pid}`);
  await page.waitForFunction(() => {
    const v = document.querySelector("#viewer").copilotViewer;
    return v && v.objects.length > 0 && v.camera;
  });
  await page.waitForTimeout(300);
  const r = await page.evaluate(async (data) => {
    const v = document.querySelector("#viewer").copilotViewer;
    const look = () => { // the picture and what is picked all over it
      v.hover = 0;
      v.renderNow();
      const gl = v.gl;
      const px = new Uint8Array(gl.drawingBufferWidth * gl.drawingBufferHeight * 4);
      gl.readPixels(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight, gl.RGBA, gl.UNSIGNED_BYTE, px);
      v.pickDirty = true;
      const picks = [];
      for (let y = 10; y < v.canvas.clientHeight; y += 12) {
        for (let x = 10; x < v.canvas.clientWidth; x += 12) {
          const hit = v.pickTable[v.pickAt(x, y)];
          picks.push(hit ? `${hit.obj.name}:${hit.kind}${hit.index}` : "");
        }
      }
      return { px, picks };
    };
    const compare = (a, b) => {
      let off = 0;
      for (let i = 0; i < a.px.length; i++) if (Math.abs(a.px[i] - b.px[i]) > 12) off++;
      const n = a.picks.filter((p, i) => p !== b.picks[i]).length;
      return { off: off / a.px.length, picks: n, hits: a.picks.filter(Boolean).length, objects: new Set(a.picks.map((p) => p.split(":")[0])).size };
    };
    const show = (payload) => { v.setPoses(null); v.load(payload, { keepCamera: false }); v.flash.clear(); };
    const views = {
      plain: () => {},
      cut: () => v.setSection({ on: true, mode: "z", offset: 5 }),
      posed: () => {
        v.setSection({ on: false });
        v.setPoses(new Map([["bolt1", new Float32Array([0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 30, 5, 12, 1])]]),
          { min: [-60, -60, -60], max: [120, 120, 120] });
      },
    };
    const out = { views: {} };
    for (const [name, set] of Object.entries(views)) {
      show(data.own);
      set();
      const own = look();
      const camera = JSON.stringify(v.camera, (k, x) => (typeof x === "number" ? Math.round(x * 1e3) / 1e3 : x));
      show(data.shared);
      set();
      out.views[name] = compare(own, look());
      out.views[name].camera = camera === JSON.stringify(v.camera, (k, x) => (typeof x === "number" ? Math.round(x * 1e3) / 1e3 : x));
    }
    show(data.shared);
    out.geometries = v.geometries.size;
    out.buffers = new Set(v.objects.map((o) => o.gl.pos)).size;
    out.face = v.faceInfo("bolt2", "Face2"); // in the model's coordinates
    // an update leaves out what the page has, and drops what is not shown any more
    const kept = v.objects.find((o) => o.name === "bolt2").geometry;
    show(data.moved);
    out.sent = Object.keys(data.moved.geometries).length;
    out.same = v.objects.find((o) => o.name === "bolt2").geometry === kept;
    out.after = { geometries: v.geometries.size, objects: v.objects.length };
    const before = look();
    const lose = v.gl.getExtension("WEBGL_lose_context");
    lose.loseContext();
    await new Promise((ok) => setTimeout(ok, 100));
    lose.restoreContext();
    await new Promise((ok) => setTimeout(ok, 300));
    out.restored = compare(before, look());
    out.glError = v.gl.getError();
    let missing = "";
    v.geometries = new Map();
    try { v.load(data.moved); } catch (err) { missing = err.message; }
    out.missing = missing;
    return out;
  }, JSON.parse(fs.readFileSync(file, "utf8")));
  r.errors = errors;
  await browser.close();
  console.log(JSON.stringify(r));
}

main().catch((e) => { console.error(e); process.exit(1); });
