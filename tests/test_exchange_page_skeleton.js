// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The skeleton of the exchange room in the page (docs/designs/v05-exchange-room.md, section 7, task 25): the module
// is in the page's module list and its three slots hold its parts; the page loads it under the real security header
// of server.py; and a local room draws nothing of the exchange. Every name and chat is invented, and no request
// leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
// The header the real server sends with the page; the module loads under it as it loads for a person.
const policy = /"Content-Security-Policy", "([^"]+)"/.exec(
  fs.readFileSync(path.join(__dirname, "../parlor_room/server.py"), "utf8"))[1];

test("the exchange module fills the three slots and draws nothing in a local room", async () => {
  // The page's module list starts the exchange folder with the other modules.
  const list = fs.readFileSync(path.join(web, "modules.js"), "utf8");
  assert.match(list, /import \* as exchange from "\.\/exchange\/index\.js";/, "modules.js imports the folder");
  assert.match(list, /export const modules = Object\.freeze\(\[[^;]*\bexchange\b/, "the module list starts it");

  // Preact looks for these once, when it is imported, so they are here before any page module. The stand-in is the
  // one of test_device_prefs.js, which draws the same kind of part with the same hooks.
  const media = Object.assign(new FakeNode("media"), { matches: false });
  Object.assign(globalThis, {
    document: fakeDocument([]),
    localStorage: memoryStorage(),
    window: Object.assign(new FakeNode("window"), { matchMedia: () => media }),
  });
  globalThis.getComputedStyle ??= () => ({ getPropertyValue: () => "" });
  globalThis.MutationObserver ??= class { observe() {} };
  globalThis.requestAnimationFrame ??= callback => setTimeout(callback, 0);
  globalThis.cancelAnimationFrame ??= clearTimeout;
  const load = name => import(pathToFileURL(path.join(web, name)).href);
  const { useSlot } = await load("core/slots.js");
  const { createSlice } = await load("core/store.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const exchange = await load("exchange/index.js");
  exchange.init();

  // Each of the three slots holds its part of the exchange.
  assert.deepEqual(useSlot("menu:room").map(part => part.name), ["ExchangeMenuEntry"], "the room menu");
  assert.deepEqual(useSlot("settings").map(part => part.name), ["ExchangeSetting"], "Settings");
  assert.deepEqual(useSlot("banner").map(part => part.name), ["ExchangeBanner"], "the banner");

  // What each part draws, by the chat that is open. The kind of the open room comes from its snapshot first and from
  // the list after it, as the row in the chat list reads it; the settings section follows the list alone.
  const sessions = createSlice("sessions", []);
  const activeId = createSlice("activeId", null);
  const rooms = createSlice("rooms", {});
  const chat = { id: "rivet", label: "Rivet", kind: "session" };
  const localRoom = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
  const sharedRoom = { id: "annex", label: "Annex", kind: "room", form: "group", room_kind: "shared" };
  const cases = [
    ["no chat", [], null, null, [false, false, false]],
    ["a session chat", [chat], "rivet", null, [false, false, false]],
    ["a session that carries a room kind", [{ id: "scout", label: "Scout", kind: "session", room_kind: "shared" }],
      "scout", null, [false, false, false]],
    ["a local room", [localRoom], "desk", null, [false, false, false]],
    ["a shared room", [sharedRoom], "annex", null, [true, true, true]],
    ["the list says shared and the snapshot of the open room says local", [sharedRoom], "annex",
      { annex: { room: { kind: "local" } } }, [false, true, false]],
    ["the list says local and the snapshot of the open room says shared", [{ ...sharedRoom, room_kind: "local" }],
      "annex", { annex: { room: { kind: "shared" } } }, [true, false, true]],
  ];
  for (const [step, rows, chosen, snapshot, expected] of cases) {
    sessions.update(() => rows);
    activeId.update(() => chosen);
    rooms.update(() => snapshot ?? {});
    const drawn = slot => useSlot(slot).filter(part => {
      const host = new FakeNode("div");
      render(html`<${part} />`, host);
      return host.firstChild !== null;
    }).length > 0;
    assert.deepEqual(["menu:room", "settings", "banner"].map(drawn), expected, step);
  }
  await settle();
});

test("the page's module list starts the exchange folder, so the page calls its init", async () => {
  // A copy of web/, because modules.js and the slices it creates exist once for each page, and the table above owns
  // its own. This imports the real list and checks the exchange folder is in it. Without the import line the list
  // holds no exchange; without the list entry the page never starts it. Either change turns this red.
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-exchange-list-"));
  try {
    fs.cpSync(web, folder, { recursive: true });
    fs.writeFileSync(path.join(folder, "package.json"), '{"type": "module"}');
    const media = Object.assign(new FakeNode("media"), { matches: false });
    Object.assign(globalThis, {
      document: fakeDocument([
        ["nav", "session-list"], ["nav", "mobile-session-list"], ["dialog", "session-drawer"], ["aside", "session-rail"],
        ["button", "open-sessions"], ["div", "events"], ["button", "clear-recovered-drafts"],
        ["dialog", "text-size-dialog"], ["dialog", "theme-dialog"], ["div", "menu-anchor"], ["span", "usage"],
        ["span", "title-trophies"],
      ]),
      localStorage: memoryStorage(),
      window: Object.assign(new FakeNode("window"), { matchMedia: () => media }),
    });
    globalThis.getComputedStyle ??= () => ({ getPropertyValue: () => "" });
    globalThis.MutationObserver ??= class { observe() {} };
    globalThis.requestAnimationFrame ??= callback => setTimeout(callback, 0);
    globalThis.cancelAnimationFrame ??= clearTimeout;
    const load = name => import(pathToFileURL(path.join(folder, name)).href);
    const { modules } = await load("modules.js");
    const exchange = await load("exchange/index.js");
    assert.ok(modules.includes(exchange), "the module list starts the exchange folder");
  } finally {
    fs.rmSync(folder, { recursive: true, force: true });
  }
});

test("the page loads the exchange module under the real security header, and a local room draws nothing of it", async () => {
  const sessions = [{ id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }];
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 720 } });
    const problems = [];
    const served = [];
    page.on("pageerror", error => problems.push(`pageerror: ${error.message}`));
    page.on("console", message => {
      if (/content security policy|refused to/i.test(message.text())) problems.push(`console: ${message.text()}`);
    });
    page.on("request", request => {
      const url = new URL(request.url());
      if (!url.href.startsWith(`${origin}/`)) problems.push(`A request to ${request.url()}`);
    });
    page.on("response", response => {
      const { pathname } = new URL(response.url());
      if (pathname.startsWith("/exchange/")) served.push([pathname, response.status()]);
    });
    await page.addInitScript(() => {
      window.cspViolations = [];
      document.addEventListener("securitypolicyviolation", event =>
        window.cspViolations.push(`${event.violatedDirective} ${event.blockedURI}`));
      // The stream of the room is not opened for real; the page only needs its URL.
      window.streams = [];
      window.EventSource = class extends EventTarget {
        constructor(url) { super(); this.url = url; window.streams.push(this); }
        close() {}
      };
    });
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/") {
        return route.fulfill({ path: path.join(web, "index.html"), contentType: "text/html",
          headers: { "Content-Security-Policy": policy } });
      }
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions } });
      if (pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: 1, last_seq: 0, member_count: 2, paused: false, muted: false } });
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=desk`);
    // The local room is open, so its view has asked for its stream.
    await page.waitForFunction(() => window.streams.some(stream => stream.url === "/api/room/events?room=desk"));

    // The page asked for the module and for its stylesheet, and the server answered both, and the module filled its
    // three slots.
    assert.deepEqual(served.sort(), [["/exchange/exchange.css", 200], ["/exchange/index.js", 200]],
      "the server answered the module and the stylesheet");
    const parts = await page.evaluate(async () => {
      const { useSlot } = await import("/core/slots.js");
      return ["menu:room", "settings", "banner"].map(slot => useSlot(slot).map(part => part.name));
    });
    assert.ok(parts[0].includes("ExchangeMenuEntry"), "the room menu slot");
    assert.ok(parts[1].includes("ExchangeSetting"), "the settings slot");
    assert.ok(parts[2].includes("ExchangeBanner"), "the banner slot");

    // The local room draws nothing of the exchange: not above the room, not in its menu and not in Settings.
    assert.equal(await page.locator(".exchange-note").count(), 0);
    await page.locator("#open-menu").click();
    assert.equal(await page.getByRole("menuitem", { name: "Exchange", exact: true }).count(), 0);
    await page.keyboard.press("Escape");
    await page.locator("#rail-settings").click();
    const dialog = page.locator("#settings-dialog[open]");
    await dialog.waitFor();
    assert.equal(await dialog.getByText("Exchange", { exact: true }).count(), 0);

    assert.deepEqual(await page.evaluate(() => window.cspViolations), []);
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
});
