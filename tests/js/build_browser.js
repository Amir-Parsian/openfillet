// Builds by hand in the web app with Chromium (Playwright for node) and prints what it saw as JSON.
//
//   node tests/js/build_browser.js <base url> <project id> <folder for screenshots> [light|dark] [scale] [build|more]
//
// "build" starts from an empty project, "more" from a Body named Body that is a 40 x 40 x 10 box.
//
// Used by tests/freecad/test_build_web_freecad.py against a real FreeCAD; the Python test makes the
// assertions. When Chromium cannot start, it prints {"skip": reason}.
"use strict";

const path = require("node:path");

async function main() {
  const [base, pid, out, scheme = "light", scale = "1", scenario = "build"] = process.argv.slice(2);
  let browser;
  try {
    const { chromium } = require("playwright");
    browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader", "--use-angle=swiftshader", "--no-proxy-server"] });
  } catch (err) {
    console.log(JSON.stringify({ skip: `Chromium did not start: ${err.message.split("\n")[0]}` }));
    return;
  }
  const r = { errors: [] };
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: scheme, deviceScaleFactor: Number(scale) });
  const page = await ctx.newPage();
  page.setDefaultTimeout(8000); // (a command that is not offered fails the run soon)
  page.on("pageerror", (e) => r.errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error" && !/422/.test(m.text())) r.errors.push(`console: ${m.text()}`); });
  page.on("dialog", (d) => d.accept());
  try {
    await page.goto(`${base}/#/p/${pid}`);
    await page.waitForSelector('[data-command="add_box"]');
    await page.waitForTimeout(500);
    const tools = helpers(page);
    await (scenario === "more" ? more : build)(page, r, (name) => page.screenshot({ path: path.join(out, `${name}.png`) }), tools);
  } catch (err) {
    r.errors.push(`script: ${err.stack || err}`);
    await page.screenshot({ path: path.join(out, "failed.png") });
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(r));
}

/** What both scenarios do with the page. */
function helpers(page) {
  const view = (fn, arg) => page.evaluate(`(${fn})(document.querySelector("#viewer").copilotViewer, ${JSON.stringify(arg === undefined ? null : arg)})`);
  const cmd = (id) => page.locator(`[data-command="${id}"]`);
  const field = (name) => page.locator(`.ribbon-pop [data-field="${name}"]`).locator("input, select").first();
  const submit = () => page.locator(".ribbon-pop button[type=submit]").click();
  const objects = () => view((v) => v.objects.map((o) => ({ name: o.name, label: o.label })));
  const seen = () => view((v) => v.preview && { objects: v.preview.objects.map((o) => o.name), hidden: [...v.preview.hidden],
    box: v.preview.box, posed: v.poses ? [...v.poses.keys()] : [] });
  const preview = async () => { await page.waitForFunction(() => document.querySelector("#viewer").copilotViewer.preview); return seen(); };
  const settled = async () => {
    await page.waitForFunction(() => !document.querySelector(".ribbon-pop") && !document.querySelector("#viewer").copilotViewer.preview,
      null, { timeout: 20000 });
    await page.waitForTimeout(350);
  };
  const versions = () => page.evaluate(async () => {
    const pid = location.hash.split("/").pop();
    const res = await (await fetch(`/api/projects/${pid}/history`)).json();
    return (res.versions || res.entries || []).length;
  });
  /** Click the face of an object that looks a way (and is furthest that way), where it is not covered. */
  const face = async (name, normal, mods = []) => {
    const p = await view((v, [n, want]) => {
      const o = v.objects.find((x) => x.name === n);
      let best = null;
      for (let f = 1; f <= o.faces; f++) {
        const i = v.faceInfo(n, `Face${f}`);
        if (!i || (want !== "round" && (!i.planar || i.normal[0] * want[0] + i.normal[1] * want[1] + i.normal[2] * want[2] < 0.99))) continue;
        if (want === "round" && i.planar) continue;
        const d = want === "round" ? i.area : i.center[0] * want[0] + i.center[1] * want[1] + i.center[2] * want[2];
        if (!best || d > best.d) best = { d, f, i };
      }
      const t0 = o.faceTris[best.f - 1];
      const t1 = o.faceTris[best.f];
      const at = (k) => [0, 1, 2].map((c) => o.positions[o.indices[k] * 3 + c]);
      const rect = v.canvas.getBoundingClientRect();
      const spots = [best.i.center];
      for (let t = t0; t < t1; t++) for (const w of [[1, 1, 1], [4, 1, 1], [1, 4, 1], [1, 1, 4]]) {
        const s = w[0] + w[1] + w[2];
        spots.push([0, 1, 2].map((c) => (at(t * 3)[c] * w[0] + at(t * 3 + 1)[c] * w[1] + at(t * 3 + 2)[c] * w[2]) / s));
      }
      for (const s of spots) {
        const q = v.project(s);
        const hit = v.pickTable[v.pickAt(q[0], q[1])];
        if (hit && hit.obj === o && hit.kind === "face" && hit.index === best.f - 1
          && document.elementFromPoint(rect.left + q[0], rect.top + q[1]) === v.canvas) return [rect.left + q[0], rect.top + q[1]];
      }
      return null;
    }, [name, normal]);
    if (!p) throw new Error(`no free spot on the ${normal} face of ${name}`);
    for (const m of mods) await page.keyboard.down(m);
    await page.mouse.click(...p);
    for (const m of mods) await page.keyboard.up(m);
    await page.waitForTimeout(120);
  };
  const clear = async () => { await view((v) => v.clearSelection()); await page.waitForTimeout(80); };
  return { view, cmd, field, submit, objects, seen, preview, settled, versions, face, clear };
}

const UP = [0, 0, 1];

/** The other shapes, cuts and mates: a Body, sphere and tube, cut and common, mirror, circular pattern, the other joints. */
async function more(page, r, shot, { view, cmd, field, submit, objects, seen, settled, versions, face, clear }) {
  const names = async () => (await objects()).map((o) => o.name);
  const says = () => page.locator(".rp-live").textContent();
  const fit = async () => { await view((v) => v.fit()); await page.waitForTimeout(500); };
  const waitPreview = () => page.waitForTimeout(700);
  const bounds = (n) => view((v, name) => {
    const o = (v.preview && v.preview.objects.find((x) => x.name === name)) || v.objects.find((x) => x.name === name);
    const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
    for (let i = 0; i < o.positions.length; i++) { b[i % 3] = Math.min(b[i % 3], o.positions[i]); b[3 + i % 3] = Math.max(b[3 + i % 3], o.positions[i]); }
    return b;
  }, n);
  /** Add a shape at a position; its name. */
  const add = async (kind, sizes, at) => {
    const before = await names();
    await clear();
    await cmd(`add_${kind}`).click();
    for (const [k, v] of Object.entries(sizes)) await field(k).fill(String(v));
    for (let i = 0; i < 3; i++) await page.locator(`.ribbon-pop [data-axis="${i}"]`).fill(String(at[i]));
    await submit();
    await settled();
    return (await names()).find((n) => !before.includes(n));
  };

  // ---- a cut in a Body, on its picked face
  await fit();
  await face("Body", UP);
  await cmd("add_cylinder").click();
  await field("radius").fill("5");
  await field("height").fill("4");
  await field("target").selectOption("cut");
  await waitPreview();
  r.bodyPreview = await seen();
  await shot("21-cut-in-a-body");
  await submit();
  await settled();
  r.bodyFaces = await view((v) => v.objects.map((o) => [o.name, o.faces]));

  // ---- cut and common of a box and a sphere, each undone again
  const box = await add("box", { length: 30, width: 30, height: 20 }, [60, 0, 0]);
  const ball = await add("sphere", { radius: 12 }, [75, 15, 20]);
  await fit();
  r.booleans = {};
  for (const id of ["cut", "common"]) {
    const before = await versions();
    await clear();
    await face(box, [1, 0, 0]);
    await face(ball, "round", ["Shift"]);
    await cmd(id).click();
    await waitPreview();
    if (id === "cut") await shot("22-cut");
    await submit();
    await settled();
    const made = (await names()).find((n) => !["Body", box, ball].includes(n));
    r.booleans[id] = { box: await bounds(made), versions: (await versions()) - before };
    await page.locator("#undo").click();
    await page.waitForFunction((n) => document.querySelector("#viewer").copilotViewer.objects.some((o) => o.name === n), box);
    await page.waitForTimeout(300);
  }
  r.undone = (await names()).sort();

  // ---- mirrored across its own face; a tube around an axis
  await clear();
  await face(box, [1, 0, 0]);
  await cmd("mirror").click();
  await waitPreview();
  r.mirror = await view((v) => v.preview.box);
  await shot("23-mirror");
  await page.keyboard.press("Escape");
  await clear();
  const tube = await add("tube", { radius: 6, inner_radius: 2, height: 15 }, [0, -40, 0]);
  await fit();
  await face(tube, "round");
  await cmd("pattern").click();
  await field("kind").selectOption("circular");
  await field("count").fill("4");
  await waitPreview();
  r.circular = await view((v) => v.preview.box);
  await shot("24-around-an-axis");
  await page.keyboard.press("Escape");

  // ---- an assembly of the box and the tube: every other kind of joint, previewed on two flat faces
  await clear();
  await face(box, UP);
  await face(tube, "round", ["Shift"]);
  await cmd("assembly_new").click();
  await page.waitForSelector('[data-command="mate"]');
  await settled();
  const [a, b] = await page.evaluate(() => window.CopilotBuild.state().assemblies[0].parts);
  await clear();
  await cmd("mate").click();
  await page.waitForTimeout(150);
  await face(a, UP);
  await face(b, UP);
  r.mates = {};
  for (const type of ["fixed", "slider", "ball", "distance"]) {
    await field("type").selectOption(type);
    if (type === "distance") await field("distance").fill("60");
    await waitPreview();
    const error = await page.locator(".rp-live.error").count();
    r.mates[type] = { says: await says(), error, posed: (await seen())?.posed };
    await shot(`25-mate-${type}`);
  }
  await submit();
  await settled();
  const state = () => page.evaluate(() => { const x = window.CopilotBuild.state().assemblies[0];
    return { parts: x.parts.length, grounded: x.grounded, joints: x.joints.map((j) => ({ name: j.name, type: j.type, offset: j.offset, suppressed: j.suppressed })) }; });
  r.distance = (await state()).joints;

  // ---- suppress it, and the part can be dragged; ground it; repeat it; put another part in
  await clear();
  await view((v, n) => v.selectObject(n, n, false), r.distance[0].name);
  await cmd("joint_suppress").click();
  await page.waitForTimeout(1200);
  r.suppressed = (await state()).joints;
  await clear();
  await fit();
  await face(b, "round");
  await cmd("place").click();
  await page.waitForSelector(".mt-form:not([hidden])");
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  r.escaped = await page.locator(".move-panel").count();
  await clear();
  await face(b, "round");
  await cmd("ground").click();
  await page.waitForTimeout(1200);
  r.grounded = (await state()).grounded;
  await face(b, "round");
  await cmd("pattern").click();
  await field("kind").selectOption("linear");
  await field("count").fill("3");
  await waitPreview();
  await shot("26-pattern-of-a-part");
  await submit();
  await settled();
  await page.waitForTimeout(500);
  r.patterned = (await state()).parts;
  await clear();
  await view((v) => v.selectObject("Body", "Body", false));
  await cmd("assembly_add").click();
  await page.waitForTimeout(1200);
  r.added = (await state()).parts;
  r.assembly = [a, b];
}

/** An empty project to a small mechanism. */
async function build(page, r, shot, { view, cmd, field, submit, objects, seen, preview, settled, versions, face, clear }) {

  // ---- a box in an empty project, with a unit
  r.versions0 = await versions();
  await cmd("add_box").click();
  await field("length").fill("2 in");
  await field("width").fill("40");
  await field("height").fill("10");
  await page.waitForFunction(() => { const p = document.querySelector("#viewer").copilotViewer.preview; return p && p.box && Math.abs(p.box.max[0] - 50.8) < 1e-3; });
  r.boxPreview = await seen();
  await shot("1-box-in-empty-project");
  r.versionsPreviewed = await versions();
  await submit();
  await settled();
  r.versionsBox = await versions();
  r.box = await view((v) => v.modelBounds);

  // ---- a cylinder: sizes typed first, then the face is picked; the typed sizes stay
  await cmd("add_cylinder").click();
  await field("radius").fill("6");
  await field("height").fill("25");
  await face("Box", UP);
  r.kept = [await field("radius").inputValue(), await field("height").inputValue(), await field("place").inputValue()];
  await page.locator(".ribbon-pop button", { hasText: "Face centre" }).click();
  await page.waitForFunction(() => { const p = document.querySelector("#viewer").copilotViewer.preview; return p && p.box && p.box.max[2] > 34.9 && Math.abs(p.box.max[0] - 31.4) < 0.1; });
  await shot("2-cylinder-on-a-face");
  await submit();
  await settled();
  r.cylinderTop = await view((v) => v.modelBounds.max);

  // ---- a wrong size is said, and nothing is made
  await clear();
  await cmd("add_tube").click();
  await field("inner_radius").fill("30");
  await page.waitForSelector(".rp-live:not([hidden])");
  r.tubeSays = await page.locator(".rp-live").textContent();
  await page.keyboard.press("Escape");
  await page.waitForTimeout(100);

  // ---- join them
  await face("Box", UP);
  await face("Cylinder", UP, ["Shift"]);
  await cmd("join").click();
  r.joinPreview = await preview();
  await shot("3-join");
  await submit();
  await settled();
  r.afterJoin = await objects();

  // ---- a second part, moved with an arrow and with numbers
  await clear();
  await cmd("add_cylinder").click();
  await field("radius").fill("8");
  await field("height").fill("30");
  await page.locator('.ribbon-pop [data-axis="0"]').fill("90");
  await preview();
  await submit();
  await settled();
  const pin = (await objects()).find((o) => o.name !== r.afterJoin[0].name).name;
  await view((v) => v.fit());
  await page.waitForTimeout(600);
  await face(pin, UP);
  await cmd("place").click();
  await page.waitForSelector(".mt-form:not([hidden])");
  await page.waitForTimeout(150);
  const arrow = await view((v) => {
    const t = v.interaction;
    const h = t.list.find((x) => x.kind === "move" && x.axis === 0);
    const rect = v.canvas.getBoundingClientRect();
    return h.screen.map((p) => [p[0] + rect.left, p[1] + rect.top]);
  });
  const mid = [(arrow[0][0] + arrow[1][0]) / 2, (arrow[0][1] + arrow[1][1]) / 2];
  const along = [(arrow[1][0] - arrow[0][0]) / 79, (arrow[1][1] - arrow[0][1]) / 79];
  await page.mouse.move(...mid);
  await page.mouse.down();
  for (let i = 1; i <= 8; i++) await page.mouse.move(mid[0] + along[0] * i * 8, mid[1] + along[1] * i * 8);
  r.dragged = await page.locator(".mt-x.vp-number").first().inputValue();
  await shot("4-dragging-an-arrow");
  await page.mouse.up();
  // a ring: a quarter of the way round the Z axis, where the view looks at it at a slant
  const ring = await view((v) => {
    const t = v.interaction;
    const h = t.list.find((x) => x.kind === "turn" && x.axis === 2);
    const rect = v.canvas.getBoundingClientRect();
    return h.screen.map((p) => [p[0] + rect.left, p[1] + rect.top]);
  });
  const start = ring.findIndex((p, i) => i < 48 && Math.min(...ring.filter((_, k) => k !== i && Math.abs(k - i) > 8 && Math.abs(k - i) < 56)
    .map((q) => Math.hypot(q[0] - p[0], q[1] - p[1]))) > 20 && i > 2);
  await page.mouse.move(...ring[start]);
  await page.waitForTimeout(60);
  r.ringHot = await view((v) => v.interaction.hot && [v.interaction.hot.kind, v.interaction.hot.axis]);
  await page.mouse.down();
  for (let i = 1; i <= 8; i++) await page.mouse.move(...ring[start + i * 2]);
  await page.mouse.up();
  r.ringTurn = await page.locator('.mt-row input[aria-label="Turn Z (°)"]').inputValue();
  await page.locator('.mt-row input[aria-label="Turn Z (°)"]').fill("0");
  const turn = page.locator('.mt-row input[aria-label="Turn Y (°)"]');
  await turn.fill("90");
  await page.locator('.mt-row input[aria-label="Move Z (mm)"]').fill("1 in");
  await page.waitForTimeout(600);
  await shot("5-typed-move");
  const before = await versions();
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => !document.querySelector(".move-panel"));
  await settled();
  r.moveVersions = (await versions()) - before;
  r.pinBox = await view((v, n) => {
    const p = v.objects.find((o) => o.name === n).positions;
    const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
    for (let i = 0; i < p.length; i++) { b[i % 3] = Math.min(b[i % 3], p[i]); b[3 + i % 3] = Math.max(b[3 + i % 3], p[i]); }
    return b;
  }, pin);

  // ---- an assembly of the two, and a mate of two round faces
  await clear();
  await view((v) => v.fit());
  await page.waitForTimeout(600);
  const plate = r.afterJoin[0].name;
  await face(plate, UP);
  await face(pin, "round", ["Shift"]);
  await cmd("assembly_new").click();
  await page.waitForSelector('[data-command="mate"]');
  await settled();
  const parts = (await objects()).map((o) => o.name);
  r.parts = parts;
  const [a, b] = parts;
  await clear();
  await cmd("mate").click();
  await page.waitForTimeout(150);
  r.mateSays = await page.locator(".rp-live").textContent();
  await field("type").selectOption("cylindrical");
  await face(a, "round");
  r.mateSaysOne = await page.locator(".rp-live").textContent();
  await face(b, "round");
  r.matePreview = await preview();
  await page.waitForTimeout(400);
  r.mateSubtitle = await page.locator(".rp-sub").first().textContent();
  await shot("6-mate");
  await page.locator(".ribbon-pop button", { hasText: "Flip" }).click();
  r.flippedTo = await field("facing").inputValue();
  await field("limited").check();
  await field("min_length").fill("0");
  await field("max_length").fill("40");
  await page.waitForTimeout(700);
  r.limitsSay = await page.locator(".rp-live").textContent();
  await shot("7-mate-with-limits");
  const beforeMate = await versions();
  await submit();
  await settled();
  r.mateVersions = (await versions()) - beforeMate;

  // ---- what holds a part; the joint in the view; edit and delete it
  await clear();
  await face(b, "round");
  await cmd("place").click();
  await page.waitForSelector(".mt-blocked:not([hidden])");
  r.blocked = await page.locator(".mt-blocked").innerText();
  await shot("8-held-by-a-joint");
  await page.locator(".mt-blocked button").first().click();
  await page.waitForSelector(".ribbon-pop");
  r.editing = { type: await field("type").inputValue(), max: await field("max_length").inputValue() };
  // other references for the same joint: a flat side and the cylinder
  const joint = () => page.evaluate(() => window.CopilotBuild.state().assemblies[0].joints[0]);
  const old = await joint();
  await face(a, [1, 0, 0]);
  r.repickSays = await page.locator(".rp-live").textContent();
  await face(b, "round");
  await page.waitForTimeout(500);
  r.repickDone = await page.locator(".rp-live").textContent();
  await field("type").selectOption("revolute");
  await field("offset").fill("5");
  await page.waitForTimeout(600);
  await shot("9-edit-the-joint");
  await submit();
  await settled();
  const now = await joint();
  r.repicked = [old.a !== now.a, old.b === now.b, now.type, now.offset];
  await clear();
  await page.waitForTimeout(200);
  await page.locator(".joint-mark:visible").first().click();
  await page.waitForSelector('[data-command="joint_edit"]');
  r.jointGroups = await page.locator(".rgroup").evaluateAll((l) => l.map((g) => g.getAttribute("aria-label")));
  await shot("10-a-selected-joint");
  await cmd("delete").click();
  await page.waitForFunction(() => !document.querySelector(".joint-mark"));
  await settled();

  r.left = (await objects()).map((o) => o.name);

  // ---- a pattern of a loose part, one version that Undo takes back; then the palette
  await clear();
  await cmd("add_cone").click();
  await page.locator('.ribbon-pop [data-axis="1"]').fill("-60");
  await preview();
  await submit();
  await settled();
  const cone = (await objects()).find((o) => !r.left.includes(o.name)).name;
  await view((v) => v.fit());
  await page.waitForTimeout(600);
  await face(cone, "round");
  await cmd("pattern").click();
  await field("kind").selectOption("grid");
  await field("count").fill("3");
  await page.waitForTimeout(700);
  r.patternPreview = await seen();
  await shot("11-pattern");
  const beforePattern = await versions();
  await submit();
  await settled();
  r.patternVersions = (await versions()) - beforePattern;
  const coneNames = (await objects()).map((o) => o.name);
  await page.locator("#undo").click();
  await page.waitForFunction((n) => JSON.stringify(document.querySelector("#viewer").copilotViewer.objects.map((o) => o.name)) !== n,
    JSON.stringify(coneNames));
  r.undone = (await objects()).map((o) => o.name).sort();
  r.beforePattern = [...r.left, cone].sort();

  await clear();
  await page.keyboard.press("Control+k");
  await page.waitForTimeout(200);
  await page.keyboard.type("add a sphere");
  await page.waitForTimeout(250);
  await shot("12-palette");
  await page.keyboard.press("Enter");
  r.fromPalette = await page.locator(".ribbon-pop .rp-head strong").textContent();
  await page.keyboard.press("Escape");
}

main();
