// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The list of a lost passkey, drawn alone: which entry that has no box is called "already gone". All data is invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";

test("a role that went down is not called gone, and what was taken back is", async () => {
  const table = [ // The entry, and whether it is called gone.
    [{ kind: "account", change: { role: ["owner", "operator"] } }, false],
    [{ kind: "account", change: { role: ["operator", "viewer"], enabled: true } }, false],
    [{ kind: "account", change: { role: ["viewer", "operator"] } }, true],
    [{ kind: "account", change: { enabled: true } }, true],
    [{ kind: "passkey", name: "Tablet" }, true],
  ];
  const entries = table.map(([entry], index) => ({
    id: `e${index}`, account: "moss", label: "Moss", at: 1764763200, removable: false, this: false, ...entry,
  }));
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage();
    await page.addInitScript(() => { window.EventSource = class extends EventTarget { close() {} }; });
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { sessions: [] } });
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/`);
    await page.evaluate(async rows => {
      const { html, render } = await import("/vendor/preact-htm.js");
      const { LostList } = await import("/access/lost-device.js");
      const host = document.createElement("div");
      host.id = "list-host";
      document.body.append(host);
      render(html`<${LostList} passkey="p1" name="Phone" found=${{ report: "r1", entries: rows }} mail=${new Map()}
                               onFound=${() => {}} onClose=${() => {}} />`, host);
    }, entries);
    const words = await page.locator("#list-host li").allTextContents();
    assert.deepEqual(words.map(text => text.includes("already gone")), table.map(([, gone]) => gone));
    assert.ok(words.every(text => /: \S.*$/.test(text)), "each entry says something");
    assert.equal(await page.locator("#list-host input").count(), 0);
  } finally {
    await browser.close();
  }
});
