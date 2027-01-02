// The line that says what FreeCAD is doing (progress.js), with Stop. Run by tests/test_progress.py:
//   node tests/js/progress_browser.js <base url> <project id>
"use strict";
const { chromium } = require("playwright");

async function main() {
  const [base, pid] = process.argv.slice(2);
  let browser;
  try {
    browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader", "--use-angle=swiftshader", "--no-proxy-server"] });
  } catch (err) {
    console.log(JSON.stringify({ skip: `Chromium did not start: ${err.message.split("\n")[0]}` }));
    return;
  }
  const page = await (await browser.newContext({ viewport: { width: 1200, height: 800 } })).newPage();
  const r = { errors: [] };
  page.on("pageerror", (e) => r.errors.push(e.message));
  await page.goto(`${base}/#/p/${pid}`);
  await page.waitForFunction(() => {
    const v = document.querySelector("#viewer").copilotViewer;
    return v && v.objects.length > 0 && v.camera;
  });
  await page.waitForTimeout(800);
  const line = page.locator(".progress-line");
  r.idle = await line.isVisible();
  page.on("dialog", (d) => d.accept());
  await page.evaluate(() => document.querySelector("#viewer").copilotViewer.selectObject("block.step", "Block"));
  await page.getByRole("button", { name: "Delete", exact: true }).first().click(); // the ribbon's
  await line.waitFor({ state: "visible", timeout: 5000 });
  await page.waitForFunction(() => / of 50$/.test(document.querySelector(".progress-text").textContent.replace(/ · \d+ s$/, "")));
  r.text = await page.locator(".progress-text").textContent();
  const [a, b] = [await line.boundingBox(), await page.locator("#viewer").boundingBox()];
  r.inside = a.x >= b.x && a.x + a.width <= b.x + b.width && a.y + a.height <= b.y + b.height;
  if (process.argv[4]) await page.screenshot({ path: process.argv[4] });
  await line.getByRole("button", { name: "Stop" }).click();
  r.clicked = await page.locator(".progress-text").textContent();
  await page.waitForSelector(".toast");
  r.toast = await page.locator(".toast").last().textContent();
  r.after = await line.isVisible();
  await browser.close();
  console.log(JSON.stringify(r));
}

main().catch((e) => { console.error(e); process.exit(1); });
