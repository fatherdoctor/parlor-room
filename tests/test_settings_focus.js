// Where the focus stands when Settings opens: on the title of the sheet, the sheet at its top, and the keyboard walking
// down from the title to "Done". Each part holds more lines than a phone shows at once, so a focus at the foot of the
// sheet would open it past "Settings" and past the first part. No request leaves either test.
// The first test needs Playwright and Chromium (set CHROMIUM_PATH to use a system browser) and is skipped without
// them; the second reads the page's own modules on the stand-in of test_device_prefs.js and needs no browser.
const assert = require("node:assert/strict");
const { test } = require("node:test");
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // The first test needs it; the second reads the page's own modules and needs no browser.
}
const { memoryStorage, openTab, settle } = require("./test_device_prefs.js");
const { serveApp } = require("./web_source.js");

const pageHtml = `<!doctype html><link rel="stylesheet" href="/settings/settings.css">
<button id="rail-settings" aria-controls="settings-dialog">Settings</button>
<dialog id="text-size-dialog"></dialog><dialog id="theme-dialog"></dialog>
<script type="module">
import { provide } from '/core/slots.js';
import { html } from '/vendor/preact-htm.js';
import { mountDisplayDialogs, mountSettings } from '/settings/dialogs.js';
const lines = count => Array.from({ length: count }, (_row, index) => html\`<p key=\${index}>Line \${index} of the part.</p>\`);
function First() {
  return html\`<h3>First part</h3>\${lines(30)}<input aria-label="Draft" /><button type="button" class="secondary">Pick</button>\`;
}
function Second() { return html\`<h3>Second part</h3>\${lines(30)}\`; }
provide('settings', { id: 'first', component: First });
provide('settings', { id: 'second', component: Second });
mountDisplayDialogs(); mountSettings();
</script>`;

// One table of like cases: a phone and a computer. On a phone the sheet holds a Done button of its own at the foot and
// the sheet itself scrolls; on a computer the wide window hides that form, scrolls its own main pane, and offers a close
// button at the top instead. This test needs Chromium and is skipped without Playwright, as in test_chat_files.js.
const places = [["a phone", 390, 844, true], ["a computer", 1180, 820, false]];

test("Settings opens on its title at the top of the sheet, and the keyboard reaches Done from it",
  { skip: !chromium && "Playwright is not installed" }, async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const [where, width, height, ownFoot] of places) {
      const page = await browser.newPage({ viewport: { width, height }, hasTouch: width < 700 });
      await page.route("http://localhost/**", route => {
        const file = new URL(route.request().url()).pathname;
        return file === "/" ? route.fulfill({ contentType: "text/html", body: pageHtml }) : serveApp(route, file);
      });
      await page.goto("http://localhost/");
      const dialog = page.locator("#settings-dialog");
      await page.locator("#rail-settings").click();
      await dialog.waitFor();
      assert.equal(await dialog.evaluate(node => node.matches(":modal")), true, where);

      // The focus stands on the title of the sheet, and the title says what the sheet is.
      assert.equal(await page.evaluate(() => document.activeElement.id), "settings-title", where);
      assert.equal(await page.locator("#settings-title").textContent(), "Settings", where);

      // The sheet starts at its top: the title and the first lines of the first part are in sight.
      const seen = await page.evaluate(() => {
        const sheet = document.querySelector("#settings-dialog");
        const box = node => node.getBoundingClientRect().toJSON();
        return { sheet: box(sheet), title: box(sheet.querySelector("#settings-title")),
          lines: [...sheet.querySelectorAll(".settings-section p")].slice(0, 3).map(box) };
      });
      const inside = (part, words) => assert.ok(part.top >= seen.sheet.top - .5 && part.bottom <= seen.sheet.bottom + .5,
        `${where}: ${words} at ${JSON.stringify(part)} is outside the sheet ${JSON.stringify(seen.sheet)}`);
      inside(seen.title, "the title");
      for (const line of seen.lines) inside(line, "the first lines of the first part");
      const scrolled = await page.evaluate(() => ["#settings-dialog", ".settings-main", ".settings-sidebar"]
        .map(name => document.querySelector(name)?.scrollTop ?? null));
      assert.deepEqual(scrolled, [0, 0, 0], `${where}: the sheet starts at its top`);

      if (ownFoot) {
        // Tab from the title walks the first part and then reaches Done at the foot of the sheet.
        const walk = [];
        for (let step = 0; step < 8 && walk.at(-1) !== "Done"; step += 1) {
          await page.keyboard.press("Tab");
          walk.push(await page.evaluate(() => document.activeElement.getAttribute("aria-label")
            ?? document.activeElement.textContent.trim()));
        }
        assert.equal(walk[0], "Draft", `${where}: the first Tab leaves the title for the first part`);
        assert.equal(walk.at(-1), "Done", `${where}: Done comes after ${walk.join(", ")}`);

        // A closed sheet has no box of its own to scroll, so no scroll is carried over to the next opening; what this
        // shows is that the sheet can be scrolled down while it is open, and that a second opening stands at its top
        // again, with the focus on the title.
        await dialog.evaluate(node => { node.scrollTop = node.scrollHeight; });
        assert.ok(await dialog.evaluate(node => node.scrollTop > 0), `${where}: the sheet can be scrolled down`);
        await page.keyboard.press("Escape");
        await page.waitForFunction(() => !document.querySelector("#settings-dialog").open);
        await page.locator("#rail-settings").click();
        assert.equal(await dialog.evaluate(node => node.scrollTop), 0, `${where}: a second opening starts at its top`);
        assert.equal(await page.evaluate(() => document.activeElement.id), "settings-title",
          `${where}: and the focus is on the title again`);
      }
      await page.close();
    }
  } finally { await browser.close(); }
});

// The same promise on the stand-in of test_device_prefs.js, with no browser: the real click on the cog, the real
// openDialog and the real sheet. A stand-in has no layout and no focus rules of its own, so it reads what the page
// asks for and the markup the page draws; the test above has the browser, which knows that a plain heading takes the
// focus only with a tabindex, and that a scroll happens on its own. Here a scroll can stand on the sheet before it
// opens, which no browser allows (a closed sheet has no box), so this is where the reset of such a scroll is guarded.
test("opening Settings asks for the focus on the title, and puts a scrolled sheet back at its top", async () => {
  const tab = await openTab(memoryStorage(), {
    fill({ provide }, html) {
      provide("settings", { id: "first", component: () => html`<h3>First part</h3><p>The first words of the part.</p>` });
    },
  });
  const dialog = tab.node("settings-dialog");
  const title = tab.node("settings-title");
  assert(title && dialog, "the sheet holds a title");
  // The title takes the focus in a browser only with a tabindex, and it stays out of the order of Tab.
  assert.equal(title.getAttribute("tabindex") ?? title.tabindex, "-1", "the title can take the focus");
  // No part of the sheet takes the focus by itself: a browser would stand on the Done button at the foot and open a
  // phone past the title.
  const done = dialog.all(node => node.localName === "button" && node.textContent.trim() === "Done")[0];
  assert(done, "the sheet holds a Done button");
  assert.equal(done.getAttribute("autofocus"), null, "Done takes no focus of its own");

  // The sheet was scrolled down. Opening it puts the focus on the title and the sheet back at its top.
  dialog.scrollTop = 500;
  tab.press("rail-settings");
  await settle();
  assert.equal(dialog.open, true, "the cog opens the sheet");
  assert.equal(tab.doc.activeElement, title, "the focus stands on the title");
  assert.equal(dialog.scrollTop, 0, "the sheet starts at its top");
});
