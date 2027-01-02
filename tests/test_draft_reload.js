// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// No typed text is lost when the sign-in ends or when a chat leaves the list. Every route is answered here, and no request
// leaves the test. Every name and every text is invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const vm = require("node:vm");
const { declarations, moduleScript, serveApp } = require("./web_source.js");

const origin = "http://localhost";
const POST = "parlor-room:room-post:desk";
const chat = label => ({ id: label.toLowerCase(), label, provider: "codex", kind: "session", send: true, approvals: true });
const [rivet, moss, kite] = ["Rivet", "Moss", "Kite"].map(chat);
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const first = { id: "e1", kind: "message", role: "assistant", text: "Hello, I am here.", timestamp: 1797724800 };
const snapshot = (extra = {}) => ({ status: "Connected", send: true, generation: "gen-1", events: [first], pending: [], ...extra });
const roomSnapshot = (extra = {}) => ({
  room: { id: "desk", label: "Desk", kind: "local" }, room_generation: "room-1",
  members: [], messages: [], earlier: null, images: {}, policy: { may_send: true }, ...extra,
});

// `server.signedIn` false refuses every request. Until then a message to a chat or to a room is not taken unless `acceptSend` is set.
async function withPage(run) {
  const { chromium } = require("playwright");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 740 } });
    const server = { signedIn: true, acceptSend: false, sessions: [rivet, moss, kite, desk] };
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
      if (pathname === "/api/me" && server.me && server.signedIn) return route.fulfill({ json: server.me });
      // By default the site has no passkeys and no route for the person.
      if (pathname === "/api/me" || pathname.startsWith("/api/passkey/")) return route.fulfill({ status: 404, json: { error: "none" } });
      if (!server.signedIn) return route.fulfill({ status: 401, json: { error: "unauthorized" } });
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: server.sessions } });
      if (pathname === "/api/room/summary" && server.deleted) return route.fulfill({ status: 410, json: { error: "room_deleted" } });
      if (pathname === "/api/send") return route.fulfill(server.acceptSend ? { json: { ok: true, delivery: "confirmed" } } : { status: 409, json: { error: "refused" } });
      if (pathname === "/api/room/send") return route.fulfill(server.acceptSend ? { json: { ok: true } } : { status: 422, json: { error: "invalid_message" } });
      return route.fulfill({ status: 404, json: { error: "none" } });
    });
    const open = async id => {
      const page = await context.newPage();
      const tab = {
        page,
        field: page.locator("#message"),
        roomField: page.locator(".room .composer textarea"),
        ready: name => page.waitForFunction(value => window.testStream?.address.endsWith(`=${value}`), name),
        emit: data => page.evaluate(value => {
          window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) }));
        }, data),
        choose: async name => {
          await page.evaluate(value => { window.location.hash = `s=${value}`; }, name);
          await tab.ready(name);
          await tab.emit(name === "desk" ? roomSnapshot() : snapshot());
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
      await tab.emit(id === "desk" ? roomSnapshot() : snapshot());
      return tab;
    };
    await run({ server, open, context });
  } finally {
    await browser.close();
  }
}

// Each opening gets its own session map and stream. Only browser storage survives.
function openChat(localStorage, generation) {
  const sent = [];
  const listeners = {};
  const env = {
    localStorage, crypto, active: rivet, states: new Map(), message: { focus() {} },
    document: {}, source: null, setTimeout() {}, clearTimeout() {},
    renderFooter() {}, renderSessions() {}, renderEvents() {}, showOwnMessage() {}, emptyOutbox() {},
    addToOutbox: (_, text) => sent.push(text),
    EventSource: class { addEventListener(name, fn) { listeners[name] = fn; } },
  };
  vm.runInNewContext(moduleScript("lib/device-prefs.js") + "\n" + declarations([
    "newSessionState", "connectSession", "STALL_MS", "editDraft", "sendMessage", "sendBlockReason",
    "keepStaleDraft", "STALE_DRAFT", "STALE_DRAFT_KEPT",
  ]), env);
  const state = env.newSessionState(rivet.id);
  env.states.set(rivet.id, state);
  env.message.value = state.draft;
  env.connectSession();
  if (generation) listeners.snapshot({ data: JSON.stringify(snapshot({ generation, events: [{ ...first, id: generation }] })) });
  return {
    type(text) { env.message.value = text; env.editDraft(); },
    send: env.sendMessage, field: env.message, sent,
  };
}

for (const [name, generation, newer, original = "first"] of [
  ["same conversation", "first"],
  ["changed conversation", "second"],
  ["no original snapshot", "first", undefined, null],
  ["another tab edits", "first", "New question"],
  ["another tab rewrites the same text", "first", "Question"],
  ["another tab edits before confirmation", "second", "New question"],
]) {
  test(`saved chat draft after reload with ${name}`, () => {
    const data = new Map();
    const storage = {
      getItem: name => data.get(name) ?? null,
      setItem: (name, value) => data.set(name, value),
      removeItem: name => data.delete(name),
    };
    openChat(storage, original).type("Question");
    const tab = openChat(storage, generation);
    if (newer) {
      const other = openChat(storage, generation);
      other.type("Editing");
      other.type(newer);
    }
    if (generation !== original) {
      tab.send();
      assert.deepEqual(tab.sent, []);
      assert.equal(tab.field.value, "Question");
    }
    tab.send();
    assert.deepEqual(tab.sent, ["Question"]);
    assert.equal(openChat(storage, generation).field.value, newer ?? "");
  });
}

const upgrades = [
  { name: "matching tab", expected: "First" },
  { name: "newer browser edit", edit: "Second", expected: "Second" },
  { name: "missing tab owner", owner: null, expected: "" },
  { name: "changed tab owner", owner: "moss", expected: "" },
  { name: "failed write and retry", fail: true, expected: "First" },
];

for (const { name, owner = "kite", edit, fail, expected } of upgrades) {
  test(`chat draft after an update with a ${name}`, async () => {
    await withPage(async ({ server, open }) => {
      server.me = { account: "kite", role: "owner", revision: 1, capabilities: ["read", "write", "administer"] };
      const { page, field, ready, emit } = await open("rivet");
      const reload = async () => {
        await page.reload();
        await ready("rivet");
        await emit(snapshot());
      };
      if (edit) await field.fill(edit);
      await page.evaluate(({ owner, edit, fail }) => {
        if (!edit) localStorage.clear();
        if (owner) sessionStorage.setItem("parlor-room-whose", JSON.stringify([owner, "owner", 1]));
        else sessionStorage.removeItem("parlor-room-whose");
        sessionStorage.setItem("parlor-room:draft:rivet", "First");
        if (fail) sessionStorage.setItem("failOnce", "yes");
      }, { owner, edit, fail });
      if (fail) {
        await page.addInitScript(() => {
          if (!sessionStorage.getItem("failOnce")) return;
          sessionStorage.removeItem("failOnce");
          const save = Storage.prototype.setItem;
          Storage.prototype.setItem = function (name, value) {
            if (this === localStorage && name === "parlor-room:draft:rivet") throw new DOMException("", "QuotaExceededError");
            save.call(this, name, value);
          };
        });
        await reload();
        assert.equal(await page.evaluate(() => sessionStorage.getItem("parlor-room:draft:rivet")), "First");
      }
      await reload();
      assert.equal(await field.inputValue(), expected);
      assert.equal(await page.evaluate(() => sessionStorage.getItem("parlor-room:draft:rivet")), null);
      if (expected) {
        if (!edit) {
          // The old tab stored only text, so the first press must keep it for review.
          await field.press("Enter");
          assert.equal(await field.inputValue(), expected);
        }
        server.acceptSend = true;
        const sent = page.waitForResponse(response => response.url() === `${origin}/api/send` && response.ok());
        await field.press("Enter");
        await sent;
        await page.waitForFunction(() => document.getElementById("message").value === "");
        await reload();
        assert.equal(await field.inputValue(), "");
      }
    });
  });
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
    await page.locator("#rail-settings").click();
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

test("a typed text stays when the tab storage is empty, and goes when emptied, sent or its room is deleted", async () => {
  await withPage(async ({ server, open }) => {
    const first = await open("rivet");
    await first.field.fill("Chat stays");
    await first.choose("desk");
    await first.roomField.fill("Room stays");
    await first.page.close();

    // A fresh tab has empty sessionStorage (as when an installed app opens again).
    const reopened = await open("rivet");
    assert.equal(await reopened.page.evaluate(() => sessionStorage.length), 0);
    assert.equal(await reopened.field.inputValue(), "Chat stays");
    await reopened.choose("desk");
    await reopened.page.waitForFunction(() => document.querySelector(".room .composer textarea")?.value === "Room stays");

    // Emptying and sending both remove their saved copies, in a chat and in a room.
    await reopened.roomField.fill("");
    server.acceptSend = true;
    await reopened.choose("rivet");
    await reopened.field.press("Enter");
    await reopened.page.waitForFunction(() => document.getElementById("message").value === "");
    await reopened.page.close();

    const afterClear = await open("rivet");
    assert.equal(await afterClear.field.inputValue(), "");
    await afterClear.field.fill("Drop chat");
    await afterClear.field.fill("");
    await afterClear.choose("desk");
    assert.equal(await afterClear.roomField.inputValue(), "");
    await afterClear.roomField.fill("Send room");
    await afterClear.roomField.press("Enter");
    await afterClear.page.waitForFunction(() => document.querySelector(".room .composer textarea")?.value === "");
    assert.deepEqual(await afterClear.page.evaluate(() => Object.keys(localStorage).filter(name => name.includes("draft"))), []);

    // A room that only left the list keeps its saved draft. A deleted one loses it, also while another chat is open.
    await afterClear.roomField.fill("Gone with room");
    await afterClear.choose("rivet");
    const saved = () => afterClear.page.evaluate(() => Object.keys(localStorage).filter(name => name.includes("draft")));
    server.sessions = [rivet, moss, kite];
    await afterClear.refresh();
    await afterClear.page.waitForTimeout(200);
    assert.equal((await saved()).length, 1);
    server.sessions = [rivet, moss, kite, desk];
    await afterClear.refresh();
    server.sessions = [rivet, moss, kite];
    server.deleted = true;
    await afterClear.refresh();
    await afterClear.page.waitForFunction(() => !Object.keys(localStorage).some(name => name.includes("draft")));
  });
});

test("two windows keep what each shows, and a new window gets the last write", async () => {
  await withPage(async ({ open }) => {
    const one = await open("rivet");
    const two = await open("rivet");
    await one.field.fill("From one");
    assert.equal(await two.field.inputValue(), "", "no live copy between windows");
    await two.field.fill("From two");
    assert.equal(await one.field.inputValue(), "From one");
    await one.choose("moss");
    await one.choose("rivet");
    assert.equal(await one.field.inputValue(), "From one");

    await one.choose("desk");
    await two.choose("desk");
    await one.roomField.fill("Room one");
    assert.equal(await two.roomField.inputValue(), "", "no live copy in a room");
    await two.roomField.fill("Room two");
    assert.equal(await one.roomField.inputValue(), "Room one");
    await one.choose("rivet");
    await one.choose("desk");
    assert.equal(await one.roomField.inputValue(), "Room one");

    const three = await open("rivet");
    assert.equal(await three.field.inputValue(), "From two");
    await three.choose("desk");
    await three.page.waitForFunction(() => document.querySelector(".room .composer textarea")?.value === "Room two");
  });
});

test("opening without a valid sign-in removes all saved drafts and keeps device prefs", async () => {
  await withPage(async ({ server, open, context }) => {
    const tab = await open("rivet");
    await tab.field.fill("Chat text");
    await tab.choose("desk");
    await tab.roomField.fill("Room text");
    await tab.page.evaluate(() => { localStorage.setItem("parlor-room-text-size", "large"); });
    await tab.page.close();

    server.signedIn = false;
    const page = await context.newPage();
    await page.goto(`${origin}/`);
    await page.locator("#events .empty").waitFor();
    assert.equal(await page.locator("#recovered-drafts li").count(), 0);
    assert.deepEqual(await page.evaluate(() => Object.keys(localStorage).filter(name => name.includes("draft"))), []);
    assert.equal(await page.evaluate(() => localStorage.getItem("parlor-room-text-size")), "large");
  });
});
