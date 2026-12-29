// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser. Set PARLOR_THEME_SHOTS to a folder
// to also save a phone and a desktop screenshot of each scheme for the release matrix.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = "http://localhost";
const shots = process.env.PARLOR_THEME_SHOTS;
const { serveApp: servePage } = require("./web_source.js");
const session = { id: "demo-session", label: "Demo session", provider: "Claude", send: true };
const reply = "A **sample** reply with `code`, a [link](https://example.test) and a table:\n\n| Step | State |\n|---|---|\n| One | Done |";
const snapshot = {
  status: "Ready", send: true, generation: "demo-generation",
  events: [
    { id: "u1", role: "user", text: "Show me every surface." },
    { id: "a1", role: "assistant", text: reply },
  ],
};

function serveApp(route, file) {
  if (file === "/api/sessions") return route.fulfill({ json: { sessions: [session] } });
  // With no look to load, the page keeps the tokens of shell/app.css, which are what this test compares.
  if (file.startsWith("/look-")) return route.fulfill({ status: 404 });
  return servePage(route, file);
}

// One device is one browser context: its own storage and its own device color setting.
async function openDevice(browser, colorScheme, viewport = { width: 390, height: 844 }) {
  const context = await browser.newContext({ colorScheme, viewport });
  await context.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.testStream = this;
      }

      close() {}
    };
  });
  await context.route(`${origin}/**`, route => serveApp(route, new URL(route.request().url()).pathname));
  const page = await context.newPage();
  const load = async () => {
    await page.goto(origin);
    await page.waitForFunction(() => window.testStream);
    await page.evaluate(data => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(data) })), snapshot);
  };
  await load();
  return { context, page, load };
}

const look = page => page.evaluate(() => ({
  scheme: document.documentElement.dataset.scheme,
  background: getComputedStyle(document.documentElement).backgroundColor,
  bar: document.querySelector('meta[name="theme-color"]').content,
  choice: document.querySelector("#theme").value,
}));

// A device change reaches the page as an event, a moment after the emulation call returns.
async function deviceSetting(page, colorScheme, expectedScheme = colorScheme) {
  await page.emulateMedia({ colorScheme });
  const wantsDark = colorScheme === "dark";
  try {
    await page.waitForFunction(
      ({ dark, scheme }) =>
        window.matchMedia("(prefers-color-scheme: dark)").matches === dark &&
        document.documentElement.dataset.scheme === scheme,
      { dark: wantsDark, scheme: expectedScheme },
      { timeout: 2000 },
    );
  } catch (err) {
    if (err?.name !== "TimeoutError") throw err;
  }
  if (expectedScheme !== colorScheme) {
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => setTimeout(resolve))));
  }
}

async function openSettings(page) {
  if (!await page.locator("#rail-settings").isVisible()) await page.click("#open-sessions");
  await page.click("#rail-settings");
}

async function choose(page, value) {
  await openSettings(page);
  await page.click("#open-theme");
  if (await page.locator("#theme").isVisible()) {
    await page.selectOption("#theme", value);
    await page.locator("#theme-dialog form button").click();
  } else {
    await page.locator(`#theme-dialog [role="radio"]`).filter({ hasText: new RegExp(`^${value}$`, "i") }).click();
    await page.keyboard.press("Escape");
  }
  await page.keyboard.press("Escape");
  if (await page.locator("#session-drawer").isVisible()) await page.keyboard.press("Escape");
}

test("each device keeps its own theme across reloads, and System follows the device", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const phone = await openDevice(browser, "dark");
    assert.deepEqual(await look(phone.page),
      { scheme: "dark", background: "rgb(15, 23, 42)", bar: "#0f172a", choice: "system" });
    await deviceSetting(phone.page, "light");
    assert.deepEqual(await look(phone.page),
      { scheme: "light", background: "rgb(244, 245, 248)", bar: "#ffffff", choice: "system" });

    await choose(phone.page, "dark");
    assert.equal((await look(phone.page)).scheme, "dark");
    await phone.load();
    assert.deepEqual(await look(phone.page),
      { scheme: "dark", background: "rgb(15, 23, 42)", bar: "#0f172a", choice: "dark" });

    const laptop = await openDevice(browser, "light", { width: 1280, height: 800 });
    assert.equal((await look(laptop.page)).scheme, "light");
    await choose(laptop.page, "light");
    await deviceSetting(laptop.page, "dark", "light");
    assert.equal((await look(laptop.page)).scheme, "light");
    assert.equal((await look(phone.page)).choice, "dark");

    if (shots) {
      for (const [name, device] of [["phone", phone], ["desktop", laptop]]) {
        for (const value of ["light", "dark"]) {
          await choose(device.page, value);
          await device.page.screenshot({ path: path.join(shots, `${name}-${value}.png`) });
          await device.page.click("#open-menu");
          await device.page.screenshot({ path: path.join(shots, `${name}-${value}-menu.png`) });
          await device.page.keyboard.press("Escape");
        }
      }
    }
  } finally {
    await browser.close();
  }
});


test("wide choices support keyboard navigation and return focus to their buttons", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page } = await openDevice(browser, "light", { width: 1180, height: 820 });
    await openSettings(page);
    for (const [opener, dialog] of [["#open-theme", "#theme-dialog"], ["#open-text-size", "#text-size-dialog"]]) {
      await page.click(opener);
      const panel = page.locator(dialog);
      const selected = panel.locator('[role="radio"][aria-checked="true"]');
      assert.equal(await selected.evaluate(node => node === document.activeElement), true);
      await page.keyboard.press("End");
      assert.equal(await panel.locator('[role="radio"]').last().getAttribute("aria-checked"), "true");
      await page.keyboard.press("ArrowDown");
      assert.equal(await panel.locator('[role="radio"]').first().getAttribute("aria-checked"), "true");
      const box = await panel.boundingBox();
      assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= 1180 && box.y + box.height <= 820);
      await page.keyboard.press("Escape");
      assert.ok(await page.locator(opener).evaluate(node => node === document.activeElement));
    }
  } finally { await browser.close(); }
});

test("wide chooser rows scale and keep touch targets", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const hasTouch of [false, true]) {
      const context = await browser.newContext({ viewport: { width: 1180, height: 820 }, hasTouch });
      await context.route(`${origin}/**`, route => serveApp(route, new URL(route.request().url()).pathname));
      const page = await context.newPage();
      await page.goto(origin);
      await openSettings(page);
      await page.click('#open-theme');
      const row = page.locator('#theme-dialog [role="radio"]').first();
      assert.equal(await row.evaluate(node => getComputedStyle(node).fontSize), '14px');
      const box = await row.boundingBox();
      assert.ok(box.height >= (hasTouch ? 44 : 32));
      await page.evaluate(() => { document.documentElement.dataset.textSize = 'extra-large'; });
      assert.equal(await row.evaluate(node => getComputedStyle(node).fontSize), '21px');
      await context.close();
    }
  } finally { await browser.close(); }
});
