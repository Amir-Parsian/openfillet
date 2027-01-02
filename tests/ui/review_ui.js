// A design review in a browser: comment on a face, compare, send a file, comment in that file without a
// server (from file://), send the reply back and merge it, approve. Run by tests/test_review_ui.py:
//   node review_ui.js BASE PROJECT SHOTS PART
// Prints one JSON line with what was seen. The project has two versions; PART changed between them.
"use strict";

const path = require("path");
const { pathToFileURL } = require("url");
const { chromium } = require("playwright");

const [base, pid, shots, part] = process.argv.slice(2);
const seen = { errors: [], requests: [] };

(async () => {
  const browser = await chromium.launch({ args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 860 }, deviceScaleFactor: Number(process.env.SCALE || 1), acceptDownloads: true });
  context.setDefaultTimeout(12000);
  const page = await context.newPage();
  const shot = (p, name) => p.screenshot({ path: path.join(shots, `${name}.png`) });
  const watch = (p, who) => {
    p.on("pageerror", (e) => seen.errors.push(`${who}: ${e.message}`));
    p.on("console", (m) => { if (m.type() === "error") seen.errors.push(`${who}: ${m.text()}`); });
  };
  const texts = (p, sel) => p.$$eval(sel, (nodes) => nodes.map((n) => n.textContent));
  /** Click the middle of a face of an object in the review's 3D view, as a person would. */
  const clickOn = async (p, name, face) => {
    const at = await p.evaluate(([n, f]) => {
      const v = document.querySelector(".rv-viewer").copilotViewer;
      const o = v.objects.find((x) => x.name === n || x.name.startsWith(`${n}\u001f`));
      const t = o.indices.subarray(o.faceTris[f - 1] * 3, o.faceTris[f - 1] * 3 + 3);
      const c = [0, 1, 2].map((k) => (o.positions[t[0] * 3 + k] + o.positions[t[1] * 3 + k] + o.positions[t[2] * 3 + k]) / 3);
      const box = v.canvas.getBoundingClientRect();
      const s = v.project(c);
      return [box.left + s[0], box.top + s[1]];
    }, [name, face]);
    await p.mouse.move(...at);
    await p.mouse.click(...at);
  };
  const settled = (p) => p.waitForFunction(() => {
    const v = document.querySelector(".rv-viewer");
    return v && v.copilotViewer && v.copilotViewer.objects.length > 0;
  });

  try {
    watch(page, "app");
    page.on("dialog", (d) => d.accept());
    await page.goto(`${base}/#/p/${pid}`);
    await page.click("#review-open");
    await settled(page);
    await page.waitForTimeout(700);
    await clickOn(page, part, Number(process.env.FACE || 6));
    await page.waitForFunction(() => document.querySelector(".rv-where").textContent.includes("Face"));
    seen.pinnedTo = (await texts(page, ".rv-where"))[0];
    await page.fill(".rv-new textarea", "Is this thick enough?\n<img src=x onerror=alert(1)>");
    await page.fill(".rv-new .rv-name input", "Ada");
    await page.click(".rv-new button[type=submit]");
    await page.waitForSelector(".rv-thread");
    await page.waitForTimeout(500);
    seen.pins = await page.$$eval(".rv-pin", (n) => n.map((x) => ({ n: x.dataset.n, hidden: x.hidden })));
    seen.injected = await page.$$eval(".rv img", (n) => n.length);
    await shot(page, "review-comment");

    // compare with the version before
    const before = await page.$eval("select[aria-label='Compare with']", (s) => s.options[1].value);
    await page.selectOption("select[aria-label='Compare with']", before);
    await page.waitForSelector(".rv-change");
    await page.waitForTimeout(600);
    seen.changes = await texts(page, ".rv-change summary");
    await shot(page, "review-both");
    await page.click(".rv-mode-before");
    await page.waitForTimeout(300);
    await shot(page, "review-before");
    await page.click(".rv-mode-after");
    await page.waitForTimeout(300);
    await shot(page, "review-after");

    // send: the file says what it holds before it is saved
    await page.click(".rv-actions .primary");
    await page.fill(".rv-card textarea", "Please look at the plate.");
    await shot(page, "review-send");
    await page.click(".rv-card button[type=submit]");
    await page.waitForSelector(".rv-card .rv-holds");
    seen.holds = await texts(page, ".rv-card li");
    await shot(page, "review-holds");
    let [download] = await Promise.all([page.waitForEvent("download"), page.click(".rv-card button[type=submit]")]);
    const file = path.join(shots, "package.html");
    seen.packageName = download.suggestedFilename();
    await download.saveAs(file);
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => !document.getElementById("review-dialog").open);

    // the reviewer: the file alone, with no server to talk to
    const other = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: Number(process.env.SCALE || 1), acceptDownloads: true, offline: true });
    other.setDefaultTimeout(12000);
    const rev = await other.newPage();
    watch(rev, "file");
    rev.on("request", (r) => { if (!/^(file|blob|data):/.test(r.url())) seen.requests.push(r.url()); });
    rev.on("dialog", (d) => d.accept());
    await rev.goto(pathToFileURL(file).href);
    await settled(rev);
    await rev.waitForTimeout(600);
    await shot(rev, "file-open");
    await rev.click("#rv-tab-comments");
    await rev.click(".rv-open");
    await rev.fill(".rv-thread textarea", "Yes, but round the corner.");
    await rev.fill(".rv-thread .rv-name input", "Grace");
    await rev.click(".rv-thread .rv-row button");
    await rev.waitForSelector(".rv-reply");
    await rev.fill(".rv-new textarea", "Which material is this?");
    await rev.click(".rv-new button[type=submit]");
    await rev.click("text=/^Approve v/");
    await rev.fill(".rv-card textarea", "Fine for a first print");
    await shot(rev, "file-approve");
    await rev.click(".rv-card button[type=submit]");
    await rev.waitForSelector(".rv-approval");
    await shot(rev, "file-commented");
    await rev.click(".rv-actions .primary");
    seen.replyHolds = await texts(rev, ".rv-card li");
    [download] = await Promise.all([rev.waitForEvent("download"), rev.click(".rv-card button[type=submit]")]);
    const answer = path.join(shots, "answer.ofreview");
    seen.replyName = download.suggestedFilename();
    await download.saveAs(answer);

    // back at the sender, who replied meanwhile
    await page.click("#review-open");
    await settled(page);
    await page.click(".rv-open");
    await page.fill(".rv-thread textarea", "I made it thicker.");
    await page.click(".rv-thread .rv-row button");
    await page.waitForSelector(".rv-reply");
    await page.setInputFiles("#review-input", answer);
    await page.waitForFunction(() => document.querySelectorAll(".rv-thread").length === 2);
    seen.toast = (await texts(page, "#review-dialog .toast")).pop();
    seen.threads = await texts(page, ".rv-said");
    await page.click(".rv-thread.active button:text('Resolve')");
    await page.waitForFunction(() => document.querySelectorAll(".rv-thread").length === 1);
    await page.click(".rv-filters button:text('All')");
    seen.resolved = await texts(page, ".rv-state");
    seen.approval = await texts(page, ".rv-approval strong");
    await page.waitForTimeout(300);
    await shot(page, "review-merged");
    await page.keyboard.press("Escape");
    await page.click("#project-more");
    await page.click("[data-action=history]");
    await page.waitForSelector("text=/Approved by/");
    seen.badges = await texts(page, ".hist-item.current .hist-badge");
    await shot(page, "review-history");
    await page.keyboard.press("Escape");

    // somebody else's package opens as a received review
    await page.setInputFiles("#review-input", file);
    await page.waitForSelector(".rv-note:not([hidden])");
    await settled(page);
    seen.received = await texts(page, ".rv-item");
    await page.waitForTimeout(500);
    await shot(page, "review-received");
  } catch (err) {
    seen.failure = String(err && err.stack || err);
    await shot(page, "failure").catch(() => {});
  }
  console.log(JSON.stringify(seen));
  await browser.close();
  process.exit(seen.failure ? 1 : 0);
})();
