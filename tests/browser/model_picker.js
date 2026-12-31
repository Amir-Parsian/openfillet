// Drives the Model field of the Settings dialog in Chromium (Playwright); run by tests/test_web_model_picker.py.
// Usage: node model_picker.js <base url> <screenshot folder>
// Prints one JSON object with what the page showed.
const { chromium } = require("playwright");
const path = require("path");

(async () => {
  const [base, shots] = process.argv.slice(2);
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  const out = { errors: [] };
  page.on("pageerror", (e) => out.errors.push(String(e)));
  const options = () => page.locator("#st-model-list [role=option]").allInnerTexts();
  const listOpen = () => page.locator("#st-model-list").isVisible();
  try {
    await page.goto(base);
    await page.locator("#open-settings").click();
    const model = page.locator("#st-model");
    await model.waitFor({ state: "visible" });
    out.preset = await model.inputValue();
    out.toggleBefore = await page.locator("#st-model-toggle").isVisible();

    // Fetch models: the list opens with every model, whatever the field holds
    await page.locator("#st-fetch").click();
    await page.locator("#st-model-list [role=option]").first().waitFor();
    out.afterFetch = await options();
    out.result = await page.locator("#st-result").innerText();
    out.resultClass = await page.locator("#st-result").getAttribute("class");
    out.expanded = await model.getAttribute("aria-expanded");
    await page.screenshot({ path: path.join(shots, "model-picker-1-fetched.png") });

    // Esc closes the list, not the dialog
    await model.press("Escape");
    out.afterEscape = { list: await listOpen(), dialog: await page.locator("#settings-dialog").evaluate((d) => d.open) };

    // the arrow button opens it again, in full; a click picks
    await page.locator("#st-model-toggle").click();
    out.afterToggle = await options();
    await page.locator("#st-model-list [role=option]", { hasText: "llama3.3:70b" }).click();
    out.picked = await model.inputValue();
    out.afterPick = { list: await listOpen(), result: await page.locator("#st-result").innerText(),
      side: await page.locator('.st-profile[aria-current="true"] .st-pmodel').innerText() };

    // typing narrows the list; the arrow keys and Enter pick, and Enter does not save and close
    await model.fill("qwen");
    out.typed = await options();
    await model.press("ArrowDown");
    await model.press("ArrowDown");
    out.active = await page.locator("#st-model-list li.active").innerText();
    await model.press("Enter");
    out.keyboard = { value: await model.inputValue(), list: await listOpen(),
      dialog: await page.locator("#settings-dialog").evaluate((d) => d.open) };

    // text that matches nothing says so, and stays what the user typed
    await model.fill("my-own-model");
    out.noMatch = await page.locator("#st-model-list").innerText();
    await page.locator("#st-name").click();
    out.custom = { value: await model.inputValue(), list: await listOpen() };

    // another server: the list is the old server's, so it goes
    await page.locator("#st-url").fill("http://localhost:1234/v1");
    out.toggleAfterUrl = await page.locator("#st-model-toggle").isVisible();
  } catch (e) {
    out.errors.push(String(e && e.stack || e));
    try { await page.screenshot({ path: path.join(shots, "model-picker-error.png") }); } catch (_) { /* ignore */ }
  }
  await browser.close();
  console.log(JSON.stringify(out));
})();
