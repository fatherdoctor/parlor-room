// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The first ten minutes on the page: the card of an agent that asks, its switches, "Say hello" and the first line of a room.
// A fake plays the routes of docs/designs/first-install.md, sections 4.1 to 4.3, so no request leaves the test and no agent
// gets a message. Every name is invented. tests/test_first_setup.js takes the fake from here.
// The states that come after the first agent, the asking, the passkey mode and a sign-in link moved to
// tests/test_onboard_page_more.js, which takes the fake and the helpers from here. Each file runs only its own
// checks: the 7 declarations here are 9 tests, because the story and the arrival each run at two widths, and the
// 12 declarations there are 12 tests.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const demo = { id: "demo", label: "Demo chat", provider: "claude", kind: "session", send: true };
const WIDTHS = [1280, 360];

const agentOf = (label, extra = {}) => ({ id: `claude-${label.toLowerCase()}`, label, program: "claude",
  folder: `~/work/${label.toLowerCase()}`, handle: label.toLowerCase(), state: "asks", running: true, can_write: true,
  can_wake: true, why: null, write: false, wake: false, since: 1766412000, ...extra });
const allowedOf = (label, extra = {}) => agentOf(label, { state: "allowed", write: true, wake: true, ...extra });
const PLAIN = { can_write: false, can_wake: false, why: "no_terminal" };

async function until(check, words) {
  for (const end = Date.now() + 5000; !await check(); await new Promise(resolve => setTimeout(resolve, 30))) {
    assert.ok(Date.now() < end, words);
  }
}

// `refuse(route, body, server)` gives the answer of a request that the fake does not do. `route` is the last word of the
// address, and "GET" for the list of the agents.
async function withPage(run, { width = 1280, agents = [], chats = [demo], refuse = () => null, start = "", signedIn = true } = {}) {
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
      Object.defineProperty(navigator, "clipboard", { value: { writeText: async words => { window.copied = words; } } });
    });
    const server = { agents: structuredClone(agents), chats, rooms: [], hidden: [], posts: [], asked: 0, reads: 0, signedIn };
    const find = id => server.agents.find(agent => agent.id === id);
    const does = {
      allow: ({ agent, handle, write, wake }) => Object.assign(find(agent), { state: "allowed", handle, write, wake }),
      "not-now": ({ agent }) => find(agent).state === "asks" ? Object.assign(find(agent), { state: "not_now" }) : find(agent),
      powers: ({ agent, ...fields }) => Object.assign(find(agent), fields),
      "take-back": ({ agent }) => Object.assign(find(agent), { state: "taken_back", write: false, wake: false }),
    };
    const listed = () => server.agents.filter(({ state }) => state === "allowed");
    const answerPost = (pathname, body) => {
      const word = pathname.split("/").at(-1);
      server.posts.push([word, body]);
      const refused = refuse(word, body, server);
      if (refused) return refused;
      if (body.agents && word === "allow") return { json: { agents: body.agents.map(does.allow) } };
      if (pathname.startsWith("/api/agents/")) return { json: { agent: does[word](body) } };
      if (word === "enroll") server.signedIn = true;
      if (word !== "rooms") return { json: word === "send" ? { delivery: "confirmed" } : {} };
      const room = { id: "r-00000001", label: body.label, revision: 1, agents: body.agents };
      server.rooms.push(room);
      return { status: 201, json: room };
    };
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (route.request().method() === "POST") return route.fulfill(answerPost(pathname, route.request().postDataJSON()));
      if (pathname === "/api/agents") {
        server.asked += 1;
        return route.fulfill(refuse("GET", null, server) ?? { json: { agents: server.agents } });
      }
      if (pathname === "/api/sessions") {
        server.reads += 1;
        if (!server.signedIn) return route.fulfill({ status: 401, json: { error: "sign in" } });
        return route.fulfill({ json: { site: { name: "Example site", hidden: server.hidden }, sessions: [...server.chats,
          ...listed().map(({ id, label, can_write: send }) => ({ id, label, provider: "claude", kind: "session", send })),
          ...server.rooms.map(({ id, label }) => ({ id, label, kind: "room", form: "group", room_kind: "local" }))] } });
      }
      if (pathname === "/api/rooms") {
        return route.fulfill({ json: { rooms: server.rooms, takes_agents: true, sessions: listed().map(({ id, label, handle, wake }) =>
          ({ id, label, handle, provider: "claude", state: wake ? "ready" : "no_wake", line: wake ? null : "Reads only." })) } });
      }
      if (pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 1 } });
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/${start}`);
    await page.waitForFunction(() => document.documentElement.dataset.look);

    const list = page.locator(width === 360 ? "#mobile-session-list" : "#session-list");
    const streamOf = id => page.waitForFunction(word => window.testStream?.url.endsWith(`=${word}`), id);
    const tools = {
      page, server, list, streamOf, find,
      cardIn: (place, label) => place.locator(`.join-card[data-agent="claude-${label.toLowerCase()}"]`),
      emit: data => page.evaluate(value => window.testStream.dispatchEvent(
        new MessageEvent("snapshot", { data: JSON.stringify(value) })), data),
      talk: (events = []) => tools.emit({ status: "Connected", send: true, generation: "demo-generation", events, pending: [] }),
      // The page skips a refresh while another one runs, so this asks until the list was read.
      refresh: async () => {
        for (const before = server.reads; server.reads === before;) {
          await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
          await page.waitForTimeout(50);
        }
      },
      hide: hidden => page.evaluate(value => {
        Object.defineProperty(document, "hidden", { configurable: true, get: () => value });
        document.dispatchEvent(new Event("visibilitychange"));
      }, hidden),
      showList: async () => { if (width === 360) await page.locator("#open-sessions").click(); },
      openChat: async id => {
        await page.evaluate(word => { location.hash = `s=${word}`; }, id);
        await streamOf(id);
      },
      openDetails: async () => {
        await page.locator("#open-menu").click();
        await page.locator("#open-details").click();
        return page.locator("#details-dialog");
      },
      hasFocus: node => node.evaluate(item => item === document.activeElement),
    };
    await run(tools);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

module.exports = { PLAIN, agentOf, allowedOf, until, withPage };

const powersOf = card => card.getByRole("switch").evaluateAll(nodes => nodes.map(node => [node.checked, node.disabled]));
const OFF = [[false, true], [false, true]];
const ON = [[true, false], [true, false]];

function storyTests() {
  for (const width of WIDTHS) {
    test(`at ${width} px the story: allow, say hello, a second agent, a room of two`, async () => {
      await withPage(async ({ page, server, list, cardIn, streamOf, talk, emit, refresh, showList, openChat }) => {
        const fits = async step => assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), step);
        // Steps 3 and 4: an agent in a plain terminal.
        const first = cardIn(page.locator("#events"), "Rivet");
        await first.waitFor();
        assert.deepEqual(await powersOf(first), OFF);
        await fits("the card");
        await first.getByRole("button", { name: "Allow" }).click();
        await streamOf("claude-rivet");
        assert.deepEqual(server.posts, [["allow", { agent: "claude-rivet", handle: "rivet", write: false, wake: false }]]);
        await page.locator(".chat-lines", { hasText: "parlor-room start-agent claude" }).waitFor();
        await fits("the lines at the box");

        // Steps 5 and 6: one that can be written to.
        server.agents.push(agentOf("Moss"));
        await refresh();
        await showList();
        const second = cardIn(list, "Moss");
        await second.waitFor();
        assert.deepEqual(await powersOf(second), ON);
        await second.getByRole("button", { name: "Allow" }).click();
        await streamOf("claude-moss");
        assert.equal(await page.locator("dialog[open]").count(), 0);

        // Step 7: two presses are one message.
        await talk();
        const hello = page.getByRole("button", { name: "Say hello" });
        await hello.waitFor();
        await hello.evaluate(node => { node.click(); node.click(); });
        await until(() => server.posts.some(([word]) => word === "send"), "the message is sent");
        await hello.waitFor({ state: "detached" });
        const sent = server.posts.filter(([word]) => word === "send");
        assert.deepEqual(sent.map(([, { session }]) => session), ["claude-moss"]);
        const after = page.locator(".after-hello");
        assert.equal(await after.locator("p").count(), 0, "nothing before the answer");
        const answer = [{ id: "1", role: "user", text: sent[0][1].text, timestamp: 1766412100 },
          { id: "2", role: "assistant", text: "I work on the garden plan.", timestamp: 1766412101 }];
        await talk(answer);
        await after.getByText("parlor-room start-agent claude").waitFor();
        assert.equal(await after.getByRole("button", { name: "New room" }).count(), 0);

        // Step 8.
        server.agents.push(agentOf("Kite"));
        await refresh();
        await showList();
        await cardIn(list, "Kite").getByRole("button", { name: "Allow" }).click();
        await streamOf("claude-kite");
        await talk();
        await page.getByRole("button", { name: "Say hello" }).waitFor();
        await openChat("claude-moss");
        await talk(answer);

        // Steps 9 and 10.
        await after.getByRole("button", { name: "New room" }).click();
        const dialog = page.locator("dialog.rooms-dialog[open]");
        const ticks = () => dialog.getByRole("listitem").evaluateAll(rows => rows.map(row => row.querySelector("input").checked));
        await until(async () => (await ticks()).length === 3, "the three agents");
        assert.deepEqual(await ticks(), [false, true, true]);
        await dialog.locator('[data-agent="claude-rivet"]').getByText("Reads only").waitFor();
        await page.keyboard.type("Team");
        await fits("the dialog");
        await dialog.getByRole("button", { name: "Create" }).click();
        await streamOf("r-00000001");
        assert.deepEqual(server.posts.at(-1), ["rooms", { label: "Team", agents: ["claude-moss", "claude-kite"] }]);
        const members = ["moss", "kite-2"].map(handle => ({ id: `claude-${handle}`, handle, label: handle, kind: "live",
          provider: "claude", profile: null, state: "active" }));
        const room = { ...fixture, messages: [], earlier: null, images: {}, mute: { members: [] }, removed: [], members,
          room: { ...fixture.room, id: "r-00000001", label: "Team", needs_mention: true } };
        await emit(room);
        const line = page.locator(".feed > .first-line");
        await line.waitFor();
        for (const handle of ["@everyone", "@moss", "@kite-2"]) assert.ok((await line.textContent()).includes(handle), handle);
        assert.equal(await page.locator(".room .composer textarea").inputValue(), "@everyone ");
        await fits("the room");
        await emit({ ...room, messages: [{ ...fixture.messages[0], text: "Good morning" }] });
        await line.waitFor({ state: "detached" });
      }, { width, chats: [], agents: [agentOf("Rivet", PLAIN)] });
    });
  }
}

function arrivalTests() {
  for (const width of [1440, 412]) {
    test(`at ${width} px the first agent that arrives opens by itself, and a later one does not`, async () => {
      await withPage(async ({ page, server, streamOf, talk, refresh }) => {
        const first = page.locator("#events").getByText("Add your first agent");
        await first.waitFor();
        await refresh();
        assert.equal(await first.isVisible(), true, "an empty list is no choice");
        server.agents.push(allowedOf("Rivet"));
        await refresh();
        await streamOf("claude-rivet");
        await talk();
        await page.getByRole("button", { name: "Say hello" }).waitFor();
        server.agents.push(allowedOf("Moss"));
        await refresh();
        await page.locator('#session-list [data-session="claude-moss"]').waitFor({ state: "attached" });
        assert.equal(new URL(page.url()).hash, "#s=claude-rivet");
        assert.match(await page.evaluate(() => window.testStream.url), /=claude-rivet$/);
      }, { width, chats: [] });
    });
  }
}

function cardTests() {
  test("the card for each kind of agent: the switches, the reason, the field and the name of its folder", async () => {
    const cases = [
      ["both powers", {}, ON, 0, "rivet", "Claude Code"],
      ["one power", { can_wake: false, why: "owner_says_no" }, [[true, false], [false, true]], 1, "rivet", "Claude Code"],
      ["a plain terminal", PLAIN, OFF, 2, "rivet", "Claude Code"],
      ["the owner says no", { ...PLAIN, why: "owner_says_no" }, OFF, 2, "rivet", "Claude Code"],
      ["no handle", { handle: null }, ON, 0, "", "Claude Code"],
      // The name of the program stands on the card, and the command of the terminal stands nowhere on it.
      ["Antigravity", { program: "agy" }, ON, 0, "rivet", "Antigravity"],
    ];
    for (const [name, extra, switches, reasons, handle, program] of cases) {
      await withPage(async ({ list, cardIn, server, hasFocus }) => {
        const card = cardIn(list, "Rivet");
        await card.waitFor();
        assert.deepEqual(await powersOf(card), switches, name);
        assert.equal(await card.locator(".power-line").count(), reasons, name);
        // The two switches say what they do, in the words of the page and not of the terminal.
        assert.deepEqual(await card.locator(".power span").evaluateAll(nodes => nodes.map(node => node.textContent)),
          ["You can write to it", "Let rooms wake this agent"], name);
        // Beside the @ name stand the name of the program and the name of the folder; the raw path and no command do.
        const where = (await card.locator(".join-where").textContent()).replace(/\s+/g, " ");
        assert.deepEqual([where.includes(program), where.includes("rivet"), where.includes("~/work")], [true, true, false], name);
        assert.equal(await card.locator("code").count(), 0, name);
        const field = card.getByLabel("@ name");
        assert.equal(await field.inputValue(), handle, name);
        if (handle) return;
        // Without a word nothing is sent, and the field says what it needs.
        await card.getByRole("button", { name: "Allow" }).click();
        await until(async () => await field.getAttribute("aria-invalid") === "true", name);
        assert.deepEqual([server.posts.length, await hasFocus(field)], [0, true]);
        await field.fill("@Rivet");
        await card.getByRole("button", { name: "Allow" }).click();
        await card.waitFor({ state: "detached" });
        assert.equal(server.posts[0][1].handle, "rivet");
      }, { agents: [agentOf("Rivet", extra)] });
    }
  });

  test("a refusal stands at its place, and what the person typed stays", async () => {
    const line = "The answers cannot be read.";
    const cases = [
      [422, { error: "invalid_handle" }, "field"], [409, { error: "handle_taken" }, "field"],
      [409, { error: "no_terminal" }, "dim"], [409, { error: "owner_says_no" }, "dim"],
      [422, { error: "invalid_setting" }, "card"], [401, { error: "sign in" }, "card"],
      [503, { error: "agents_off", line }, "card"],
      [404, { error: "unknown_agent" }, "gone"], [409, { error: "answered" }, "gone"],
    ];
    for (const [status, json, place] of cases) {
      await withPage(async ({ list, cardIn, hasFocus }) => {
        const card = cardIn(list, "Rivet");
        const field = card.getByLabel("@ name");
        await field.fill("scout");
        await card.getByRole("switch").nth(1).click();
        await card.getByRole("button", { name: "Allow" }).click();
        if (place === "gone") return card.waitFor({ state: "detached" });
        if (place === "dim") await until(async () => (await powersOf(card))[0].join() === "false,true", json.error);
        else await card.getByRole("alert").filter({ hasText: json.line ?? /\w/ }).waitFor();
        assert.equal(await field.getAttribute("aria-invalid"), String(place === "field"), json.error);
        if (place === "field") assert.equal(await hasFocus(field), true, json.error);
        assert.equal(await field.inputValue(), "scout", json.error);
        assert.equal((await powersOf(card))[1][0], false, json.error);
        return undefined;
      }, { agents: [agentOf("Rivet")], refuse: (word, body, server) => {
        if (word !== "allow") return null;
        // The next answer of the list says the same as the refusal.
        if (place === "dim") Object.assign(server.agents[0], PLAIN, { why: json.error });
        if (status === 404) server.agents = [];
        if (json.error === "answered") Object.assign(server.agents[0], { state: "allowed", write: true });
        return { status, json: json.error === "answered" ? { ...json, agent: server.agents[0] } : json };
      } });
    }
  });

  test("two cards keep their own words, and an answer from another device takes one away", async () => {
    await withPage(async ({ server, list, cardIn, refresh }) => {
      await cardIn(list, "Moss").getByLabel("@ name").fill("juniper");
      assert.equal(await cardIn(list, "Rivet").getByLabel("@ name").inputValue(), "rivet");
      server.agents[0].state = "not_now";
      await refresh();
      await cardIn(list, "Rivet").waitFor({ state: "detached" });
      assert.equal(await cardIn(list, "Moss").getByLabel("@ name").inputValue(), "juniper");
      await cardIn(list, "Moss").getByRole("button", { name: "Not now" }).click();
      await cardIn(list, "Moss").waitFor({ state: "detached" });
      assert.deepEqual(server.posts, [["not-now", { agent: "claude-moss" }]]);
    }, { agents: [agentOf("Rivet"), agentOf("Moss")] });
  });

  test("a new card is said once and leaves the draft its focus", async () => {
    await withPage(async ({ page, server, list, cardIn, streamOf, talk, refresh, hasFocus }) => {
      await streamOf("demo");
      await talk();
      const field = page.locator("#message");
      await field.fill("Half a thought");
      await page.evaluate(() => {
        window.said = [];
        const read = () => {
          for (const node of document.querySelectorAll("[role=status]")) {
            if (/wants to join/.test(node.textContent) && node.textContent !== window.said.at(-1)) window.said.push(node.textContent);
          }
        };
        new MutationObserver(read).observe(document.body, { childList: true, subtree: true, characterData: true });
      });
      server.agents.push(agentOf("Rivet"));
      await refresh();
      await cardIn(list, "Rivet").waitFor();
      await page.waitForFunction(() => window.said.length > 0);
      await refresh();
      await page.waitForTimeout(300);
      assert.equal(await page.evaluate(() => window.said.length), 1);
      assert.deepEqual([await field.inputValue(), await hasFocus(field)], ["Half a thought", true]);
    });
  });

  test("a label, a folder and a handle with markup are text", async () => {
    const markup = "<img src=x onerror=alert(1)>";
    const bad = { label: markup, folder: markup, handle: markup };
    await withPage(async ({ page, list, cardIn, openChat }) => {
      await cardIn(list, "Rivet").getByRole("heading", { name: markup }).waitFor();
      await openChat("claude-moss");
      await page.locator(".chat-lines").getByText(markup).first().waitFor();
      assert.equal(await page.locator("img").count(), 0);
    }, { agents: [agentOf("Rivet", bad), allowedOf("Moss", { ...bad, running: false })] });
  });
}

if (require.main === module) {
  storyTests();
  arrivalTests();
  cardTests();
}
