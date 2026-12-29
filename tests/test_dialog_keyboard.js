// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Each dialog with a field while the keyboard of a phone is open: the field and the buttons stay in sight. The keyboard
// takes 45 % of the height, and the page only learns it from visualViewport, as in a browser that does not make the page
// lower. Every name is invented, and no request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const snapshot = { ...fixture, removed: [], members: fixture.members.map(member => ({ ...member, handles: [], profile: { name: null, look: null, face: null } })) };
const sessions = [{ id: "demo", label: "Demo chat", provider: "claude", kind: "session", send: true },
  { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }];

const agents = Array.from({ length: 12 }, (_, index) => ({ id: `agent-${index}`, label: `Agent ${index}`, provider: "claude", handle: `agent-${index}`,
  profile: null, state: "ready", line: "" }));

async function open(browser, { width, height, id }) {
  const page = await browser.newPage({ viewport: { width, height }, isMobile: true, hasTouch: true });
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.testStream = this;
      }

      close() {}
    };
  });
  await page.route(`${origin}/**`, route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions } });
    if (pathname === "/api/rooms") return route.fulfill({ json: { rooms: [], state: "ready", takes_agents: true, files_pending: 0, sessions: agents } });
    if (pathname === "/api/usage") {
      return route.fulfill({ json: { families: { claude: { read_at: Math.floor(Date.now() / 1000), meters: Array.from({ length: 8 }, (_, index) =>
        ({ label: `Limit ${index}`, window: "week", used: 10 * index, resets_at: null })) } } } });
    }
    if (pathname === "/api/room/summary") {
      return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 2, paused: false, muted: false } });
    }
    return serveApp(route, pathname);
  });
  await page.goto(`${origin}/#s=${id}`);
  await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
  const data = id === "desk" ? snapshot : { status: "Connected", send: true, generation: "demo", events: [], pending: [] };
  await page.evaluate(value => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
  return page;
}

const settings = async page => {
  if (!await page.locator("#rail-settings").isVisible()) await page.locator("#open-sessions").click();
  await page.locator("#rail-settings").tap();
};
// Each way to a dialog with a text field.
const dialogs = [
  ["the name of an agent in the chat list", "demo", async page => {
    await page.locator("#open-menu").tap();
    await page.getByRole("menuitem", { name: "Name and icon" }).tap();
  }],
  ["the name of an agent in a room", "desk", async page => {
    await page.locator(".face-row button").first().tap();
    await page.getByRole("menuitem", { name: "Name and icon" }).tap();
  }],
  ["the name of the person, over Settings", "desk", async page => {
    await settings(page);
    await page.locator(".person-choice").tap();
  }],
];

// The part of the page above the keyboard. A browser can also move that part down, away from the top of the page.
const keyboard = (page, height, offsetTop = 0) => page.evaluate(([height, offsetTop]) => {
  Object.defineProperties(window.visualViewport, {
    height: { configurable: true, value: height }, offsetTop: { configurable: true, value: offsetTop },
  });
  window.visualViewport.dispatchEvent(new Event("resize"));
}, [height, offsetTop]);

for (const [width, height] of [[412, 892], [360, 640]]) {
  for (const [name, id, enter] of dialogs) {
    test(`at ${width} x ${height}: ${name}`, async () => {
      const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
      try {
        const page = await open(browser, { width, height, id });
        await enter(page);
        const dialog = page.locator("dialog.rename[open]");
        await dialog.waitFor();
        await page.waitForFunction(() => [...document.styleSheets].some(({ href }) => href?.endsWith("/rename.css")));
        const field = dialog.locator("#rename-name");
        const box = async locator => {
          const { x, y, width: wide, height: high } = await locator.boundingBox();
          return { left: x, top: y, right: x + wide, bottom: y + high };
        };
        assert.equal(await page.evaluate(() => document.activeElement.matches("input, textarea")), false, "it opens without the keyboard");
        const line = await box(dialog.locator(".name-line"));
        assert.ok(line.bottom <= (await box(dialog.locator(".face-choices"))).top, "the name stands above the faces");
        assert.ok(line.bottom - line.top <= 60, "in one line");
        assert.ok(line.top >= 0 && line.bottom <= height, "in sight at once");

        const shown = async (top, bottom, words) => {
          const buttons = await box(dialog.locator(".actions"));
          for (const [part, place] of [["the dialog", await box(dialog)], ["the buttons", buttons], ["the field", await box(field)]]) {
            assert.ok(place.top >= top - .5 && place.bottom <= bottom + .5, `${words}: ${part} ${JSON.stringify(place)} between ${top} and ${bottom}`);
          }
          assert.ok((await box(field)).bottom <= buttons.top + .5, `${words}: the buttons cover the field`);
          // What a finger meets there is the field and the button, and nothing above them.
          for (const locator of [field, dialog.getByRole("button", { name: "Save" })]) {
            assert.equal(await locator.evaluate(node => {
              const { left, top: high, width: wide, height: tall } = node.getBoundingClientRect();
              return document.elementFromPoint(left + wide / 2, high + tall / 2) === node;
            }), true, words);
          }
        };
        const free = Math.round(height * .55);
        await field.tap();
        await keyboard(page, free);
        await shown(0, free, "the keyboard comes after the focus");
        await keyboard(page, free, 80);
        await shown(80, 80 + free, "the browser moved the page");
        await keyboard(page, free);
        // The person looks at the colors below, and types again.
        await dialog.evaluate(node => { node.scrollTop = node.scrollHeight; });
        await page.keyboard.type("Night desk");
        await shown(0, free, "after a scroll and a key");
        assert.equal(await field.inputValue(), "Night desk");
        assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), "nothing scrolls sideways");
        if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/keyboard-${width}-${dialogs.findIndex(item => item[0] === name)}.png` });
        // The focus moves to the field and no size changes.
        await dialog.getByRole("button", { name: "Save" }).focus();
        await dialog.evaluate(node => { node.scrollTop = node.scrollHeight; });
        await field.evaluate(node => node.focus({ preventScroll: true }));
        await shown(0, free, "the focus comes while the keyboard is open");
        await keyboard(page, height);
        assert.ok((await box(dialog)).bottom > free, "without the keyboard it has the page again");
        await dialog.getByRole("button", { name: "Cancel" }).tap();
        await dialog.waitFor({ state: "detached" });
      } finally {
        await browser.close();
      }
    });
  }

  for (const [name, enter, root, input, last] of [
    ["New room", async page => {
      await page.locator("#open-sessions").tap();
      await page.locator("#session-drawer .new-room").tap();
    }, ".rooms-dialog[open]", "#new-room-name", "Create"],
    ["the name of a room", async page => {
      await page.locator("#open-menu").tap();
      await page.getByRole("menuitem", { name: "Rename" }).tap();
    }, ".name-edit", "input", "Save"],
    ["the @ name of an agent", async page => {
      await page.locator(".face-row button").first().tap();
      await page.getByRole("menuitem", { name: "Name and icon" }).tap();
    }, "dialog.rename[open]", "#rename-handle", "Save"]]) {
    test(`at ${width} x ${height}: ${name} keeps its field and its buttons above the keyboard`, async () => {
      const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
      try {
        const page = await open(browser, { width, height, id: "desk" });
        await enter(page);
        const field = page.locator(`${root} ${input}`), button = page.locator(root).getByRole("button", { name: last, exact: true });
        await button.waitFor();
        await field.tap();
        const free = Math.round(height * .55);
        await keyboard(page, free);
        await page.keyboard.type("dock");
        for (const [part, locator] of [["the field", field], ["the button", button]]) {
          const { y, height: tall } = await locator.boundingBox();
          assert.ok(y >= -.5 && y + tall <= free + .5, `${part} at ${y}, ${tall} high, above ${free}`);
          assert.equal(await locator.evaluate(node => {
            const { left, top, width: wide, height: high } = node.getBoundingClientRect();
            return document.elementFromPoint(left + wide / 2, top + high / 2) === node;
          }), true, `${part} is covered`);
        }
      } finally {
        await browser.close();
      }
    });
  }

  // It has no field. The keyboard of the message box can still be open below it.
  test(`at ${width} x ${height}: the sheet "Limits"`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const free = Math.round(height * .55);
      const page = await open(browser, { width, height, id: "demo" });
      await page.locator(".usage-ring").tap();
      await keyboard(page, free);
      const sheet = await page.locator(".usage-sheet").boundingBox();
      assert.ok(sheet.y >= 0 && sheet.y + sheet.height <= free + .5, JSON.stringify(sheet));
      await page.locator(".usage-sheet").evaluate(node => { node.scrollTop = node.scrollHeight; });
      const close = page.locator(".usage-sheet").getByRole("button", { name: "Close" });
      const { y, height: tall } = await close.boundingBox();
      assert.ok(y + tall <= free, "Close can be reached");
      await close.tap();
      await page.locator(".usage-sheet").waitFor({ state: "detached" });
    } finally {
      await browser.close();
    }
  });

  test(`at ${width} x ${height}: Settings with its color field`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const page = await open(browser, { width, height, id: "desk" });
      await settings(page);
      const free = Math.round(height * .55);
      await page.locator("#own-color").focus();
      await keyboard(page, free);
      const places = await page.evaluate(() => ["#settings-dialog", "#own-color", ".settings-close button"].map(name =>
        document.querySelector(name).getBoundingClientRect().toJSON()));
      for (const { top, bottom } of places) assert.ok(top >= 0 && bottom <= free + .5, JSON.stringify(places));
      assert.ok(places[1].bottom <= places[2].top + 8, "Done does not cover the field");
    } finally {
      await browser.close();
    }
  });
}
