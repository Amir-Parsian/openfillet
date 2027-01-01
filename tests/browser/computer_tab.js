// Drives Settings > This computer in Chromium (Playwright); run by tests/test_web_computer_ui.py.
// Usage: node computer_tab.js <base url> <screenshot folder>
// Prints one JSON object with what the page showed.
const { chromium } = require("playwright");
const path = require("path");

(async () => {
  const [base, shots] = process.argv.slice(2);
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
  const out = { errors: [] };
  page.on("pageerror", (e) => out.errors.push(String(e)));
  page.on("dialog", (d) => { out.confirm = d.message(); d.accept(); });
  try {
    await page.goto(base);
    await page.locator("#open-settings").click();
    const tab = page.locator("#st-tab-computer");
    await tab.waitFor({ state: "visible" });
    await tab.click();
    await page.locator("#pc-clients li button").first().waitFor();
    out.about = await page.locator("#pc-about").innerText();
    out.clients = await page.locator("#pc-clients li").allInnerTexts();
    out.root = await page.locator("#pc-root").inputValue();
    out.projects = await page.locator("#pc-projects").innerText();
    out.freecadShown = await page.locator("#pc-freecad-row").isVisible();
    await page.screenshot({ path: path.join(shots, "computer-1-tab.png") });

    await page.locator("#pc-clients li", { hasText: "Cursor" }).locator("button").click();
    await page.locator("#pc-result.ok").waitFor();
    out.added = await page.locator("#pc-result").innerText();
    out.afterAdd = await page.locator("#pc-clients li", { hasText: "Cursor" }).innerText();
    await page.screenshot({ path: path.join(shots, "computer-2-added.png") });

    await page.locator("#pc-remove-data").check();
    await page.locator("#pc-uninstall").click();
    await page.locator("#overlay:not([hidden])").waitFor();
    out.overlay = await page.locator("#overlay-title").innerText();
    await page.screenshot({ path: path.join(shots, "computer-3-uninstalling.png") });
  } catch (err) {
    out.errors.push(String(err));
  }
  await browser.close();
  console.log(JSON.stringify(out));
})();
