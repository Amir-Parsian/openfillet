// Renames projects in the sidebar list in a real browser (run by tests/test_project_rename_ui.py).
// Usage: node project_rename.js <base url> <open project id> <other project id> <screenshot folder>
// Prints one JSON line with what it saw; exits non-zero on a failed check.
"use strict";

const { chromium } = require("playwright");

const [base, open, other, shots] = process.argv.slice(2);

function check(cond, what) {
  if (!cond) throw new Error(`check failed: ${what}`);
}

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1360, height: 860 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  const seen = {};
  const link = (pid) => `#project-list a[data-pid="${pid}"]`;
  const field = "#project-list input.project-rename";
  const names = () => page.$$eval("#project-list > li > a", (n) => n.map((x) => x.textContent));
  const named = (pid, name) => page.waitForFunction(([sel, text]) => {
    const a = document.querySelector(sel);
    return a && a.textContent === text;
  }, [link(pid), name]);

  try {
    await page.goto(`${base}/#/p/${open}`);
    await page.waitForSelector(`${link(open)}[aria-current="page"]`);
    await page.waitForSelector("#design-tree");

    // the open project: double-click its name, type, Enter
    await page.dblclick(link(open));
    await page.waitForSelector(field);
    check(await page.$eval(field, (i) => document.activeElement === i && i.selectionEnd - i.selectionStart === i.value.length),
      "the field has the focus with the name selected");
    seen.fieldValue = await page.inputValue(field);
    await page.keyboard.type("  Lamp   housing ");
    await page.screenshot({ path: `${shots}/rename-field.png` });
    await page.keyboard.press("Enter");
    await named(open, "Lamp housing");
    seen.header = await page.textContent("#p-name");
    seen.title = await page.title();
    check(await page.$(field) === null, "the field is gone after Enter");
    check(await page.$eval(link(open), (a) => document.activeElement === a), "the focus is back on the name");
    check(await page.$("#project-list li.current #design-tree") !== null, "the design tree is still under the open project");

    // F2 on the name, Esc: nothing changes, and Esc does not reach the page
    await page.keyboard.press("F2");
    await page.waitForSelector(field);
    await page.keyboard.type("thrown away");
    await page.keyboard.press("Escape");
    await named(open, "Lamp housing");
    check(await page.$(field) === null, "the field is gone after Esc");

    // an empty name is not saved
    await page.keyboard.press("F2");
    await page.waitForSelector(field);
    await page.fill(field, "   ");
    await page.keyboard.press("Enter");
    await named(open, "Lamp housing");

    // a project that is not open: the first click opens it, and the field outlives the list drawn again
    await page.dblclick(link(other));
    await page.waitForSelector(field);
    await page.waitForFunction((pid) => location.hash === `#/p/${pid}` && document.querySelector("#p-name").textContent === "Beta", other);
    await page.waitForSelector("#project-list li.current input.project-rename");
    check(await page.$eval(field, (i) => document.activeElement === i), "the field keeps the focus while its project opens");
    await page.keyboard.type("Turbine blade");
    // clicking elsewhere saves
    await page.click("#input");
    await named(other, "Turbine blade");
    seen.otherHeader = await page.textContent("#p-name");
    seen.names = (await names()).sort();
    await page.screenshot({ path: `${shots}/renamed.png` });
    seen.errors = errors;
    console.log(JSON.stringify(seen));
    await browser.close();
  } catch (err) {
    seen.failure = String(err && err.message || err);
    seen.errors = errors;
    try { await page.screenshot({ path: `${shots}/rename-failure.png` }); } catch (_) { /* the page is gone */ }
    console.log(JSON.stringify(seen));
    await browser.close();
    process.exit(1);
  }
})();
