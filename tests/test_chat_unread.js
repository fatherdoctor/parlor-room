const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const url = require("node:url");
const vm = require("node:vm");
const { chromium } = require("playwright");
const { declarations, serveApp, web } = require("./web_source.js");

// The page: two chats, a stream that the test feeds, and a list that counts as the server does. `server` has the number
// of the newest reply by chat, a status by chat, `empty`, the set of chats the host confirmed to hold no reply, `fail`,
// which answers a poll of the list in its own way, and `move`, which answers a change of the chat order. Every window
// of a test stands in one context, so the windows share the storage of the page as the windows of one person do;
// `open` gives another one of them.
async function withChats(server, run) {
  const { newest } = server;
  const reply = id => newest[id] && { id: `${id}-${newest[id]}`, at: newest[id] };
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 600 } });
    await context.addInitScript(() => {
      window.EventSource = class extends EventTarget { constructor() { super(); window.stream = this; } close() {} };
    });
    // One window of the page: its own stream, the marks it asked the list with, and the storage of the context.
    const open = async () => {
      const asked = [];
      const page = await context.newPage();
      await page.route("http://localhost/**", route => {
        const { pathname, searchParams } = new URL(route.request().url());
        if (pathname === "/api/settings/order") return server.move(route);
        if (pathname !== "/api/sessions") return serveApp(route, pathname);
        const marks = searchParams.getAll("seen").map(mark => JSON.parse(mark));
        if (searchParams.has("summary")) {
          asked.push(marks);
          if (server.fail) return server.fail(route);
        }
        return route.fulfill({ json: { site: {}, sessions: Object.keys(newest).map(id => {
          const mark = marks.find(([chat]) => chat === id);
          // As the server does: a chat with a reply names its newest; a chat the host confirmed empty keeps the
          // explicit `lastReply: null`; a chat with no snapshot at all has no `lastReply` field.
          const said = newest[id] ? { lastReply: reply(id), ...mark && { newReplies: newest[id] - mark[2] } }
                     : server.empty?.has(id) ? { lastReply: null } : {};
          return { id, label: id, kind: "session", provider: "claude",
                   summary: { status: server.status?.[id] ?? "Connected", ...said } };
        }) } });
      });
      const row = id => page.locator(`#session-list [data-session="${id}"]`);
      const poll = () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
      await page.goto("http://localhost/#s=rivet");
      return {
        page, asked, row, poll,
        number: () => row("moss").locator(".unread"),
        refresh: async () => {
          const answered = page.waitForResponse(response => response.url().includes("summary=1"));
          await poll();
          await answered;
        },
        // Brings this window to the front: only the window in the light writes its mark.
        raise: () => page.bringToFront(),
        // A snapshot of this window's stream. `last` is the newest message of the agent that it saw and `seen` how
        // many replies of it its transcript holds; the last line of that transcript is the message the mark names.
        show: async (id, last = reply(id), seen = last?.at ?? 0) => {
          await page.waitForFunction(() => window.stream);
          await page.evaluate(([id, last, seen]) => {
            const line = (key, text) => ({ id: key, kind: "message", role: "assistant", text });
            // Thirty lines before the replies, so the conversation is taller than the view.
            const events = [...Array.from({ length: 30 }, (_, index) => line(`${id}-earlier-${index}`, "Hi.")),
              ...Array.from({ length: seen }, (_, index) => line(`${id}-${index + 1}`, "Hi."))];
            const data = JSON.stringify({ status: "Connected", generation: "g", pending: [], last_reply: last, events });
            window.stream.dispatchEvent(new MessageEvent("snapshot", { data }));
          }, [id, last, seen]);
        },
      };
    };
    const front = await open();
    await run({ ...front, open });
  } finally { await browser.close(); }
}

test("a number counts what this device has not shown, and the chat in view at its end clears it", async () => {
  const newest = { rivet: 1, moss: undefined }; // Moss is away: its summary has no `lastReply`.
  await withChats({ newest }, async ({ page, asked, row, number, refresh, show }) => {
    const one = () => number().getByText("1 unread message for you").waitFor({ state: "attached" });
    const mark = () => page.evaluate(() => JSON.parse(localStorage.getItem("parlor-room:chat-seen:moss")).id);
    const scroll = top => page.locator("#history").evaluate((node, to) => { node.scrollTop = to; }, top);
    await refresh(); assert.equal(await page.locator(".unread").count(), 0, "a new device starts at zero");
    newest.moss = 9; await refresh(); await refresh();
    assert.equal(await number().count(), 0, "the history of a chat that was away is not news");
    newest.moss = 10; await refresh(); await one();
    assert.deepEqual(asked.at(-1), [["rivet", "rivet-1", 1], ["moss", "moss-9", 9]]);
    await row("moss").click(); await show("moss");
    await number().waitFor({ state: "detached" });
    await page.reload(); await show("moss"); await refresh();
    assert.equal(await number().count(), 0, "it stays away");
    await scroll(0); newest.moss = 11; await show("moss"); await refresh(); await one();
    assert.equal(await mark(), "moss-10", "scrolled up, the mark stays");
    await scroll(1e6); await number().waitFor({ state: "detached" });
    assert.equal(await mark(), "moss-11");
  });
});

// The list says one of three things about the last reply of a one-to-one chat: the newest reply of a chat that has
// one, an explicit `lastReply: null` of a chat the host confirmed empty, and no field at all while the host holds no
// snapshot. Old history is no news in the two first shapes, and the reply that follows counts once: a mark taken
// from the history keeps the count away, and the empty mark of a confirmed chat lets its first reply through.
test("a chat that was away and a chat confirmed empty start at zero, and their next reply counts once", async () => {
  for (const [what, empty, steps] of [
    // The chat that was away: its history arrives whole, and the reply after it is the news.
    ["a chat that was away", false, [[9, 0], [10, 1]]],
    // The chat the host confirmed empty: its first reply is the news.
    ["a chat the host confirmed empty", true, [[1, 1]]],
  ]) {
    const newest = { rivet: 1, juniper: undefined };
    await withChats({ newest, empty: empty ? new Set(["juniper"]) : undefined },
      async ({ row, refresh }) => {
        const unread = () => row("juniper").locator(".unread");
        await refresh();
        assert.equal(await unread().count(), 0, `${what}: a new device starts at zero`);
        for (const [count, wanted] of steps) {
          newest.juniper = count;
          await refresh();
          if (wanted > 0) {
            await unread().getByText(`${wanted} unread ${wanted > 1 ? "messages" : "message"} for you`)
              .waitFor({ state: "attached" });
          } else {
            await refresh();  // asked with the mark the history just set, the count stays away
            assert.equal(await unread().count(), 0, `${what}: the history that arrived is not news`);
          }
        }
      });
  }
});

// Two windows of one person share the storage of the page, and with it the mark of what was read. A window whose
// stream is behind leaves the mark that another window moved ahead, or the replies that were read count again.
test("an older window does not move the read mark back", async () => {
  // The last reply the window behind saw, and how many replies its transcript holds: one in an older second, the
  // other in the second that the mark of the window in front already holds.
  for (const [what, behind] of [
    ["an older second", { id: "moss-8", at: 9, seen: 8 }],
    ["the same second", { id: "moss-9", at: 10, seen: 9 }],
  ]) {
    const newest = { rivet: 1, moss: undefined }; // Moss is away at the start: the list has its row, and no mark of it.
    await withChats({ newest }, async ({ open, page, row, show }) => {
      const stored = () => page.evaluate(() => JSON.parse(localStorage.getItem("parlor-room:chat-seen:moss")));
      // Asks the list of a window, and waits until the page has drawn the answer. The call resolves once the page has
      // drawn it, and at once when the window is busy with another ask, which coming to the front starts: then this
      // waits and asks again, until an ask of its own has answered.
      const listed = async view => {
        for (const end = Date.now() + 5000; Date.now() < end; ) {
          const from = view.asked.length;
          await view.page.evaluate(async () => (await import("/sessions/ui-sessions.js")).refreshSessionSummaries());
          if (view.asked.length > from) return;
          await new Promise(resolve => setTimeout(resolve, 20));
        }
        assert.fail(`${what}: the window did not ask the list`);
      };
      const mark = { id: "moss-10", at: 10 };
      // The window in front reads two replies of Moss that share a second: the mark follows its transcript.
      await row("moss").click();
      await show("moss", { id: "moss-9", at: 10 }, 9);
      assert.deepEqual(await stored(), { id: "moss-9", at: 10 });
      await show("moss", mark, 10);
      assert.deepEqual(await stored(), mark, "the mark of the window in front is what it has seen");

      // Another window opens with the same storage, and its stream is behind: the reply it offers is older, either in
      // the second or in the order of the transcript.
      const other = await open();
      await other.raise();
      await other.row("moss").click();
      await other.show("moss", behind, behind.seen);
      assert.deepEqual(await stored(), mark, `${what}: the window behind leaves the mark it did not reach`);

      // The switch: what the other window read is not unread again, and a reply that is new counts.
      newest.moss = 10;
      await listed(other);
      assert.equal(await other.number().count(), 0, `${what}: what was read stays read`);
      newest.moss = 11;
      await listed(other);
      await other.number().getByText("1 unread message for you").waitFor({ state: "attached" });

      // The stream of the window behind catches up: it shows the newest reply, its mark moves, and the number goes.
      newest.moss = 12;
      await other.show("moss");
      assert.deepEqual(await stored(), { id: "moss-12", at: 12 }, `${what}: the mark moves when this window reaches it`);
      await other.number().waitFor({ state: "detached" });
    });
  }
});

// The same promise without a browser, on the page's own code: the window function that offers the mark of the open
// chat, and the module that keeps the marks. The window above needs a browser; this one runs the two pieces as they
// are written, on a storage of its own. Each row says what storage holds, what the stream of this window shows (the
// newest reply, the messages of the older part of its transcript and the live ones), the mark that must be there after
// the offer, and whether the offer moved it: a scroll redraws the page only when it did.
test("the mark of a window moves forward only, by the second and by the order of the transcript", async () => {
  const kept = new Map();
  const storage = globalThis.localStorage;
  Object.assign(globalThis, {
    localStorage: { getItem: name => kept.get(name) ?? null, setItem: (name, value) => kept.set(name, String(value)) },
  });
  const { setSeenMark, seenMark } = await import(url.pathToFileURL(path.join(web, "sessions/seen.js")).href);
  const env = {
    active: null, states: new Map(), conversationHistory: { clientHeight: 400 },
    document: { hidden: false, querySelector: () => null }, atEnd: () => true, setSeenMark,
  };
  vm.createContext(env);
  vm.runInContext(declarations(["markShown"]), env);
  const line = id => ({ id, kind: "message", role: "assistant", text: "Hi." });
  try {
    for (const [what, held, shown, wanted, moved] of [
      ["a newer second moves the mark", { id: "moss-9", at: 10 },
        { last: { id: "moss-10", at: 11 }, holds: ["moss-9", "moss-10"] }, { id: "moss-10", at: 11 }, true],
      ["transcript order wins over an earlier time", { id: "moss-9", at: 10 },
        { last: { id: "moss-10", at: 0 }, holds: ["moss-9", "moss-10"] }, { id: "moss-10", at: 0 }, true],
      ["transcript order wins over a later time", { id: "moss-10", at: 10 },
        { last: { id: "moss-9", at: 11 }, holds: ["moss-9", "moss-10"] }, { id: "moss-10", at: 10 }, false],
      ["the first reply replaces an empty mark", { id: "", at: 10 },
        { last: { id: "moss-1", at: 10 }, holds: ["moss-1"] }, { id: "moss-1", at: 10 }, true],
      ["an older second does not", { id: "moss-10", at: 10 },
        { last: { id: "moss-8", at: 9 }, holds: ["moss-8"] }, { id: "moss-10", at: 10 }, false],
      ["the same second, in the order of the transcript", { id: "moss-9", at: 10 },
        { last: { id: "moss-10", at: 10 }, holds: ["moss-8", "moss-9", "moss-10"] }, { id: "moss-10", at: 10 }, true],
      ["the same second, and the message of the mark is among the older ones", { id: "moss-9", at: 10 },
        { last: { id: "moss-10", at: 10 }, older: ["moss-8", "moss-9"], holds: ["moss-10"] },
        { id: "moss-10", at: 10 }, true],
      ["the same second, and the window does not hold that message", { id: "moss-9", at: 10 },
        { last: { id: "moss-10", at: 10 }, holds: ["moss-8"] }, { id: "moss-9", at: 10 }, false],
    ]) {
      kept.clear();
      setSeenMark("moss", held);
      env.active = { id: "moss", kind: "session" };
      const state = { lastReply: shown.last, connection: "connected", found: false };
      if (shown.older) state.older = shown.older.map(line);
      state.events = shown.holds.map(line);
      env.states.set("moss", state);
      assert.equal(env.markShown(), moved, what);
      assert.deepEqual(seenMark("moss"), wanted, what);
    }
  } finally {
    Object.assign(globalThis, { localStorage: storage });
  }
});

for (const [what, fail] of [
  ["a 503", route => route.fulfill({ status: 503, json: { error: "none" } })],
  ["a dropped request", route => route.abort()],
  ["a timeout", () => {}],
]) {
  test(`${what} keeps the unread number, and the list says that it tries again until it is back`, async () => {
    const server = { newest: { rivet: 1, moss: 9 }, status: {} };
    await withChats(server, async ({ page, row, number, poll, refresh, show }) => {
      const unread = count => number().getByText(`${count} unread messages for you`).waitFor({ state: "attached" });
      const dot = (id, state) => row(id).locator(`.status-dot[data-state="${state}"]`);
      const guidance = page.locator('#session-list [role="status"]').filter({ hasText: /again|retry/i });
      await page.waitForFunction(() => localStorage.getItem("parlor-room:chat-seen:moss"));
      await show("rivet");
      server.newest.moss = 11; await refresh(); await unread(2);

      server.fail = fail; await poll();
      await guidance.waitFor({ timeout: 9000 });
      await unread(2);
      assert.equal(await dot("moss", "ready").count(), 1, "a failed list says nothing about the agent");
      await show("rivet");
      assert.equal(await guidance.isVisible(), true, "the stream that works does not take the guidance away");

      server.fail = null; server.newest.moss = 12; await refresh(); await unread(3);
      await guidance.waitFor({ state: "detached" });
      await row("moss").click(); await show("moss");
      await number().waitFor({ state: "detached" });

      server.status.rivet = "Provider unavailable"; await refresh();
      await dot("rivet", "offline").waitFor();
      server.fail = route => route.fulfill({ status: 401, json: { error: "none" } }); await poll();
      await row("moss").waitFor({ state: "detached" });
    });
  });
}

test("moving a chat keeps the guidance of a stale list, and the list that is back keeps a move that failed", async () => {
  const unavailable = route => route.fulfill({ status: 503, json: { error: "none" } });
  const server = { newest: { rivet: 1, moss: 9 }, fail: unavailable };
  await withChats(server, async ({ page, row, poll, refresh }) => {
    const note = hasText => page.locator('#session-list [role="status"]').filter({ hasText });
    const guidance = note(/again|retry/i), failedMove = note(/could not save/i);
    const first = id => page.waitForFunction(chat =>
      document.querySelector("#session-list [data-session]")?.dataset.session === chat, id);
    await poll(); await guidance.waitFor();

    server.move = route => route.fulfill({ json: { order: ["moss", "rivet"] } });
    const saved = page.waitForResponse(response => response.url().endsWith("/api/settings/order"));
    await row("moss").press("Alt+ArrowUp"); await saved; await first("moss");
    assert.equal(await guidance.isVisible(), true, "a move that was saved says nothing about the list");

    server.move = unavailable;
    await row("moss").press("Alt+ArrowDown");
    await failedMove.waitFor();
    assert.equal(await guidance.isVisible(), true, "a move that failed does not take the guidance away");

    server.fail = null; await refresh();
    await guidance.waitFor({ state: "detached" });
    assert.equal(await failedMove.isVisible(), true, "the list that is back says nothing about the move");
  });
});
