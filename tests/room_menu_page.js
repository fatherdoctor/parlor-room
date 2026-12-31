// The page of a room for the tests of the menu of a face: the test plays the routes, and no request leaves it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const chat = { id: "demo", label: "Demo chat", provider: "claude", kind: "session", send: true, approvals: false };
const [reviewer, planner] = fixture.members;
const members = [{ ...reviewer, running: true, session: "demo" }, { ...planner, running: false, muted: false, session: null }];
const quiet = { ...fixture, turn: null, mute: { members: [] }, removed: [], offers: ["nudge", "mute", "remove", "add"], members };

async function withRoom(run, { snapshot = quiet, answer = () => ({ json: { ok: true } }), viewport = { width: 1280, height: 720 },
  touch = false, colorScheme = "light" } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport, isMobile: touch, hasTouch: touch, colorScheme });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          this.url = url;
          window.testStream = this;
        }

        close() {}
      };
    });
    const acts = [];
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk, chat] } });
      }
      if (/^\/api\/room\/(nudge|mute|remove|add)$/.test(pathname)) {
        const act = [pathname.slice(10), route.request().postDataJSON()];
        acts.push(act);
        return route.fulfill(answer(...act));
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=desk`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await emit(snapshot);
    await page.locator('.feed [data-seq="415"]').waitFor({ state: "attached" });
    const menu = page.locator("dialog.member-menu[open]");
    await run({
      page, emit, acts, menu, items: () => menu.locator("[role=menuitem]").allTextContents(),
      choose: name => menu.getByRole("menuitem", { name, exact: true }).click(),
      says: words => menu.locator("[role=status]", { hasText: words }).waitFor(),
      focused: () => page.evaluate(() => document.activeElement.textContent || document.activeElement.getAttribute("aria-label")),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

module.exports = { desk, chat, members, quiet, withRoom, planner };
