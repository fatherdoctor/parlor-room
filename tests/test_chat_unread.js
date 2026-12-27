const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");
test("a number counts what this device has not shown, and the chat in view at its end clears it", async () => {
  const newest = { rivet: 1, moss: undefined }, asked = []; // Moss is away: its summary has no `lastReply`.
  const reply = id => newest[id] && { id: `${id}-${newest[id]}`, at: newest[id] };
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try { // The page: two chats, a stream that the test feeds, and a list that counts as the server does.
    const page = await browser.newPage({ viewport: { width: 1280, height: 600 } });
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget { constructor() { super(); window.stream = this; } close() {} };
    });
    await page.route("http://localhost/**", route => {
      const { pathname, searchParams } = new URL(route.request().url());
      if (pathname !== "/api/sessions") return serveApp(route, pathname);
      const marks = searchParams.getAll("seen").map(mark => JSON.parse(mark));
      if (searchParams.has("summary")) asked.push(marks);
      return route.fulfill({ json: { site: {}, sessions: Object.keys(newest).map(id => {
        const mark = marks.find(([chat]) => chat === id);
        return { id, label: id, kind: "session", provider: "claude", summary: { status: "Connected",
          ...newest[id] && { lastReply: reply(id), ...mark && { newReplies: newest[id] - mark[2] } } } };
      }) } });
    });
    const row = id => page.locator(`#session-list [data-session="${id}"]`);
    const number = () => row("moss").locator(".unread");
    const one = () => number().getByText("1 unread message for you").waitFor({ state: "attached" });
    const mark = () => page.evaluate(() => JSON.parse(localStorage.getItem("parlor-room:chat-seen:moss")).id);
    const scroll = top => page.locator("#history").evaluate((node, to) => { node.scrollTop = to; }, top);
    const refresh = async () => {
      const answered = page.waitForResponse(response => response.url().includes("summary=1"));
      await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
      await answered;
    };
    const show = async () => {
      await page.waitForFunction(() => window.stream);
      await page.evaluate(last => {
        const line = (_, i) => ({ id: `${i}`, kind: "message", role: "assistant", text: "Hi." });
        const events = Array.from({ length: 30 + last.at }, line);
        const data = JSON.stringify({ status: "Connected", generation: "g", pending: [], last_reply: last, events });
        window.stream.dispatchEvent(new MessageEvent("snapshot", { data }));
      }, reply("moss"));
    };
    await page.goto("http://localhost/#s=rivet");
    await refresh(); assert.equal(await page.locator(".unread").count(), 0, "a new device starts at zero");
    newest.moss = 9; await refresh(); await refresh();
    assert.equal(await number().count(), 0, "the history of a chat that was away is not news");
    newest.moss = 10; await refresh(); await one();
    assert.deepEqual(asked.at(-1), [["rivet", "rivet-1", 1], ["moss", "moss-9", 9]]);
    await row("moss").click(); await show();
    await number().waitFor({ state: "detached" });
    await page.reload(); await show(); await refresh();
    assert.equal(await number().count(), 0, "it stays away");
    await scroll(0); newest.moss = 11; await show(); await refresh(); await one();
    assert.equal(await mark(), "moss-10", "scrolled up, the mark stays");
    await scroll(1e6); await number().waitFor({ state: "detached" });
    assert.equal(await mark(), "moss-11");
  } finally { await browser.close(); }
});
