// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Rooms made on the page: New room, and the menu of a room. A fake plays the routes of sections 7 and 8 of
// docs/designs/rooms-from-the-page.md, so no request leaves the test. Every name is invented.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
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

// --- The button ---

for (const width of WIDTHS) {
  test(`at ${width} px the heading and the button stand with no room, each at its place`, async () => {
    await withPage(async ({ page, list, button, showList }) => {
      await showList();
      await button.waitFor();
      assert.equal(await button.count(), 1);
      assert.equal(await list.getByRole("heading", { name: /^Rooms/ }).count(), 1);
      const [box, around] = [await button.boundingBox(), await list.boundingBox()];
      if (width === 360) {
        assert.ok(box.width >= 44 && box.height >= 44, JSON.stringify(box));
        assert.ok(Math.abs(box.x + box.width - around.x - around.width) <= 1, "at the right end");
        assert.equal((await button.textContent()).trim(), "+", "a phone has only the plus");
      } else {
        const name = await page.locator(".wordmark").boundingBox();
        assert.equal(Math.round(box.height), 32, "2rem");
        assert.ok(name.y + name.height <= box.y && box.y + box.height <= around.y, "between the name of the site and the chats");
        assert.ok(Math.abs(box.x - around.x) <= 1 && Math.abs(box.width - around.width) <= 1, "as wide as the rows");
      }
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }, { width });
  });
}

for (const width of WIDTHS) {
  test(`at ${width} px the button of a site without any session stays when the list is drawn`, async () => {
    await withPage(async ({ server, button, refresh, list, showList, hasFocus }) => {
      await showList();
      await button.focus();
      const first = await button.elementHandle();
      await refresh();
      assert.equal(await hasFocus(button), true);
      server.chats = [chat];
      await refresh();
      await list.locator('[data-session="demo"]').waitFor({ state: "attached" });
      assert.equal(await first.evaluate(node => node.isConnected), true);
      // On a phone the first chat opens and closes the list, and the focus goes with it.
      if (width !== 360) assert.equal(await hasFocus(button), true);
    }, { width, chats: [] });
  });

  test(`at ${width} px a chat and a room that come leave the button its focus, and the order is right`, async () => {
    await withPage(async ({ page, server, list, button, refresh, showList, hasFocus }) => {
      await showList();
      await button.focus();
      server.chats = [chat, { ...chat, id: "late", label: "Late chat" }];
      server.rooms = [garden];
      await refresh();
      // The note of the order says nothing here, so a person sees and hears nothing of it.
      await until(() => list.evaluate(node => [...node.children]
        .filter(item => item.getAttribute("role") !== "status" || item.textContent)
        .map(item => item.dataset.session ?? item.dataset.group).join() === "agents,demo,late,rooms,r-1a2b3c4d"), "the order");
      assert.equal(await hasFocus(button), true);
    }, { width });
  });
}

// --- The foot of the side menu ---

test("on a wide page the foot has the person and the gear, and a long list scrolls above it", async () => {
  const chats = [chat, ...Array.from({ length: 40 }, (_, index) => ({ ...chat, id: `demo-${index}`, label: `Demo chat ${index}` }))];
  // The name that the person chose, and how high the foot is at each text size.
  for (const [site, name, size, height] of [[{}, "You", "standard", 44], [{ person: { name: "Juniper", look: null, face: "owl" } }, "Juniper", "large", 55]]) {
    await withPage(async ({ page, list, hasFocus }) => {
      await page.evaluate(word => { document.documentElement.dataset.textSize = word; }, size);
      const foot = page.locator(".rail-foot"), gear = foot.getByRole("button", { name: "Settings" });
      await foot.getByText(name, { exact: true }).waitFor();
      if (site.person) assert.equal(await foot.locator(".face").getAttribute("data-face"), "owl");
      const last = list.locator("[data-session]").last();
      await last.scrollIntoViewIfNeeded();
      const [box, row, face, person, wheel] = await Promise.all([foot, last, foot.locator(".face"), foot.getByText(name, { exact: true }), gear]
        .map(node => node.boundingBox()));
      assert.deepEqual([Math.round(box.x), Math.round(box.y + box.height), Math.round(box.height)], [0, 740, height], "at the lower left");
      assert.ok(row.y + row.height <= box.y, `the last chat is above the foot: ${JSON.stringify([row, box])}`);
      assert.ok(face.x + face.width <= person.x && person.x + person.width <= wheel.x, "the face, the name, the gear");
      assert.equal(await page.locator(".rail-foot .usage-ring").count(), 0, "no number, no ring");

      await gear.click();
      const dialog = page.locator("#settings-dialog[open]");
      await dialog.waitFor();
      await page.keyboard.press("Escape");
      await dialog.waitFor({ state: "detached" });
      assert.equal(await hasFocus(gear), true);
      await page.locator("#open-menu").click();
      assert.equal(await page.getByRole("menuitem", { name: "Settings", exact: true }).isVisible(), true, "the menu keeps its entry");
    }, { chats, site });
  }
});

test("a phone has no foot and no row above the list, also where the list is the page", async () => {
  await withPage(async ({ page, button }) => {
    await page.evaluate(() => { location.hash = ""; });
    await page.locator(".workspace[data-fresh]").waitFor();
    await page.locator("#session-rail .new-room").waitFor();
    assert.equal(await button.count(), 0, "the drawer is closed");
    for (const part of [".rail-foot", ".new-room-row"]) assert.equal(await page.locator(part).isVisible(), false, part);
  }, { width: 360, chats: [chat, { ...chat, id: "late", label: "Late chat" }] });
});

test("what the answer of GET /api/rooms does to the button", async () => {
  const line = "Set agent_socket in the configuration once.";
  const cases = [
    [{ status: 404, json: { error: "not_found" } }, null],
    [{ status: 503, json: { error: "rooms_off", line } }, line],
    [{ status: 503, json: { error: line } }, line],
  ];
  for (const [answer, words] of cases) {
    await withPage(async ({ page, list, button }) => {
      await list.locator('[data-session="demo"]').waitFor();
      if (words) {
        await list.getByText(words).waitFor();
        assert.equal(await button.isDisabled(), true);
      } else {
        await page.waitForTimeout(200);
        assert.deepEqual(await list.locator("h2, .new-room").allTextContents(), ["Agents"]);
        assert.equal(await button.count(), 0);
      }
    }, { refuse: what => what === "GET" ? answer : null });
  }
});

// --- New room ---

for (const width of WIDTHS) {
  test(`at ${width} px a name and one tick make a room, and the page opens it`, async () => {
    const agents = [rivet, agent("kite", "Kite", "no_wake", "Reads only when its owner asks."),
      agent("scout", "Scout", "not_running", "Its session is not running."),
      agent("juniper", "Juniper", "not_linked", "Not linked. Its owner runs `parlor-room link … --room` once."),
      { ...agent("pebble", "Pebble"), kind: "runner" }];
    await withPage(async ({ page, server, dialog, button, showList }) => {
      await showList();
      await button.click();
      const create = dialog.getByRole("button", { name: "Create" });
      const row = id => dialog.locator(`[data-agent="${id}"]`);
      assert.deepEqual(await dialog.locator("[data-agent]").evaluateAll(rows => rows.map(node =>
        [node.dataset.agent, node.querySelectorAll("input").length])), [["rivet", 1], ["kite", 1], ["scout", 1], ["juniper", 0]]);
      for (const { id, line } of agents.slice(1, 4)) assert.ok((await row(id).textContent()).includes(line), id);
      const color = id => row(id).locator(".agent-line").evaluate(node => getComputedStyle(node).color);
      assert.equal(await color("kite"), await color("scout"));
      assert.notEqual(await color("kite"), await color("juniper"));

      const box = await dialog.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= 740, JSON.stringify(box));
      if (width === 360) assert.ok(box.y + box.height >= 739 && box.width === 360, "a sheet from below");
      else assert.equal(Math.round(box.width), 544, "a compact desktop window");

      assert.equal(await create.isDisabled(), true);
      await dialog.getByLabel("Name", { exact: true }).fill(" Garden ");
      assert.equal(await create.isDisabled(), true, "a name alone");
      await row("kite").getByRole("checkbox").click();
      await create.click();
      await page.waitForFunction(() => window.testStream.url === "/api/room/events?room=r-00000001");
      assert.deepEqual(server.posts, [["/api/rooms", { label: "Garden", agents: ["kite"] }]]);
      assert.equal(new URL(page.url()).hash, "#s=r-00000001");
      assert.equal(await page.locator("dialog[open]").count(), 0);
    }, { width, agents });
  });
}

test("with no linked agent the list is one line with a link to the docs", async () => {
  for (const agents of [[], [agent("juniper", "Juniper", "not_linked", "Not linked.")]]) {
    await withPage(async ({ dialog, button }) => {
      await button.click();
      await dialog.getByText("No agent is linked yet").waitFor();
      assert.match(await dialog.getByRole("link").getAttribute("href"), /^https:\/\/.+\/docs\/linking-agents\.md$/);
      assert.equal(await dialog.getByRole("checkbox").count(), 0);
    }, { agents });
  }
});

test("the agent list shows the formal name, and the chat name beside the @ name when they differ", async () => {
  await withPage(async ({ dialog, button }) => {
    await button.click();
    const row = id => dialog.locator(`[data-agent="${id}"]`);
    assert.equal(await row("rivet").locator(".name").textContent(), "Review desk", "the formal name");
    assert.equal(await row("rivet").locator("small").first().textContent(), "Rivet · @rivet", "the chat name and the @ name");
    assert.equal(await row("moss").locator(".name").textContent(), "Moss", "the one name when they agree");
    assert.equal(await row("moss").locator("small").first().textContent(), "@moss");
  }, { agents: [{ ...rivet, list_name: "Review desk", profile: { name: "Rivet", look: null, face: null } }, moss] });
});

test("a refusal is one sentence, and the dialog keeps the name and the ticks", async () => {
  const answers = [[{ error: "limit" }, /limit/], [{ error: "not_linked", agent: "rivet" }, /^Rivet is not linked/]];
  for (const [json, words] of answers) {
    await withPage(async ({ dialog, button, server }) => {
      await button.click();
      await dialog.getByLabel("Name", { exact: true }).fill("Garden");
      await dialog.getByRole("checkbox", { name: /Rivet/ }).click();
      await dialog.getByRole("button", { name: "Create" }).click();
      await dialog.getByRole("alert").filter({ hasText: words }).waitFor();
      assert.equal(await dialog.getByLabel("Name", { exact: true }).inputValue(), "Garden");
      assert.equal(await dialog.getByRole("checkbox", { name: /Rivet/ }).isChecked(), true);
      assert.equal(server.posts.length, 1);
    }, { refuse: what => what === "/api/rooms" ? { status: 409, json } : null });
  }
});

test("by keyboard only: open, tick, create, close", async () => {
  await withPage(async ({ page, dialog, button, server, hasFocus }) => {
    await button.focus();
    await page.keyboard.press("Enter");
    await dialog.waitFor();
    await page.keyboard.press("Escape");
    // The dialog is closed a moment before its close is told, and a key in between would open the one that is going.
    await page.locator(".rooms-dialog").waitFor({ state: "detached" });
    assert.equal(await hasFocus(button), true);
    await page.keyboard.press("Enter");
    await dialog.waitFor();
    await page.keyboard.type("Garden");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Space");
    // The box of Moss, Cancel, Create.
    for (let step = 0; step < 3; step++) await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts, [["/api/rooms", { label: "Garden", agents: ["rivet"] }]]);
    assert.equal(await hasFocus(button), true);
  });
});

test("a label with markup is text", async () => {
  const label = "<img src=x onerror=alert(1)>";
  await withPage(async ({ page, dialog, choose }) => {
    await choose("Agents");
    await dialog.getByText(label).waitFor();
    await dialog.getByRole("button", { name: "Close" }).click();
    await choose("Delete room");
    await dialog.getByRole("heading", { name: label }).waitFor();
    assert.equal(await page.locator("img").count(), 0);
  }, { rooms: [{ ...garden, label }], agents: [rivet, { ...moss, label }] });
});

// --- Agents ---

for (const width of WIDTHS) {
  test(`at ${width} px a second agent comes in and goes: the sentences, and the "@" button`, async () => {
    await withPage(async ({ page, server, dialog, emit, dots, choose, hasFocus }) => {
      const at = page.getByRole("button", { name: "Mention a member" });
      const show = () => emit(snapshotOf(server.rooms[0]));
      await page.getByText("Every message is for Rivet: no @ is needed.").waitFor();
      assert.equal(await at.count(), 0);
      await page.locator(".room .composer textarea").fill("@");
      assert.equal(await page.locator(".picker").count(), 0);

      await choose("Agents");
      const box = dialog.getByRole("checkbox", { name: /Moss/ });
      assert.deepEqual([await dialog.getByRole("checkbox", { name: /Rivet/ }).isChecked(), await box.isChecked()], [true, false]);
      await box.click();
      const note = dialog.locator('[data-agent="moss"] [role=status]');
      await note.filter({ hasText: /^Moss joined\..* the 2 asks that are open\..*Two agents are here now\. Write @name or @everyone to ask\.$/ }).waitFor();
      await show();
      await at.waitFor({ state: "attached" });
      assert.match(await note.textContent(), /^Moss joined/, "it stands until the dialog closes");
      await box.click();
      await until(() => server.posts.length === 2, "the second request");
      await show();
      await at.waitFor({ state: "detached" });
      assert.deepEqual(server.posts.map(([route, body]) => [route, body]), [["/api/room/add", { room: garden.id, member: "moss" }],
        ["/api/room/remove", { room: garden.id, member: "moss" }]]);
      await page.keyboard.press("Escape");
      await until(() => hasFocus(dots), "the dots have the focus again");

      // From another device.
      await emit(snapshotOf({ ...garden, agents: ["rivet", "moss"] }));
      await at.waitFor();
      const { needs_mention: _, ...older } = snapshotOf(garden).room;
      await emit({ ...snapshotOf(garden), room: older });
      await page.getByText("Name a member with @").waitFor();
      assert.equal(await at.count(), 1, "a server that says nothing needs the @");
    }, { width, rooms: [garden], added: () => ({ open_asks: 2, needs_mention: true }) });
  });
}

test("a third agent joins without the words about two, and one with a taken @ name does not", async () => {
  const kite = agent("kite", "Kite"), pebble = agent("pebble", "Pebble");
  await withPage(async ({ emit, server, dialog, choose }) => {
    await emit(snapshotOf(server.rooms[0]));
    await choose("Agents");
    const note = id => dialog.locator(`[data-agent="${id}"] [role=status]`);
    await dialog.getByRole("checkbox", { name: /Kite/ }).click();
    await note("kite").filter({ hasText: "Kite joined. It starts at the newest message." }).waitFor();
    assert.doesNotMatch(await note("kite").textContent(), /Two agents/);
    await dialog.getByRole("checkbox", { name: /Pebble/ }).click();
    await note("pebble").filter({ hasText: "Pebble has the same @ name as another agent here." }).waitFor();
  }, { rooms: [{ ...garden, agents: ["rivet", "moss"] }], agents: [rivet, moss, kite, pebble], added: () => ({ needs_mention: true }),
    refuse: (what, body) => what === "/api/room/add" && body.member === "pebble"
      ? { status: 409, json: { error: "handle_taken", agent: "pebble" } } : null });
});

test("a tick that is refused goes back, with the reason", async () => {
  await withPage(async ({ dialog, choose }) => {
    await choose("Agents");
    const box = dialog.getByRole("checkbox", { name: /Moss/ });
    await box.click();
    await dialog.locator('[data-agent="moss"] [role=status]', { hasText: /limit/ }).waitFor();
    assert.equal(await box.isChecked(), false);
  }, { rooms: [garden], refuse: what => what === "/api/room/add" ? { status: 409, json: { error: "limit" } } : null });
});

test("a runner stands with its tick and cannot be changed", async () => {
  await withPage(async ({ dialog, emit, choose }) => {
    const snapshot = snapshotOf({ ...garden, agents: ["rivet", "pebble"] });
    snapshot.members[1].kind = "runner";
    await emit(snapshot);
    await choose("Agents");
    const box = dialog.getByRole("checkbox", { name: /Pebble/ });
    assert.deepEqual([await box.isChecked(), await box.isDisabled()], [true, true]);
  }, { rooms: [garden] });
});

test("a room with no agent offers Agents, with and without messages", async () => {
  await withPage(async ({ page, emit, dialog, dots, hasFocus }) => {
    for (const messages of [[], fixture.messages]) {
      await emit(snapshotOf({ ...garden, agents: [] }, { messages }));
      await page.getByText("No agent is in this room").waitFor();
      await until(async () => await page.locator(".feed .message").count() > 0 === messages.length > 0, "the messages stay");
    }
    await page.locator(".no-agents").getByRole("button", { name: "Agents" }).click();
    await dialog.waitFor();
    await emit(snapshotOf(garden));
    await page.locator(".no-agents").waitFor({ state: "detached" });
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    await until(() => hasFocus(dots), "the button is gone, so the dots have the focus");
  }, { rooms: [garden] });
});

// --- Answers in order ---

const trio = { ...garden, agents: ["rivet", "moss", "kite"] };
const withPolicy = policy => snapshotOf(trio, { policy: { ...fixture.policy, ...policy } });
const namesOf = dialog => dialog.locator(".agent-order .name").allTextContents();

for (const width of WIDTHS) {
  test(`at ${width} px the answers in order go on with an order, by keyboard only, and off again`, async () => {
    await withPage(async ({ page, server, emit, dialog, dots, choose, hasFocus }) => {
      const box = dialog.getByRole("switch", { name: "One agent after another" });
      const button = name => dialog.getByRole("button", { name, exact: true });
      await emit(withPolicy({}));
      await choose("Answers in order");
      assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [false, ["Rivet", "Moss", "Kite"]]);
      assert.equal(await hasFocus(box), true);
      const around = await dialog.boundingBox();
      for (const item of await dialog.getByRole("button").all()) {
        const { x, width: wide, height } = await item.boundingBox();
        assert.ok(x >= around.x && x + wide <= around.x + around.width && height >= 44 && wide >= 44, "it can be pressed");
      }
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth));

      await page.keyboard.press("Space");
      await button("Up: Kite").focus();
      for (const names of [["Rivet", "Kite", "Moss"], ["Kite", "Rivet", "Moss"], ["Kite", "Rivet", "Moss"]]) {
        await page.keyboard.press("Enter");
        assert.deepEqual(await namesOf(dialog), names);
        assert.equal(await hasFocus(button("Up: Kite")), true, "the focus goes with the agent, also at the end of the list");
      }
      assert.equal(await button("Up: Kite").getAttribute("aria-disabled"), "true");
      await button("Down: Kite").focus();
      await page.keyboard.press("Enter");
      await button("Save").focus();
      await page.keyboard.press("Enter");
      await dialog.waitFor({ state: "detached" });
      await until(() => hasFocus(dots), "the dots have the focus again");
      const saved = { room: garden.id, revision: 7, in_order: true, order: ["rivet", "kite", "moss"] };
      assert.deepEqual(server.posts, [["/api/room/order", saved]]);

      // An agent that is not in the list comes after it, and one that left is skipped.
      await emit(withPolicy({ revision: 8, in_order: true, order: ["gone", "kite"] }));
      await choose("Answers in order");
      assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [true, ["Kite", "Rivet", "Moss"]]);
      await box.click();
      await button("Save").click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(server.posts[1][1], { room: garden.id, revision: 8, in_order: false, order: ["gone", "kite"] });

      await choose("Answers in order");
      await button("Save").click();
      await dialog.waitFor({ state: "detached" });
      assert.equal(server.posts.length, 2, "nothing changed, so nothing is sent");
    }, { width, rooms: [trio] });
  });
}

test("the order list holds the formal name beside the chat name when they differ", async () => {
  await withPage(async ({ emit, dialog, choose }) => {
    const members = snapshotOf(trio).members.map(member => member.id === "rivet" ? { ...member, list_name: "Review desk" } : member);
    await emit(snapshotOf(trio, { members }));
    await choose("Answers in order");
    assert.equal(await dialog.locator('.agent-order [data-agent="rivet"] .name').textContent(), "Rivet Review desk");
    assert.equal(await dialog.locator(".agent-order .list-name").count(), 1, "the others keep the one name");
  }, { rooms: [trio] });
});

test("a refused save of the order keeps it, and a change of a second device shows how it is now", async () => {
  const answers = [{ status: 503, json: { error: "policy_unavailable" } }, { status: 409, json: { error: "stale_revision" } }];
  await withPage(async ({ server, emit, dialog, choose }) => {
    const box = dialog.getByRole("switch"), save = dialog.getByRole("button", { name: "Save" });
    await emit(withPolicy({}));
    await choose("Answers in order");
    await emit(withPolicy({ revision: 8, order: ["kite"] }));
    await until(async () => (await namesOf(dialog))[0] === "Kite", "an untouched dialog follows the stream");
    await dialog.getByRole("button", { name: "Up: Moss" }).click();
    await box.click();
    await save.click();
    await dialog.getByRole("alert").filter({ hasText: "This did not work. Try again." }).waitFor();
    assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [true, ["Kite", "Moss", "Rivet"]]);

    await emit(withPolicy({ revision: 9, order: ["moss"] }));
    assert.deepEqual(await namesOf(dialog), ["Kite", "Moss", "Rivet"], "a change that is not saved stays");
    await save.click();
    await dialog.getByRole("alert").filter({ hasText: "Another device changed this room." }).waitFor();
    assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [false, ["Moss", "Rivet", "Kite"]]);
    await box.click();
    await save.click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts.map(([, { revision, in_order, order }]) => [revision, in_order, order]),
      [[8, true, ["kite", "moss", "rivet"]], [8, true, ["kite", "moss", "rivet"]], [9, true, ["moss"]]]);
  }, { rooms: [trio], refuse: what => what === "/api/room/order" ? answers.shift() : null });
});

test("while the order is saved nothing in the dialog changes, and after a refusal it can change again", async () => {
  let answer;
  const answered = new Promise(resolve => { answer = resolve; });
  await withPage(async ({ page, server, emit, dialog, choose, hasFocus }) => {
    const box = dialog.getByRole("switch"), up = dialog.getByRole("button", { name: "Up: Kite" });
    await page.route(`${origin}/api/room/order`, async route => {
      server.posts.push(route.request().postDataJSON());
      await answered;
      await route.fulfill({ status: 503, json: { error: "policy_unavailable" } });
    });
    await emit(withPolicy({}));
    await choose("Answers in order");
    await up.click();
    await dialog.getByRole("button", { name: "Save" }).click();
    await until(() => server.posts.length === 1, "the save is on its way");
    await up.evaluate(node => node.click());
    await box.evaluate(node => node.click());
    assert.deepEqual([await box.isChecked(), await namesOf(dialog), await up.getAttribute("aria-disabled")],
      [false, ["Rivet", "Kite", "Moss"], "true"]);
    assert.equal(await hasFocus(dialog.getByRole("button", { name: "Save" })), true);
    answer();
    await dialog.getByRole("alert").filter({ hasText: "This did not work." }).waitFor();
    await up.click();
    await box.click();
    assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [true, ["Kite", "Rivet", "Moss"]]);
  }, { rooms: [trio] });
});

test("a server without the order has no entry for it", async () => {
  await withPage(async ({ emit, dots, entries }) => {
    await emit(withPolicy({ in_order: undefined }));
    await dots.click();
    await entries.first().waitFor();
    assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Room limits", "Unnamed messages", "Delete room"]);
  }, { rooms: [trio] });
});

for (const width of WIDTHS) {
  test(`at ${width} px the choice for messages without a name is sent once, and only when saved`, async () => {
    await withPage(async ({ page, server, emit, dialog, choose }) => {
      const wait = dialog.getByRole("radio", { name: /^Wait/ }), wake = dialog.getByRole("radio", { name: /^Wake everybody/ });
      await emit(withPolicy({}));
      await choose("Unnamed messages");
      assert.equal(await wait.isChecked(), true);
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth));
      await wake.check();
      await dialog.getByRole("button", { name: "Cancel" }).click();
      await dialog.waitFor({ state: "detached" });
      await choose("Unnamed messages");
      await wake.check();
      await dialog.getByRole("button", { name: "Save" }).click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(server.posts, [["/api/room/without-name", { room: garden.id, revision: 7, without_name: "wake_everybody" }]]);
      await emit(withPolicy({ revision: 8, without_name: "wake_everybody" }));
      await choose("Unnamed messages");
      assert.equal(await wake.isChecked(), true);
    }, { width, rooms: [trio] });
  });
}

test("a stale choice shows the room as it is, and a server without the setting has no entry", async () => {
  await withPage(async ({ server, emit, dialog, dots, entries, choose }) => {
    await emit(withPolicy({}));
    await choose("Unnamed messages");
    await dialog.getByRole("radio", { name: /^Wake everybody/ }).check();
    await emit(withPolicy({ revision: 8 }));
    await dialog.getByRole("button", { name: "Save" }).click();
    await dialog.getByRole("alert").filter({ hasText: "Another device changed this room." }).waitFor();
    assert.equal(await dialog.getByRole("radio", { name: /^Wait/ }).isChecked(), true);
    await dialog.getByRole("radio", { name: /^Wake everybody/ }).check();
    await dialog.getByRole("button", { name: "Save" }).click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts.map(([, { revision }]) => revision), [7, 8]);
    await emit(withPolicy({ without_name: undefined }));
    await dots.click();
    await entries.filter({ hasText: "Delete room" }).waitFor();
    assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Answers in order", "Room limits", "Delete room"]);
  }, { rooms: [trio], refuse: (what, body) => what === "/api/room/without-name" && body.revision === 7
    ? { status: 409, json: { error: "stale_revision" } } : null });
});

// --- Room limits ---

for (const width of WIDTHS) {
  test(`at ${width} px the pause of the room goes alone, by keyboard only, in a dialog that fits`, async () => {
    await withPage(async ({ page, server, emit, dialog, dots, choose, hasFocus }) => {
      const box = dialog.getByRole("switch", { name: "Pause the room" });
      await emit(withPolicy({}));
      await choose("Room limits");
      assert.equal(await hasFocus(box), true, "the first control of the dialog has the focus");
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "the page does not scroll sideways");
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), "nor does the dialog");
      for (const control of await dialog.locator(".room-limits > label, .room-limits select").all()) {
        assert.ok((await control.boundingBox()).height >= 44, "a finger has 44 px on it");
      }
      await page.keyboard.press("Space");
      assert.equal(await box.isChecked(), true);
      await dialog.getByRole("button", { name: "Save" }).focus();
      await page.keyboard.press("Enter");
      await dialog.waitFor({ state: "detached" });
      await until(() => hasFocus(dots), "More has the focus again");
      assert.deepEqual(server.posts, [["/api/room/limits", { room: garden.id, revision: 7, paused: true }]]);
    }, { width, rooms: [trio] });
  });

  test(`at ${width} px the asks between agents go alone, and nothing is sent when nothing changed`, async () => {
    await withPage(async ({ page, server, emit, dialog, choose }) => {
      const pick = dialog.locator(".room-limits select"), save = () => dialog.getByRole("button", { name: "Save" }).click();
      const close = () => dialog.waitFor({ state: "detached" });
      await emit(withPolicy({}));
      await choose("Room limits");
      assert.equal(await pick.inputValue(), "0", "off is what the room has");
      assert.equal(await dialog.locator(".room-limits option:checked").textContent(), "Off");
      // A choice that is put back the way it was is no change, and its save sends nothing either.
      await pick.selectOption("4");
      await pick.selectOption("0");
      await save();
      await close();
      for (const leave of ["Save", "Cancel", "Escape"]) {
        await choose("Room limits");
        if (leave === "Escape") await page.keyboard.press("Escape");
        else await dialog.getByRole("button", { name: leave }).click();
        await close();
      }
      assert.deepEqual(server.posts, [], "nothing changed, so nothing is sent");
      await choose("Room limits");
      await pick.selectOption("3");
      await save();
      await close();
      assert.deepEqual(server.posts, [["/api/room/limits", { room: garden.id, revision: 7, handoffs: 3 }]]);
    }, { width, rooms: [trio] });
  });
}

test("a refused change of the limits stays, a stale one goes, and two presses are one request", async () => {
  const answers = [{ status: 422, json: { error: "handoffs_over" } }, { status: 409, json: { error: "stale_revision" } }];
  await withPage(async ({ server, emit, dialog, choose }) => {
    const pick = dialog.locator(".room-limits select"), save = dialog.getByRole("button", { name: "Save" });
    const said = words => dialog.getByRole("alert").filter({ hasText: words }).waitFor();
    await emit(withPolicy({}));
    await choose("Room limits");
    await pick.selectOption("3");
    await save.click();
    await said("The room did not take these values.");
    assert.equal(await pick.inputValue(), "3", "what the person chose stays for another try");
    await emit(withPolicy({ revision: 8, handoffs: 1 }));
    assert.equal(await pick.inputValue(), "3", "a change that is not saved stays");
    await save.click();
    await said("Another device changed this room.");
    assert.equal(await pick.inputValue(), "1", "and then the room as the stream has it");
    await emit(withPolicy({ revision: 9, handoffs: 4 }));
    await until(async () => await pick.inputValue() === "4", "an untouched dialog follows the stream");
    await pick.selectOption("5");
    await save.evaluate(node => { node.click(); node.click(); });
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts.map(([, body]) => [body.revision, body.handoffs]), [[7, 3], [7, 3], [9, 5]], "two presses, one request");
  }, { rooms: [trio], refuse: what => what === "/api/room/limits" ? answers.shift() : null });
});

test("a server that says nothing of the limits has no entry for them", async () => {
  await withPage(async ({ emit, dots, entries }) => {
    await emit(withPolicy({ active: undefined }));
    await dots.click();
    await entries.first().waitFor();
    assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Answers in order", "Unnamed messages", "Delete room"]);
  }, { rooms: [trio] });
});

test("at 360 px the active hours are set, refused with no day, and saved", async () => {
  await withPage(async ({ page, server, emit, dialog, choose }) => {
    const zone = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
    const hours = dialog.getByRole("switch", { name: "Active hours" });
    const day = name => dialog.getByRole("group", { name: "Active days" }).getByRole("button", { name, exact: true });
    const start = dialog.getByLabel("Start", { exact: true }), end = dialog.getByLabel("End", { exact: true });
    const save = dialog.getByRole("button", { name: "Save", exact: true });
    await emit(withPolicy({}));
    await choose("Room limits");
    await hours.click();
    for (const name of ["Tuesday", "Thursday", "Friday"]) await day(name).click();
    await start.fill("17:00");
    await end.fill("09:00");
    await dialog.getByText("Ends on the next day.").waitFor();
    for (const name of ["Monday", "Wednesday"]) await day(name).click();
    await save.click();
    await dialog.getByRole("alert").filter({ hasText: "Choose at least one day." }).waitFor();
    assert.deepEqual(server.posts, [], "no day is no request");
    await day("Monday").click();
    await day("Wednesday").click();
    await start.fill("09:00");
    await end.fill("17:00");
    const boxes = await dialog.locator(".room-limits-days button, .room-limits-times input, .room-limits-zone input")
      .evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
    assert.ok(boxes.every(box => box.width >= 44 && box.height >= 44), JSON.stringify(boxes));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth));
    await save.click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts, [["/api/room/limits", { room: garden.id, revision: 7,
      window: { days: [0, 2], start: "09:00", end: "17:00", zone } }]]);
  }, { width: 360, rooms: [trio] });
});

test("stored active hours keep their zone, and the switch off sends null", async () => {
  await withPage(async ({ page, server, emit, dialog, choose }) => {
    const zone = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
    const other = zone === "UTC" ? "America/New_York" : "UTC";
    await emit(withPolicy({ window: { days: [1, 3], start: "08:00", end: "20:00", zone: other } }));
    await choose("Room limits");
    assert.equal(await dialog.getByRole("switch", { name: "Active hours" }).isChecked(), true);
    assert.equal(await dialog.getByLabel("Start", { exact: true }).inputValue(), "08:00");
    assert.equal(await dialog.getByLabel("End", { exact: true }).inputValue(), "20:00");
    assert.equal(await dialog.getByLabel("Time zone", { exact: true }).inputValue(), other);
    const days = dialog.getByRole("group", { name: "Active days" });
    assert.equal(await days.getByRole("button", { name: "Tuesday", exact: true }).getAttribute("aria-pressed"), "true");
    assert.equal(await days.getByRole("button", { name: "Wednesday", exact: true }).getAttribute("aria-pressed"), "false");
    await dialog.getByRole("button", { name: "Use this device's time zone" }).click();
    assert.equal(await dialog.getByLabel("Time zone", { exact: true }).inputValue(), zone);
    await dialog.getByRole("switch", { name: "Active hours" }).click();
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts, [["/api/room/limits", { room: garden.id, revision: 7, window: null }]]);
  }, { rooms: [trio] });
});

test("the active hours words follow the order policy", async () => {
  for (const [policy, words] of [
    [{ in_order: true, reply_wait: 180 }, /one agent waits for the hours for 60 minutes.*passed over after 3 minutes/],
    [{ in_order: true, reply_wait: 60 }, /passed over after 1 minute and is not woken/],
    [{ in_order: false }, /Its ask waits for the hours for 60 minutes at most and then ends\./],
  ]) {
    await withPage(async ({ emit, dialog, choose }) => {
      await emit(withPolicy(policy));
      await choose("Room limits");
      // Wait for the dialog: count() does not auto-wait, and an empty dialog would pass the guard below for the wrong reason.
      await dialog.waitFor();
      // The fixture policy has no window, so the words stay away until the Active hours switch is on.
      assert.equal(await dialog.locator(".room-limits p").filter({ hasText: "Outside these hours" }).count(), 0);
      await dialog.getByRole("switch", { name: "Active hours" }).click();
      const line = await dialog.locator(".room-limits p").filter({ hasText: "Outside these hours" }).textContent();
      assert.match(line, words);
      if (policy.in_order !== true) assert.doesNotMatch(line, /passed over after/);
    }, { rooms: [trio] });
  }
});

// --- Rename and Delete ---

for (const width of WIDTHS) {
  test(`at ${width} px Rename edits the name in place: Escape leaves it, Enter saves it`, async () => {
    await withPage(async ({ page, server, dots, choose, hasFocus }) => {
      const field = page.getByRole("textbox", { name: "Name of the room" });
      const title = page.locator(".room-title h1");
      await choose("Rename");
      await field.fill("Orchard");
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.keyboard.press("Escape");
      await field.waitFor({ state: "detached" });
      assert.equal(await title.textContent(), "Garden");
      assert.deepEqual([server.posts.length, await hasFocus(dots)], [0, true]);

      await choose("Rename");
      await field.fill("Orchard");
      await page.keyboard.press("Enter");
      await field.waitFor({ state: "detached" });
      assert.deepEqual(server.posts, [["/api/rooms/rename", { room: garden.id, revision: 3, label: "Orchard" }]]);
      assert.equal(await hasFocus(dots), true);
    }, { width, rooms: [garden] });
  });
}

for (const width of [1440, 412]) {
  test(`at ${width} px Rename changes the picture of a room, and Standard brings the first one back`, async () => {
    const orchard = { ...garden, id: "r-00000002", label: "Orchard", given: { face: "plant" } };
    await withPage(async ({ page, server, dots, choose, refresh, emit, hasFocus }) => {
      const pictureOf = id => page.locator(`#session-list [data-session="${id}"] .face`).getAttribute("data-face");
      const pictures = page.getByRole("group", { name: "Picture in the list of chats" });
      const pressed = () => pictures.locator('[aria-pressed="true"]').evaluateAll(nodes => nodes.map(node => node.title));
      const pick = async name => {
        await choose("Rename");
        await pictures.getByRole("button", { name }).click();
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await page.getByRole("button", { name: "Save", exact: true }).click();
        await pictures.waitFor({ state: "detached" });
        assert.equal(await hasFocus(dots), true);
      };
      assert.deepEqual([await pictureOf(garden.id), await pictureOf(orchard.id)], ["house", "plant"]);
      await choose("Rename");
      assert.deepEqual(await pressed(), ["Standard: House"]);
      assert.equal(await pictures.getByRole("button", { name: "Plant, used by Orchard" }).isDisabled(), true);
      await page.keyboard.press("Escape");
      await pictures.waitFor({ state: "detached" });
      assert.equal(server.posts.length, 0);

      await pick("Lamp");
      // The name did not change, so only the picture is sent.
      assert.deepEqual(server.posts, [["/api/settings/chat", { chat: garden.id, name: null, look: null, face: "lamp" }]]);
      assert.equal(await pictureOf(garden.id), "lamp", "at once");

      await page.reload();
      await page.waitForFunction(() => window.testStream);
      await emit(snapshotOf(garden));
      await page.locator(".room-title h1", { hasText: "Garden" }).waitFor();
      await until(async () => await pictureOf(garden.id) === "lamp", "the server keeps it");
      await pick("Standard");
      assert.equal(server.posts.at(-1)[1].face, null);
      assert.equal(await pictureOf(garden.id), "house");

      server.rooms[0].given = { face: "castle" };
      await refresh();
      assert.equal(await pictureOf(garden.id), "house", "a word that no picture has is the standard one");
    }, { width, rooms: [garden, orchard] });
  });
}

test("a rename after one of another device shows the new name and one sentence", async () => {
  await withPage(async ({ page, server, choose }) => {
    const before = server.asked;
    await choose("Rename");
    const field = page.getByRole("textbox", { name: "Name of the room" });
    await field.fill("Orchard");
    await until(() => server.asked > before, "the form reads the revision");
    Object.assign(server.rooms[0], { label: "Meadow", revision: 4 });
    await page.keyboard.press("Enter");
    await page.getByRole("alert").filter({ hasText: "Meadow" }).waitFor();
    assert.equal(await field.inputValue(), "Meadow");
    await field.fill("Orchard");
    await page.keyboard.press("Enter");
    await field.waitFor({ state: "detached" });
    assert.deepEqual(server.posts.map(([, { revision }]) => revision), [3, 4]);
  }, { rooms: [garden], refuse: (what, body, server) => what === "/api/rooms/rename" && body.revision !== server.rooms[0].revision
    ? { status: 409, json: { error: "stale" } } : null });
});

test("Delete room asks once; the box is off each time, and Cancel sends nothing", async () => {
  for (const erase of [false, true]) {
    await withPage(async ({ page, server, dialog, dots, choose, hasFocus }) => {
      const box = dialog.getByRole("checkbox", { name: "Remove the messages too" });
      await choose("Delete room");
      await dialog.getByText("moved aside on the server, not erased").waitFor();
      const question = await dialog.boundingBox();
      assert.equal(Math.round(question.width), 440);
      assert.ok(Math.abs(question.x + question.width / 2 - 640) < 2);
      assert.deepEqual(await dialog.locator(".actions button").allTextContents(), ["Cancel", "Delete"]);
      assert.equal(await hasFocus(dialog.getByRole("button", { name: "Cancel" })), true);
      await box.click();
      await dialog.getByText("erased for good").waitFor();
      await dialog.getByRole("button", { name: "Cancel" }).click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual([server.posts.length, await hasFocus(dots)], [0, true]);

      await choose("Delete room");
      assert.equal(await box.isChecked(), false);
      if (erase) await box.click();
      await dialog.getByRole("button", { name: "Delete", exact: true }).click();
      await page.locator("#events").getByText("Choose a chat").waitFor();
      assert.deepEqual(server.posts, [["/api/rooms/delete", { room: garden.id, revision: 3, remove_messages: erase }]]);
      assert.equal(await page.locator(".room").count(), 0, "the room is closed");
      assert.equal(await page.evaluate(() => window.testStream.url), `/api/room/events?room=${garden.id}`, "no other chat is opened");
      await page.waitForTimeout(100);
      assert.equal(await page.locator("dialog[open]").count(), 0, "the own deletion is no news");
    }, { rooms: [garden] });
  }
});

test("a room that another device made comes, and one that it deleted goes", async () => {
  await withPage(async ({ page, server, list, refresh }) => {
    server.rooms.push({ ...garden, id: "r-00000002", label: "Orchard" });
    await refresh();
    await list.locator('[data-session="r-00000002"]').waitFor();
    server.rooms = server.rooms.slice(1);
    await refresh();
    await list.locator(`[data-session="${garden.id}"]`).waitFor({ state: "detached" });
    // Two chats are left, so the person chooses.
    await page.locator("#events").getByText("Choose a chat").waitFor();
    assert.equal(await list.locator('[aria-current="true"]').count(), 0);
    assert.equal(await page.evaluate(() => window.testStream.url), `/api/room/events?room=${garden.id}`, "no other chat is opened");
  }, { rooms: [garden] });
});

test("until a new room takes agents nothing offers one, and the rooms that are there keep their menu", async () => {
  await withPage(async ({ list, button, dots, entries }) => {
    await list.getByText("Rooms", { exact: true }).waitFor();
    assert.equal(await button.count(), 0);
    await dots.click();
    assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Answers in order", "Room limits", "Unnamed messages", "Delete room"]);
  }, { rooms: [garden], takes: false });
  await withPage(async ({ page, list, button }) => {
    await page.waitForTimeout(200);
    assert.deepEqual(await list.locator("h2, .new-room").allTextContents(), ["Agents"]);
    assert.equal(await button.count(), 0);
  }, { takes: false });
});

for (const width of WIDTHS) {
  test(`at ${width} px the open room that another device deletes says so, and the page goes to the list`, async () => {
    await withPage(async ({ page, server, emit, dialog }) => {
      await emit(snapshotOf(garden));
      await page.locator(".room .composer textarea").fill("Half a thought");
      const kept = () => page.evaluate(id => [...Object.keys(localStorage), ...Object.keys(sessionStorage)].filter(key => key.includes(id)), garden.id);
      assert.notDeepEqual(await kept(), []);
      server.rooms = [];
      server.gone.add(garden.id);
      // The server ends the stream, and the page looks at once.
      await page.evaluate(() => window.testStream.dispatchEvent(new Event("error")));
      await dialog.getByText('Another device deleted "Garden". Your text that was not sent went with it.').waitFor();
      assert.deepEqual(await kept(), [], "this browser keeps nothing of the room");
      await dialog.getByRole("button", { name: "Go to the list" }).click();
      await dialog.waitFor({ state: "detached" });
      // No chat is open, so the list is on the page, on a phone too, and needs no drawer.
      await page.locator('#session-list [data-session="demo"]').waitFor();
      assert.equal(await page.locator("#session-drawer[open]").count(), 0);
      assert.equal(await page.locator('#session-list [aria-current="true"]').count(), 0);
    }, { width, rooms: [garden] });
  });
}

test("the only entry says that another device deleted it, and a refused cookie asks nothing about it", async () => {
  const cases = [
    ["deleted elsewhere", true, async ({ page, server }) => {
      server.rooms = [];
      await page.evaluate(() => window.testStream.dispatchEvent(new Event("error")));
    }],
    ["refused", false, ({ page }) => page.evaluate(async () => (await import("/sessions/ui-sessions.js")).accessRequired())],
  ];
  for (const [name, says, end] of cases) {
    await withPage(async tools => {
      const { page, server, dialog } = tools;
      await page.locator(".room .composer textarea").fill("Half a thought");
      const kept = () => page.evaluate(id => [...Object.keys(localStorage), ...Object.keys(sessionStorage)].filter(key => key.includes(id)), garden.id);
      assert.notDeepEqual(await kept(), [], name);
      let asked = 0;
      page.on("request", request => { if (new URL(request.url()).pathname === "/api/room/summary") asked += 1; });
      server.gone.add(garden.id);
      await end(tools);
      if (says) {
        await dialog.getByText('Another device deleted "Garden". Your text that was not sent went with it.').waitFor();
        assert.deepEqual(await kept(), [], "this browser keeps nothing of the room");
        await dialog.getByRole("button", { name: "Go to the list" }).click();
        await dialog.waitFor({ state: "detached" });
      } else {
        await page.waitForTimeout(200);
        assert.equal(await dialog.count(), 0, name);
      }
      assert.equal(asked, says ? 1 : 0, name);
      assert.equal(await page.locator(".room").count(), 0, `${name}: the room is closed`);
    }, { rooms: [garden], chats: [] });
  }
});

test("a deletion with files that wait is a deletion, with one line in the list", async () => {
  const line = "The room is closed, but its files could not be moved.";
  for (const answer of [{ json: { files_pending: true, line } }, { status: 503, json: { error: "files_pending", line } }]) {
    await withPage(async ({ page, list, dialog, choose }) => {
      await choose("Delete room");
      await dialog.getByRole("button", { name: "Delete", exact: true }).click();
      await page.locator("#events").getByText("Choose a chat").waitFor();
      await list.getByText(line).waitFor();
      assert.equal(await page.locator("dialog[open]").count(), 0);
    }, { rooms: [garden], refuse: (what, body, server) => {
      if (what !== "/api/rooms/delete") return null;
      server.rooms = [];
      server.gone.add(garden.id);
      return answer;
    } });
  }
});

test("two taps on Create, on a tick and on Delete are one request each", async () => {
  const twice = locator => locator.evaluate(node => { node.click(); node.click(); });
  await withPage(async ({ page, server, dialog, button, choose, emit }) => {
    await button.click();
    await dialog.getByLabel("Name", { exact: true }).fill("Garden");
    await dialog.getByRole("checkbox", { name: /Rivet/ }).click();
    await twice(dialog.getByRole("button", { name: "Create" }));
    await page.waitForFunction(() => window.testStream.url === "/api/room/events?room=r-00000001");
    await emit(snapshotOf(server.rooms[0]));
    await choose("Agents");
    await twice(dialog.getByRole("checkbox", { name: /Moss/ }));
    await dialog.getByText(/^Moss joined/).waitFor();
    await page.keyboard.press("Escape");
    await page.locator(".rooms-dialog").waitFor({ state: "detached" });
    await choose("Delete room");
    await twice(dialog.getByRole("button", { name: "Delete", exact: true }));
    await page.locator("#events").getByText("Choose a chat").waitFor();
    assert.deepEqual(server.posts.map(([route]) => route), ["/api/rooms", "/api/room/add", "/api/rooms/delete"]);
  });
});

// --- The one menu of the head ---

for (const width of [360, 768, 1440]) {
  test(`at ${width} px the head has one menu: the room's entries, a line, the others; each gives the focus back`, async () => {
    const label = "A garden with a name that is much too long for the head of any page ".repeat(4).trim();
    await withPage(async ({ page, dialog, dots, entries, choose, hasFocus }) => {
      const field = page.getByRole("textbox", { name: "Name of the room" });
      assert.equal(await page.locator(":is(.topbar, .room-head) .menu-dots").count(), 1);
      const box = selector => page.locator(selector).evaluate(node => ({ ...node.getBoundingClientRect().toJSON(),
        cut: node.scrollWidth > node.clientWidth && getComputedStyle(node).textOverflow === "ellipsis" }));
      const [title, faces, more] = [await box("#room-title"), await box(".face-row"), await box("#open-menu")];
      // From 50rem on the column has the members, and the faces take no room.
      assert.ok(title.cut && (width < 800 ? faces.left - title.right <= 9 && faces.right <= more.left
        : faces.width === 0 && title.right <= more.left), JSON.stringify([title, faces, more]));

      // Rename comes with the answer of GET /api/rooms.
      await page.locator("#app-menu button", { hasText: "Rename" }).waitFor({ state: "attached" });
      await dots.focus();
      await page.keyboard.press("Enter");
      await entries.first().waitFor();
      assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Answers in order", "Room limits", "Unnamed messages", "Delete room"]);
      const line = await page.getByRole("menu").getByRole("separator").boundingBox();
      const last = await entries.last().boundingBox(), next = await page.locator("#open-text-size").boundingBox();
      assert.ok(last.y + last.height <= line.y && line.height > 0 && line.y + line.height <= next.y, "a line between the two groups");
      // The arrows go through both groups and around.
      assert.equal(await hasFocus(entries.first()), true);
      for (let step = 0; step < 6; step++) await page.keyboard.press("ArrowDown");
      assert.equal(await hasFocus(page.locator("#open-text-size")), true);
      for (let step = 0; step < 7; step++) await page.keyboard.press("ArrowUp");
      assert.equal(await hasFocus(page.locator("#app-menu button").last()), true);
      await page.keyboard.press("Escape");
      await entries.first().waitFor({ state: "hidden" });
      assert.equal(await hasFocus(dots), true, "Escape in the menu");

      for (const [name, part] of [["Rename", field], ["Agents", dialog], ["Answers in order", dialog], ["Room limits", dialog], ["Unnamed messages", dialog], ["Delete room", dialog]]) {
        await choose(name);
        await part.waitFor();
        assert.equal(await entries.first().isVisible(), false, name);
        await page.keyboard.press("Escape");
        await part.waitFor({ state: "detached" });
        await until(() => hasFocus(dots), `the focus after ${name}`);
      }
    }, { width, rooms: [{ ...garden, label }] });
  });
}

test("the room's entries go with the right while the menu is open, and a direct room has none", async () => {
  await withPage(async ({ page, emit, dots, entries }) => {
    const become = capabilities => page.evaluate(async value => (await import("/core/me.js")).setMe({ account: "kite", label: "Kite",
      role: "", capabilities: value, mail: [], devices: [] }), capabilities);
    await dots.click();
    await entries.first().waitFor();
    await become(["read"]);
    await entries.first().waitFor({ state: "detached" });
    assert.equal(await page.getByRole("menuitem", { name: "Text size" }).isVisible(), true, "the menu stays open");
    assert.equal(await page.evaluate(() => Boolean(document.activeElement.closest("#app-menu"))), true, "and keeps the focus");
    assert.equal(await page.getByRole("menu").getByRole("separator").count(), 0);
    await become(["read", "write", "administer"]);
    await entries.first().waitFor();
    await emit(snapshotOf(garden, { room: { form: "direct" } }));
    await entries.first().waitFor({ state: "detached" });
  }, { rooms: [garden] });
});

test("on a phone Rename has room beside four agents", async () => {
  await withPage(async ({ page, choose, emit }) => {
    await emit(snapshotOf({ ...garden, agents: ["rivet", "moss", "kite", "scout"] }));
    await page.locator(".face-row button").nth(3).waitFor();
    await choose("Rename");
    const [form, cancel, save] = await page.locator(".name-edit, .name-edit button").evaluateAll(nodes => nodes.map(node => {
      const { left, right } = node.getBoundingClientRect();
      return { left, right };
    }));
    assert.ok(form.left <= cancel.left && cancel.right <= save.left && save.right <= form.right, JSON.stringify([form, cancel, save]));
  }, { width: 360, rooms: [garden] });
});

test("room rename keeps one draft through viewport changes and snapshots", async () => {
  await withPage(async ({ page, choose, emit, dots, hasFocus }) => {
    await choose("Rename");
    const dialog = page.locator(".room-rename-window");
    const field = page.getByRole("textbox", { name: "Name of the room" });
    await field.fill("Orchard draft");
    assert.equal(await dialog.evaluate(node => node.matches(":modal")), true);
    await page.setViewportSize({ width: 360, height: 740 });
    await page.waitForFunction(() => !document.querySelector(".room-rename-window").matches(":modal"));
    assert.equal(await page.locator(".name-edit").count(), 1);
    assert.equal(await field.inputValue(), "Orchard draft");
    await emit(snapshotOf(garden));
    assert.equal(await field.inputValue(), "Orchard draft");
    await page.setViewportSize({ width: 1280, height: 740 });
    await page.waitForFunction(() => document.querySelector(".room-rename-window").matches(":modal"));
    assert.equal(await field.inputValue(), "Orchard draft");
    await page.keyboard.press("Escape");
    await field.waitFor({ state: "detached" });
    assert.equal(await hasFocus(dots), true);
  }, { rooms: [garden] });
});
