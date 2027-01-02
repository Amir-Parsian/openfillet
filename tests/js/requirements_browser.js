// Drives the web app's Requirements panel in Chromium and prints what it saw as JSON.
//   node tests/js/requirements_browser.js <base url> <project id> <folder for screenshots>
// Used by tests/test_requirements_app.py, which makes the assertions. {"skip": reason} without Chromium.
"use strict";

const path = require("node:path");

async function run(browser, base, pid, out, r) {
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 1100 } })).newPage();
  page.on("pageerror", (e) => r.errors.push(String(e)));
  page.on("dialog", (d) => d.accept());
  await page.goto(`${base}/#/p/${pid}`);
  await page.evaluate((id) => { if (!location.hash.includes(id)) location.hash = `#/p/${id}`; }, pid);
  const first = page.locator(`#project-list [data-id="${pid}"], #project-list button, #project-list a`).first();
  if (!(await page.locator("#reqs").isVisible().catch(() => false))) await first.click().catch(() => {});
  await page.waitForSelector("#reqs:not([hidden])", { timeout: 20000 });
  const look = () => page.evaluate(() => ({
    what: document.getElementById("reqs-what").textContent, text: document.getElementById("reqs-body").textContent,
    assumed: [...document.querySelectorAll("#reqs .req-badge.assumed")].filter((b) => b.textContent === "assumed").length }));
  const idle = async () => {
    await page.waitForFunction(() => !window.CopilotRequirements.state.running && !window.CopilotRequirements.state.loading);
    await page.waitForTimeout(150);
  };
  r.first = await look();
  await page.click("#reqs-propose");
  await page.waitForSelector("#reqs .req-badge.assumed");
  await idle();
  r.proposed = await look();
  await page.click("#reqs-check");
  await page.waitForFunction(() => document.getElementById("reqs-what").textContent === "met");
  await idle();
  r.checked = await look();
  await page.screenshot({ path: path.join(out, "requirements.png") });
  await page.click('#reqs [data-id="L2"] [data-act="accept"]');
  await idle();
  await page.click('#reqs [data-id="L3"] [data-act="reject"]');
  await idle();
  r.accepted = await look();
  await page.click('#reqs [data-id="L1"] [data-act="change"]');
  await page.fill('#reqs [data-id="L1"] input', "250");
  await page.press('#reqs [data-id="L1"] input', "Enter");
  await idle();
  r.changed = await look();
  await page.click("#reqs-check");
  await page.waitForFunction(() => document.getElementById("reqs-what").textContent === "not met");
  r.rechecked = await look();
}

(async () => {
  const [base, pid, out] = process.argv.slice(2);
  let browser;
  try {
    const { chromium } = require("playwright");
    browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader", "--use-angle=swiftshader", "--no-proxy-server"] });
  } catch (err) {
    console.log(JSON.stringify({ skip: `no browser: ${err.message.split("\n")[0]}` }));
    return;
  }
  const r = { errors: [] };
  try { await run(browser, base, pid, out, r); } catch (err) { r.errors.push(`script: ${err.stack || err}`); } finally { await browser.close(); }
  console.log(JSON.stringify(r));
})();
