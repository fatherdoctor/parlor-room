// What the tests of the search share: invented chats, a hit, and the page with a fake stream. Run by
// test_search_page.js and test_search_open.js.
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const CHATS = [{ id: "demo", label: "Demo chat", provider: "claude", kind: "session", send: true },
  { id: "other", label: "Kite work", provider: "claude", kind: "session", send: true },
  { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local",
    members: [{ id: "claude-a", session: "other" }] }];
const hit = (chat, id, more = {}) => ({ chat, id, at: null, role: "assistant", before: "the next ", match: "tide",
  after: " comes at noon", timestamp: 1797724800, ...more });
const found = (results, more = false, unread = []) => ({ results, more, unread });
const chatData = { status: "Connected", send: true, generation: "demo", pending: [], events: [] };

// `answer(query)` gives the body of a search, or `{ status }` for a refusal. `asked` holds every search.
async function withPage(run, { width = 1280, hash = "#s=demo", answer = () => found([hit("demo", "one")]), chats = CHATS, me, touch = width < 700, serve } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 800 }, hasTouch: touch, isMobile: touch, locale: "en-US" });
    const asked = [];
    const site = { refused: false };
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          window.testStream = this;
        }

        close() {}
      };
    });
    await page.route(`${origin}/**`, async route => {
      const { pathname, searchParams } = new URL(route.request().url());
      if (site.refused && pathname.startsWith("/api/")) return route.fulfill({ status: 401, json: { error: "Signed out" } });
      if (pathname === "/api/me" && me) return route.fulfill({ json: me });
      if (pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site", links: [{ label: "Tide table", url: "https://example.com/" }] }, sessions: chats } });
      }
      if (pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 2, paused: false, muted: false } });
      }
      if (pathname === "/api/search") {
        const query = { q: searchParams.get("q"), chat: searchParams.get("chat"), time: Date.now() };
        asked.push(query);
        const body = await answer(query);
        return route.fulfill(body.status ? { status: body.status, json: { error: body.error } } : { json: body });
      }
      const own = serve && await serve(pathname, searchParams);
      if (own) return route.fulfill(own.status ? { status: own.status, json: { error: "Refused" } } : { json: own });
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/${hash}`);
    await page.waitForFunction(() => document.querySelector("#rail-search input"));
    await run(page, { asked, site });
  } finally {
    await browser.close();
  }
}

module.exports = { CHATS, chatData, fixture, found, hit, origin, withPage };
