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

function serveApp(route, file, { looks, color }) {
  if (file === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site", color }, sessions: [session] } });
  // With no look to load, the page keeps the tokens of shell/app.css, which are what the first test compares.
  if (!looks && file.startsWith("/look-")) return route.fulfill({ status: 404 });
  return servePage(route, file);
}

// One device is one browser context: its own storage and its own device color setting.
async function openDevice(browser, colorScheme, viewport = { width: 390, height: 844 }, served = {}) {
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
  await context.route(`${origin}/**`, route => serveApp(route, new URL(route.request().url()).pathname, served));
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

async function choose(page, value) {
  await page.click("#open-menu");
  await page.click("#open-theme");
  await page.selectOption("#theme", value);
  await page.click("#theme-dialog button");
}

// What a wide page and a phone paint with the look, as hex. The grays of a wide page stay with a color that the person chose.
const WIDE = {
  light: { page: "#ffffff", side: "#fafafa", line: "#e7e7e7", box: "#e7e7e7", own: "#f3f3f3", words: "#262626", text: "#262626", row: "#e9e9e9" },
  dark: { page: "#212121", side: "#1a1a1a", line: "#333333", box: "#333333", own: "#303030", words: "#ececec", text: "#ececec", row: "#303030" },
};
const PHONE = { light: { page: "#f4f0fb", box: "#867b9e", own: "#4840c0", words: "#ffffff", text: "#1f1733" },
  dark: { page: "#171326", box: "#7a6a9c", own: "#2f4f94", words: "#ffffff", text: "#f8f3ff" } };
const painted = page => page.evaluate(() => {
  const hex = (selector, name) => `#${getComputedStyle(document.querySelector(selector))[name].match(/\d+/g).slice(0, 3)
    .map(value => Number(value).toString(16).padStart(2, "0")).join("")}`;
  return { page: hex(":root", "backgroundColor"), side: hex(".rail", "backgroundColor"), line: hex(".rail", "borderRightColor"),
    box: hex("#composer", "borderTopColor"), own: hex(".message.user > .body", "backgroundColor"), words: hex(".message.user .copy", "color"),
    text: hex(".message.assistant .copy", "color"), row: hex('#session-list [aria-current="true"]', "backgroundColor"),
    link: hex(".message.assistant a", "color"), quiet: hex(".session-list-status", "color") };
});

for (const scheme of ["light", "dark"]) {
  test(`${scheme}: a wide page has the calm colors, also with a chosen color, and a phone keeps its own`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const links = [];
      for (const [width, color, wanted] of [[1280, undefined, WIDE], [720, undefined, WIDE], [1280, "warm", WIDE], [390, undefined, PHONE]]) {
        const { context, page } = await openDevice(browser, scheme, { width, height: 844 }, { looks: true, color });
        await page.waitForFunction(choice => document.documentElement.dataset.look && document.documentElement.dataset.colors === choice, color ?? "blue");
        await page.locator(".message.assistant a").waitFor();
        await page.evaluate(() => document.activeElement.blur());
        const found = await painted(page);
        for (const [name, value] of Object.entries(wanted[scheme])) assert.equal(found[name], value, `${width} px, ${color}: ${name}`);
        links.push(found.link);
        if (wanted === WIDE) assert.equal(found.quiet, scheme === "dark" ? "#a0a0a0" : "#686868", "dark enough on the selected row");
        await context.close();
      }
      assert.notEqual(links[2], links[0], "the chosen color shows at a link");
    } finally {
      await browser.close();
    }
  });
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
