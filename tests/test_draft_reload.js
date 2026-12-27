// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// No typed text is lost when the sign-in ends or when a chat leaves the list. Every route is answered here, and no request
// leaves the test. Every name and every text is invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const POST = "parlor-room:room-post:desk";
const chat = label => ({ id: label.toLowerCase(), label, provider: "codex", kind: "session", send: true, approvals: true });
const [rivet, moss, kite] = ["Rivet", "Moss", "Kite"].map(chat);
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const first = { id: "e1", kind: "message", role: "assistant", text: "Hello, I am here.", timestamp: 1797724800 };
const snapshot = (extra = {}) => ({ status: "Connected", send: true, generation: "gen-1", events: [first], pending: [], ...extra });

// `server.signedIn` false refuses every request. Until then a message to a chat or to a room is not taken.
async function withPage(run) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 740 } });
    const server = { signedIn: true, sessions: [rivet, moss, kite, desk] };
    await context.addInitScript(() => {
      // The page asks only when the test says so.
      window.setInterval = () => 0;
      window.EventSource = class extends EventTarget {
        constructor(address) {
          super();
          this.address = address;
          this.readyState = 1;
          window.testStream = this;
        }

        close() {}
      };
    });
    await context.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (!pathname.startsWith("/api/")) return serveApp(route, pathname);
      // A site without passkeys and without the route of the person.
      if (pathname === "/api/me" || pathname.startsWith("/api/passkey/")) return route.fulfill({ status: 404, json: { error: "none" } });
      if (!server.signedIn) return route.fulfill({ status: 401, json: { error: "unauthorized" } });
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: server.sessions } });
      if (pathname === "/api/send") return route.fulfill({ status: 409, json: { error: "refused" } });
      if (pathname === "/api/room/send") return route.fulfill({ status: 422, json: { error: "invalid_message" } });
      return route.fulfill({ status: 404, json: { error: "none" } });
    });
    const open = async id => {
      const page = await context.newPage();
      const tab = {
        page,
        field: page.locator("#message"),
        ready: name => page.waitForFunction(value => window.testStream?.address.endsWith(`=${value}`), name),
        emit: data => page.evaluate(value => {
          window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) }));
        }, data),
        choose: async name => {
          await page.evaluate(value => { window.location.hash = `s=${value}`; }, name);
          await tab.ready(name);
          await tab.emit(snapshot());
        },
        // A message that the server does not take stays in its row.
        refused: async text => {
          await tab.field.fill(text);
          await page.locator("#send").click();
          await page.locator(".receipt .again").waitFor();
        },
        refresh: () => page.evaluate(async () => (await import("/sessions/ui-sessions.js")).refreshSessionSummaries()),
      };
      await page.goto(`${origin}/#s=${id}`);
      await tab.ready(id);
      await page.waitForFunction(() => document.documentElement.dataset.look);
      // The page asks for the list a second time at its start, and drops a question that comes meanwhile.
      await page.waitForLoadState("networkidle");
      await tab.emit(snapshot());
      return tab;
    };
    await run({ server, open });
  } finally {
    await browser.close();
  }
}

// Each way out of a page whose sign-in ended, with an empty box in the open chat. `more` is the text that the way adds.
const WAYS = [
  ["the stream", [], ({ page }) => page.evaluate(() => { window.testStream.dispatchEvent(new Event("error")); })],
  ["the list", [], ({ refresh }) => refresh()],
  ["the order of the chats", [], ({ page }) => page.evaluate(async () => {
    (await import("/core/legacy-dom.js")).upcalls("moveChat").moveChat("kite", "rivet");
  })],
  ["a decision", [], async ({ page, emit }) => {
    await emit(snapshot({ pending: [{ id: "one", summary: "Run a command" }] }));
    await page.waitForTimeout(1100); // A press right after a card came does not count.
    await page.getByRole("button", { name: "Approve" }).click();
  }],
  ["a quick link", [], async ({ page }) => {
    await page.evaluate(() => document.getElementById("open-settings").click());
    await page.locator("#settings-dialog").getByRole("button", { name: "Quick links", exact: true }).click();
    await page.getByLabel("Link name").fill("Handbook");
    await page.getByLabel("Link address").fill("https://example.com/");
    await page.getByRole("button", { name: "Add link" }).click();
  }],
  ["a message", ["Last words"], async ({ page, field }) => {
    await field.fill("Last words");
    await page.locator("#send").click();
  }],
];

for (const [name, more, leave] of WAYS) {
  test(`the sign-in ends at ${name}: the unsent texts of all chats and rooms are offered`, async () => {
    await withPage(async ({ server, open }) => {
      const other = await open("rivet");
      await other.field.fill("Typed in another tab");
      const tab = await open("rivet");
      await tab.refused("Held words");
      // The conversation changes, and its events are not there yet: the message is held.
      await tab.emit(snapshot({ generation: "gen-2", events: [] }));
      await tab.choose("moss");
      await tab.refused("Waiting words");
      await tab.field.fill("Half for Moss");
      await tab.page.evaluate(async () => {
        const [{ sendPost, postsOf }, { writeDraft }] = await Promise.all([import("/room-feed/outbox.js"), import("/composer/box.js")]);
        sendPost("desk", "A room post");
        while (postsOf("desk")[0].state !== "refused") await new Promise(resolve => { setTimeout(resolve, 10); });
        writeDraft("desk", "Half for the room");
      });
      await tab.choose("kite");
      assert.equal(await tab.field.inputValue(), "");

      server.signedIn = false;
      await leave(tab);
      const offered = tab.page.locator("#recovered-drafts li");
      await offered.first().waitFor();
      const expected = ["Held words", "Waiting words", "Half for Moss", "A room post", "Half for the room", ...more].sort();
      assert.deepEqual((await offered.allTextContents()).sort(), expected);
      // A second refusal takes nothing away and adds nothing.
      await tab.page.evaluate(async () => (await import("/sessions/ui-sessions.js")).accessRequired());
      assert.deepEqual((await offered.allTextContents()).sort(), expected);
      assert.ok(await tab.page.evaluate(key => sessionStorage.getItem(key), POST), "the storage of the tab stays");
      assert.equal(await other.field.inputValue(), "Typed in another tab");
    });
  });
}

test("a chat that is hidden and shown again has its text, whether it was open or not", async () => {
  for (const isOpen of [true, false]) {
    await withPage(async ({ server, open }) => {
      const tab = await open("rivet");
      await tab.field.fill("Half a thought");
      if (!isOpen) await tab.choose("moss");
      const row = tab.page.locator('#session-list [data-session="rivet"]');
      server.sessions = [moss, kite, desk];
      await tab.refresh();
      await row.waitFor({ state: "detached" });
      assert.equal(await tab.field.inputValue(), "", "the text shows in no other chat");
      server.sessions = [rivet, moss, kite, desk];
      await tab.refresh();
      await row.waitFor();
      await tab.choose("rivet");
      assert.equal(await tab.field.inputValue(), "Half a thought", `open: ${isOpen}`);
    });
  }
});
