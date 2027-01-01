const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

// The page: two chats, a stream that the test feeds, and a list that counts as the server does. `server` has the number
// of the newest reply by chat, a status by chat, `fail`, which answers a poll of the list in its own way, and `move`,
// which answers a change of the chat order.
async function withChats(server, run) {
  const { newest } = server, asked = [];
  const reply = id => newest[id] && { id: `${id}-${newest[id]}`, at: newest[id] };
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 600 } });
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget { constructor() { super(); window.stream = this; } close() {} };
    });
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
        return { id, label: id, kind: "session", provider: "claude", summary: { status: server.status?.[id] ?? "Connected",
          ...newest[id] && { lastReply: reply(id), ...mark && { newReplies: newest[id] - mark[2] } } } };
      }) } });
    });
    const row = id => page.locator(`#session-list [data-session="${id}"]`);
    const poll = () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await page.goto("http://localhost/#s=rivet");
    await run({
      page, asked, row, poll,
      number: () => row("moss").locator(".unread"),
      refresh: async () => {
        const answered = page.waitForResponse(response => response.url().includes("summary=1"));
        await poll();
        await answered;
      },
      show: async id => {
        await page.waitForFunction(() => window.stream);
        await page.evaluate(last => {
          const line = (_, i) => ({ id: `${i}`, kind: "message", role: "assistant", text: "Hi." });
          const events = Array.from({ length: 30 + last.at }, line);
          const data = JSON.stringify({ status: "Connected", generation: "g", pending: [], last_reply: last, events });
          window.stream.dispatchEvent(new MessageEvent("snapshot", { data }));
        }, reply(id));
      },
    });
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
