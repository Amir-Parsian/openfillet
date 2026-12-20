/* Ctrl+K in the web app: for each query, the titles of the first results.
 * Usage: node search_browser.js <base url> <project id> <query> [<query> ...]
 * Prints one JSON line: { errors: [], results: { query: [title, ...] } } or { skip: reason }. */
"use strict";

async function main() {
  const [base, pid, ...queries] = process.argv.slice(2);
  let chromium;
  try {
    ({ chromium } = require("playwright"));
  } catch (err) {
    console.log(JSON.stringify({ skip: `Playwright is not installed: ${err.message}` }));
    return;
  }
  let browser;
  try {
    browser = await chromium.launch({ args: ["--no-proxy-server"] });
  } catch (err) {
    console.log(JSON.stringify({ skip: `Chromium did not start: ${err.message.split("\n")[0]}` }));
    return;
  }
  const r = { errors: [], results: {} };
  try {
    const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
    page.on("pageerror", (e) => r.errors.push(`pageerror: ${e.message}`));
    await page.goto(`${base}/#/p/${pid}`);
    await page.waitForSelector("#search-open", { timeout: 30000 });
    await page.waitForTimeout(500);
    for (const q of queries) {
      await page.keyboard.press("Control+K");
      await page.waitForSelector("#search-dialog[open]", { timeout: 5000 });
      await page.fill("#search-input", q);
      await page.waitForTimeout(250);
      r.results[q] = await page.$$eval("#search-list [role=option]", (els) => els.slice(0, 8).map((e) => e.innerText.split("\n")[0].trim()));
      await page.keyboard.press("Escape");
      await page.waitForTimeout(100);
    }
  } catch (err) {
    r.errors.push(`script: ${err.stack || err}`);
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(r));
}

main();
