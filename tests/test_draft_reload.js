// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// No typed text is lost when the sign-in ends or when a chat leaves the list, and a held sending key presses once. Every
// route is answered here, and no request leaves the test. Every name and every text is invented.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const { pathToFileURL } = require("node:url");
const { declarations, moduleScript, serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const POST = "parlor-room:room-post:desk";
const chat = label => ({ id: label.toLowerCase(), label, provider: "codex", kind: "session", send: true, approvals: true });
const [rivet, moss, kite] = ["Rivet", "Moss", "Kite"].map(chat);
// A chat whose provider takes one line: no key adds a line in it (composer/box.js, controls.multiline).
const pebble = { ...chat("Pebble"), multiline: false };
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const first = { id: "e1", kind: "message", role: "assistant", text: "Hello, I am here.", timestamp: 1797724800 };
const snapshot = (extra = {}) => ({ status: "Connected", send: true, generation: "gen-1", events: [first], pending: [], ...extra });
const roomSnapshot = (extra = {}) => ({
  room: { id: "desk", label: "Desk", kind: "local" }, room_generation: "room-1",
  members: [], messages: [], earlier: null, images: {}, policy: { may_send: true }, ...extra,
});

// `server.signedIn` false refuses every request. Until then a message to a chat or to a room is not taken unless `acceptSend` is set.
async function withPage(run, touch = false) {
  const { chromium } = require("playwright");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({
      viewport: touch ? { width: 390, height: 844 } : { width: 1280, height: 740 },
      hasTouch: touch,
    });
    const server = { signedIn: true, acceptSend: false, sessions: [rivet, moss, kite, desk], sends: [] };
    await context.addInitScript(() => {
      // The page asks only when the test says so.
      window.setInterval = () => 0;
      // Every route here is answered by the test, and no request leaves it. The page still reads the browser's network
      // state before every send (put in composer/ui-composer.js, putAttached in composer/ui-composer-parts.js): on a
      // machine without a network the state can be "offline", and the page would then never send at all. The state of
      // the machine must not decide what this file tests (tests/test_chat_files.js does the same).
      Object.defineProperty(navigator, "onLine", { get: () => true });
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
      if (pathname === "/api/send") {
        server.sends.push(route.request().postDataJSON());
        return route.fulfill(server.acceptSend ? { json: { ok: true, delivery: "confirmed" } } : { status: 409, json: { error: "refused" } });
      }
      if (pathname === "/api/room/send") {
        server.sends.push(route.request().postDataJSON());
        return route.fulfill(server.acceptSend ? { json: { ok: true } } : { status: 422, json: { error: "invalid_message" } });
      }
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

// A browser store this Node process can stand in for: the page reads the two stores by their global names.
const memoryStorage = (entries = []) => {
  const values = new Map(entries);
  return {
    get length() { return values.size; },
    key: index => [...values.keys()][index] ?? null,
    getItem: name => values.has(name) ? values.get(name) : null,
    setItem: (name, value) => values.set(name, String(value)),
    removeItem: name => values.delete(name),
    clear: () => values.clear(),
  };
};

// The identity page, loaded from its own files: the tab draft moves to the browser store only when both stores name
// the person. A missing import or a reversed condition stops the move, and the answer below shows it.
test("the page moves the tab draft into the browser store when it loads", async () => {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-room-me-"));
  fs.writeFileSync(path.join(folder, "package.json"), '{"type": "module"}');
  for (const name of ["core", "lib", "vendor"]) fs.cpSync(path.join(web, name), path.join(folder, name), { recursive: true });
  const WHO = JSON.stringify(["kite", "owner", 1]);
  const local = memoryStorage();
  const session = memoryStorage([["parlor-room-whose", WHO], ["parlor-room:draft:rivet", "First"]]);
  globalThis.localStorage = local;
  globalThis.sessionStorage = session;
  const ask = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: true, status: 200,
    json: async () => ({ account: "kite", role: "owner", revision: 1, capabilities: ["read", "write", "administer"] }) });
  try {
    const { loadMe } = await import(pathToFileURL(path.join(folder, "core/me.js")).href);
    await loadMe();
    assert.equal(local.getItem("parlor-room:draft:rivet"), "First", "the tab draft moves to the browser store");
    assert.equal(session.getItem("parlor-room:draft:rivet"), null);
    assert.equal(session.getItem("parlor-room-whose"), WHO);
    assert.equal(local.getItem("parlor-room-whose"), WHO);
  } finally {
    globalThis.fetch = ask;
    delete globalThis.localStorage;
    delete globalThis.sessionStorage;
    fs.rmSync(folder, { recursive: true, force: true });
  }
});

// The two page modules call the draft helpers by name: the session list reads and saves chat drafts, the identity page
// moves the tab copies. An import that loses one of them breaks the page at its first load.
test("the page modules import the draft helpers they call", () => {
  const namesOf = (file, from) => {
    const source = fs.readFileSync(path.join(web, file), "utf8");
    const found = source.match(new RegExp(`import \\{([^}]*)\\} from "${from}";`));
    return found ? found[1].split(",").map(name => name.trim()) : [];
  };
  const sessions = namesOf("sessions/ui-sessions.js", "../lib/device-prefs.js");
  for (const name of ["clearDrafts", "readChatDraft", "saveChatDraft", "savedRoomDrafts"]) {
    assert.ok(sessions.includes(name), `the session list imports ${name}`);
  }
  assert.ok(namesOf("core/me.js", "../lib/device-prefs.js").includes("moveChatDrafts"), "the identity page imports moveChatDrafts");
});

// The old names of the draft store keep their promise for chats: the text comes back as text, and the record stays
// inside the storage. A broken record shows nothing. The real module, loaded as the page loads it.
test("the old draft names keep the chat text, and the record stays out of the box", async () => {
  const { readDraft, saveDraft } = await import(pathToFileURL(path.join(web, "lib/device-prefs.js")).href);
  const storage = memoryStorage();
  const words = '{"looks": "like JSON"}';
  saveDraft("rivet", words, false, storage);
  const raw = storage.getItem("parlor-room:draft:rivet");
  assert.ok(raw.startsWith("\0draft:1:"), "the chat draft is saved as a record");
  assert.equal(JSON.parse(raw.slice("\0draft:1:".length)).text, words);
  assert.equal(readDraft("rivet", false, storage), words);
  saveDraft("rivet", "", false, storage);
  assert.equal(storage.getItem("parlor-room:draft:rivet"), null);
  assert.equal(readDraft("rivet", false, storage), "");
  // A record that is broken shows nothing: not its text, and not the metadata of the record.
  storage.setItem("parlor-room:draft:rivet", "\0draft:1:{\"text\": 7}");
  assert.equal(readDraft("rivet", false, storage), "", "a broken record leaves the box empty");
});

// A state of one chat, as the page makes it: the same environment the reload tests below run.
const draftState = (storage, names) => {
  const env = {
    localStorage: storage, crypto, states: new Map(), active: rivet, message: { value: "" },
    document: {}, source: null, setTimeout() {}, clearTimeout() {},
    renderFooter() {}, renderSessions() {}, renderEvents() {}, showOwnMessage() {}, emptyOutbox() {},
    addToOutbox() {}, EventSource: class { addEventListener() {} },
  };
  vm.runInNewContext(moduleScript("lib/device-prefs.js") + "\n" + declarations(names), env);
  return env;
};

// A saved draft comes back with its text, and with the generation the record carries. Older pages saved plain text:
// its generation stays unknown, so the normal Send check asks for confirmation.
test("a saved draft restores its text, and its generation when the record carries one", () => {
  const storage = memoryStorage();
  const env = draftState(storage, ["newSessionState"]);
  env.saveChatDraft("rivet", "Recorded words", "gen-9", undefined, storage);
  const recorded = env.newSessionState("rivet");
  assert.equal(recorded.draft, "Recorded words");
  assert.equal(recorded.draftGeneration, "gen-9");
  storage.setItem("parlor-room:draft:moss", "Old words");
  const plain = env.newSessionState("moss");
  assert.equal(plain.draft, "Old words");
  assert.equal(plain.draftGeneration, undefined);
});

// One tab keeps the writes it owns and yields the others': a generation change re-saves only while it owns the write,
// an emptied box removes only its own record, an edit takes the write again, and a state the sign-out dropped saves
// nothing.
test("the draft of one tab keeps the writes it owns, and yields the others'", () => {
  const storage = memoryStorage();
  const env = draftState(storage, ["newSessionState"]);
  const state = env.newSessionState("rivet");
  env.states.set("rivet", state);
  state.generation = "gen-1";
  state.draftGeneration = "gen-1";
  state.draft = "Words";
  const first = storage.getItem("parlor-room:draft:rivet");
  assert.ok(first, "typing saves the draft");
  assert.equal(state.draftSaved, true);
  // A generation change re-saves the text with the new generation, while it owns the write.
  state.draftGeneration = "gen-2";
  const second = storage.getItem("parlor-room:draft:rivet");
  assert.notEqual(second, first);
  assert.equal(JSON.parse(second.slice("\0draft:1:".length)).generation, "gen-2");
  // Another tab's write stays, also when the generation changes or the box empties.
  env.saveChatDraft("rivet", "Other words", "gen-1", undefined, storage);
  const other = storage.getItem("parlor-room:draft:rivet");
  state.draftGeneration = "gen-3";
  assert.equal(storage.getItem("parlor-room:draft:rivet"), other);
  state.draft = "";
  assert.equal(storage.getItem("parlor-room:draft:rivet"), other);
  // An edit takes the write again.
  state.draft = "Words again";
  const held = storage.getItem("parlor-room:draft:rivet");
  assert.ok(held);
  // A state the sign-out dropped saves nothing.
  env.states.delete("rivet");
  state.draft = "Late words";
  assert.equal(storage.getItem("parlor-room:draft:rivet"), held);
});

// A message the server refuses with a sentence comes back into the box. Its text becomes the draft of the conversation
// it was sent to, and the box keeps it after a reload: without the draft write, only the visible field holds it.
test("a message that comes back to the box becomes its draft with the conversation it was sent to", () => {
  const storage = memoryStorage();
  const env = draftState(storage, ["newSessionState", "backToBox"]);
  const state = env.newSessionState("rivet");
  env.states.set("rivet", state);
  state.generation = "gen-1";
  state.draftGeneration = "gen-1";
  state.draft = "Words\nagain";
  // The send took the text out of the box, and the server refused it.
  env.message.value = "Words\nagain";
  state.draft = "";
  env.message.value = "";
  const copy = { text: "Words\nagain", generation: "gen-2" };
  state.outbox = [copy];
  assert.equal(env.backToBox(rivet, state, copy, "The agent takes one line."), true);
  assert.equal(state.draft, "Words\nagain");
  assert.equal(env.message.value, "Words\nagain");
  assert.deepEqual(state.outbox, []);
  const raw = storage.getItem("parlor-room:draft:rivet");
  assert.ok(raw, "the text comes back as the saved draft");
  const record = JSON.parse(raw.slice("\0draft:1:".length));
  assert.equal(record.text, "Words\nagain");
  assert.equal(record.generation, "gen-2");
});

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

for (const [id, otherId, fieldName] of [
  ["rivet", "desk", "field"],
  ["desk", "rivet", "roomField"],
]) {
  for (const saved of ["", "Earlier draft"]) {
    test(`${id} warns when saving over ${saved ? "a saved draft" : "an empty draft"} fails`, async () => {
      await withPage(async ({ open }) => {
        const tab = await open(id);
        const { page } = tab;
        const field = tab[fieldName];
        const warning = page.locator(".composer").getByText(/copy.*(closing|reload)/i);
        if (saved) await field.fill(saved);
        await page.evaluate(() => {
          const set = Storage.prototype.setItem;
          Storage.prototype.setItem = function (name, value) {
            if (window.refuseDraftWrite && this === localStorage && name.includes("draft:")) {
              throw new DOMException("Storage is full", "QuotaExceededError");
            }
            return set.call(this, name, value);
          };
          window.refuseDraftWrite = true;
        });
        await field.fill("Unsaved edit");
        await warning.waitFor({ timeout: 3000 });
        await tab.choose(otherId);
        await warning.waitFor({ state: "hidden" });
        await tab.choose(id);
        await warning.waitFor({ timeout: 3000 });
        assert.equal(await field.inputValue(), "Unsaved edit");

        await page.evaluate(() => { window.refuseDraftWrite = false; });
        await field.fill("Latest saved edit");
        await warning.waitFor({ state: "hidden" });
        await page.close();

        const reopened = await open(id);
        assert.equal(await reopened[fieldName].inputValue(), "Latest saved edit");
        assert.equal(await reopened.page.locator(".composer").getByText(/copy.*(closing|reload)/i).count(), 0);
      });
    });
  }
}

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

// A synthetic repeat has no default action, so cancellation shows whether the box leaves line breaks to the browser.
function held(field, init = {}, times = 3) {
  return field.evaluate((node, { init, times }) => {
    const stopped = [];
    for (let count = 0; count < times; count += 1) {
      const event = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true, ...init });
      // `repeat` is no part of the dictionary of the constructor in every browser, so it stands on the event itself.
      Object.defineProperty(event, "repeat", { value: true, configurable: true });
      node.dispatchEvent(event);
      stopped.push(event.defaultPrevented);
    }
    return { stopped, text: node.value };
  }, { init, times });
}

test("a held sending key presses once: the warning of a changed conversation takes the first press", async () => {
  // The sending key of each device, the key that adds a line on the same device, and a chat that takes one line.
  // `stopped` says what the box does with a repeat of that key: false when the key is the browser's, and true when the
  // box stops it, which it does in a chat of one line, where no key adds a line. `hint` is what the Enter key of the
  // screen is called: it says "enter" where Enter makes a line.
  const cases = [
    ["a mouse", null, { shiftKey: true }, false, false, "send", rivet],
    ["a touch device", "Control", {}, true, false, "enter", rivet],
    ["a finger and Cmd", "Meta", {}, true, false, "enter", rivet],
    ["a chat of one line", null, { shiftKey: true }, false, true, "send", pebble],
  ];
  for (const [name, modifier, other, finger, stopped, hint, entry] of cases) {
    await withPage(async ({ server, open }) => {
      if (entry !== rivet) server.sessions = [entry, rivet, moss, kite, desk];
      const tab = await open(entry.id);
      const { page, field } = tab;
      const label = () => field.getAttribute("enterkeyhint");
      for (let round = 0; (await label()) !== hint && round < 200; round += 1) await page.waitForTimeout(5);
      assert.equal(await label(), hint, name);
      await field.fill("Words of before");
      // The conversation changes while the text is in the box, so the first press of the sending key keeps the draft.
      await tab.emit(snapshot({ generation: "gen-2", events: [] }));
      assert.match(await page.locator("#notice").textContent(), /The session changed after you typed this/, name);
      await field.focus();
      if (modifier) await page.keyboard.down(modifier);
      await page.keyboard.down("Enter");
      assert.match(await page.locator("#notice").textContent(), /Draft kept for the conversation shown now/, name);
      // The key is still down. Each repeat of the hold waits for a fresh press: none of them sends, and the text stays.
      for (let count = 0; count < 3; count += 1) await page.keyboard.down("Enter");
      assert.equal(await field.inputValue(), "Words of before", name);
      // A request that a repeat started would be here before the next press.
      await page.waitForTimeout(200);
      assert.deepEqual(server.sends, [], `${name}: the hold sends nothing`);
      await page.keyboard.up("Enter");
      if (modifier) await page.keyboard.up(modifier);
      // The key that adds a line is left to the browser where the box takes lines, and stopped where it takes none.
      assert.deepEqual(await held(field, other), { stopped: [stopped, stopped, stopped], text: "Words of before" },
        `${name}: a repeat of the other key`);
      // A fresh press after the key is free sends the text once.
      await field.focus();
      await page.keyboard.press(modifier ? modifier + "+Enter" : "Enter");
      for (let round = 0; !server.sends.length && round < 200; round += 1) await page.waitForTimeout(5);
      assert.equal(server.sends.length, 1, name);
      assert.equal(server.sends[0].text, "Words of before", name);
    }, finger);
  }
});
