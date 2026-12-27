// What the two tests of the rooms page share: the invented agents and rooms, the page with its stream, and the fake
// that plays the routes of sections 7 and 8 of docs/designs/rooms-from-the-page.md, so that no request leaves a
// test. tests/test_rooms_page.js and tests/test_rooms_page_more.js take them from here and hold their own checks.
// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser. Every name is invented.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const chat = { id: "demo", label: "Demo chat", provider: "claude", kind: "session" };
const WIDTHS = [1280, 360];

const agent = (id, label, state = "ready", line = null) => ({ id, label, handle: id, provider: "claude", state, line });
const rivet = agent("rivet", "Rivet");
const moss = agent("moss", "Moss");
const garden = { id: "r-1a2b3c4d", label: "Garden", revision: 3, agents: ["rivet"] };
const entryOf = ({ id, label, given }) => ({ id, label, kind: "room", form: "group", room_kind: "local", ...(given && { given }) });

function snapshotOf(room, extra = {}) {
  const members = room.agents.map(id => ({ id, handle: id, label: id[0].toUpperCase() + id.slice(1), kind: "live",
    provider: "claude", profile: null, state: "active" }));
  return { ...fixture, messages: [], earlier: null, images: {}, mute: { members: [] }, removed: [], members, ...extra,
    room: { ...fixture.room, id: room.id, label: room.label, needs_mention: members.length !== 1, ...extra.room } };
}

// `refuse(path, body, count)` gives the answer of a request that the fake does not do.
async function withPage(run, { width = 1280, rooms = [], agents = [rivet, moss], chats = [chat], refuse = () => null,
  added = () => ({}), takes = true, site = {} } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 740 } });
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
    const server = { rooms: structuredClone(rooms), chats, agents, posts: [], reads: 0, asked: 0, gone: new Set() };
    const find = id => server.rooms.find(room => room.id === id);
    const does = {
      "/api/rooms": ({ label, agents: ids }) => {
        const room = { id: "r-00000001", label, revision: 1, agents: ids };
        server.rooms.push(room);
        return { status: 201, json: room };
      },
      "/api/rooms/rename": ({ room, label }) => ({ json: Object.assign(find(room), { label, revision: find(room).revision + 1 }) }),
      "/api/rooms/delete": ({ room }) => {
        server.rooms = server.rooms.filter(({ id }) => id !== room);
        server.gone.add(room);
        return { status: 204 };
      },
      "/api/room/add": ({ room, member }) => {
        find(room).agents.push(member);
        return { json: { in_room: true, open_asks: 0, needs_mention: false, ...added(member) } };
      },
      "/api/room/remove": ({ room, member }) => {
        find(room).agents = find(room).agents.filter(id => id !== member);
        return { json: { in_room: false } };
      },
      "/api/room/order": ({ in_order, order }) => ({ json: { policy: { ...fixture.policy, in_order, order } } }),
      // A save carries the room, the revision and only the keys that changed, so the answer keeps the rest of the policy.
      "/api/room/limits": body => {
        const { room, revision, ...changed } = body;
        return { json: { policy: { ...fixture.policy, ...changed } } };
      },
      "/api/room/without-name": ({ without_name }) => ({ json: { policy: { ...fixture.policy, without_name } } }),
      "/api/settings/chat": ({ chat: id, face }) => {
        find(id).given = face ? { face } : {};
        return { json: { chat: id, agent: null, given: find(id).given } };
      },
    };
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") {
        server.reads += 1;
        return route.fulfill({ json: { site: { name: "Example site", ...site }, sessions: [...server.chats, ...server.rooms.map(entryOf)] } });
      }
      if (pathname === "/api/room/summary" && server.gone.has(new URL(route.request().url()).searchParams.get("room"))) {
        return route.fulfill({ status: 410, json: { error: "room_deleted" } });
      }
      if (pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 1 } });
      }
      if (route.request().method() === "POST" && does[pathname]) {
        const body = route.request().postDataJSON();
        server.posts.push([pathname, body]);
        return route.fulfill(refuse(pathname, body, server) ?? does[pathname](body));
      }
      if (pathname === "/api/rooms") {
        server.asked += 1;
        return route.fulfill(refuse("GET", null, server) ?? { json: { rooms: server.rooms, sessions: server.agents, takes_agents: takes } });
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=${rooms[0]?.id ?? "demo"}`);
    await page.waitForFunction(() => document.documentElement.dataset.look);
    if (chats.length || rooms.length) await page.waitForFunction(() => window.testStream);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    const list = page.locator(width === 360 ? "#mobile-session-list" : "#session-list");
    const tools = {
      page, server, emit, list, dialog: page.locator("dialog.rooms-dialog[open]"),
      // A phone has the button in the heading of the list, a wide page in a row above the list.
      button: (width === 360 ? list : page.locator("#session-rail")).getByRole("button", { name: "New room" }), dots: page.getByRole("button", { name: "More", exact: true }),
      entries: page.getByRole("menu").getByRole("group", { name: "Room" }).getByRole("menuitem"),
      // The page skips a refresh while another one runs, so this asks until the list was read.
      refresh: async () => {
        for (const before = server.reads; server.reads === before;) {
          await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
          await page.waitForTimeout(50);
        }
      },
      showList: async () => { if (width === 360) await page.locator("#open-sessions").click(); },
      choose: async name => {
        await tools.dots.click();
        await page.getByRole("menuitem", { name, exact: true }).click();
      },
      hasFocus: node => node.evaluate(item => item === document.activeElement),
    };
    if (rooms.length) {
      await emit(snapshotOf(rooms[0]));
      await page.locator(".room-title h1", { hasText: rooms[0].label }).waitFor();
    }
    await run(tools);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

async function until(check, words) {
  for (const end = Date.now() + 5000; !await check(); await new Promise(resolve => setTimeout(resolve, 30))) {
    assert.ok(Date.now() < end, words);
  }
}

module.exports = { agent, chat, fixture, garden, moss, origin, rivet, snapshotOf, until, withPage, WIDTHS };
