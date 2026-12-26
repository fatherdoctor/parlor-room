// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The question for a chat name in the chat of a new agent, on two devices that share one server. A fake plays the routes, so
// no request leaves the test; tests/test_settings_api.py has the server itself. Every name is invented.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { PLAIN, agentOf, allowedOf, until } = require("./test_onboard_page.js");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const RIVET = "claude-rivet";
const ROOM = "r-00000001";
const PITCH = "Here is one.\n\n[pitch]\nname: Pebble\nlook: rose\nvoice: Dry and short.";
const ASK = "Ask for a pitch", NAME = "Name it yourself", SKIP = "Skip";

// `open` has the IDs of the agents whose question stands, as the server keeps them.
async function withServer(run, { agents, open = [RIVET], width = 1280, refuse = () => null }) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const errors = [];
  const server = { agents: structuredClone(agents), open: new Set(open), given: {}, posts: [], rooms: [] };
  const saveChat = ({ chat, skip_name: skipped, name, room_name: chosen, look, face }) => {
    const given = server.given[chat] ??= {};
    for (const [key, value] of Object.entries({ name, room_name: chosen, look, face })) if (value !== undefined) given[key] = value;
    if (skipped || chosen) server.open.delete(chat);
    return { chat, agent: chat, given: givenOf(chat) };
  };
  const givenOf = id => ({ ...server.given[id], ...(server.open.has(id) ? { ask_name: true } : {}) });
  const answerPost = (pathname, body) => {
    server.posts.push([pathname, body]);
    const refused = refuse(pathname, body);
    if (refused) return refused;
    if (pathname === "/api/settings/chat") return { json: saveChat(body) };
    if (pathname === "/api/agents/allow") {
      const { agent, ...fields } = body;
      return { json: { agent: Object.assign(server.agents.find(({ id }) => id === agent), fields, { state: "allowed" }) } };
    }
    return { json: {} };
  };
  const sessions = () => [
    ...server.agents.filter(({ state }) => state === "allowed").map(({ id, label, can_write: send }) =>
      ({ id, label, provider: "claude", kind: "session", send, given: givenOf(id) })),
    ...server.rooms,
  ];
  const device = async () => {
    const page = await (await browser.newContext({ viewport: { width, height: 740 } })).newPage();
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
    let reads = 0;
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (route.request().method() === "POST") return route.fulfill(answerPost(pathname, route.request().postDataJSON()));
      if (pathname === "/api/agents") return route.fulfill({ json: { agents: server.agents } });
      if (pathname === "/api/sessions") {
        reads += 1;
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: sessions() } });
      }
      if (pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 1 } });
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/`);
    await page.waitForFunction(() => document.documentElement.dataset.look);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    const streamOf = id => page.waitForFunction(word => window.testStream?.url.endsWith(`=${word}`), id);
    return {
      page, emit, streamOf,
      question: page.locator(".name-question"),
      button: name => page.getByRole("button", { name, exact: true }),
      box: page.locator("#message"),
      open: async id => {
        await page.evaluate(word => { location.hash = `s=${word}`; }, id);
        await streamOf(id);
      },
      talk: (events = []) => emit({ status: "Connected", send: true, generation: "demo-generation", events, pending: [] }),
      // The page skips a refresh while another one runs, so this asks until the list was read.
      refresh: async () => {
        for (const before = reads; reads === before;) {
          await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
          await page.waitForTimeout(50);
        }
      },
      fits: async controls => {
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth
          && document.getElementById("history").scrollWidth <= document.getElementById("history").clientWidth), "nothing scrolls sideways");
        for (const control of controls) {
          const { width: wide, height } = await control.boundingBox();
          assert.ok(wide >= 44 && height >= 44, `${wide} x ${height}`);
        }
      },
    };
  };
  try {
    await run({ server, device, chatPosts: () => server.posts.filter(([pathname]) => pathname === "/api/settings/chat") });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

for (const width of [1280, 360]) {
  test(`at ${width} px a new agent is asked about in its own chat on two devices, and its pitch names it`, async () => {
    await withServer(async ({ server, device, chatPosts }) => {
      const one = await device();
      await one.page.locator("#events").getByRole("button", { name: "Allow" }).click();
      await one.streamOf(RIVET);
      await one.talk();
      await one.question.waitFor();
      const two = await device();
      await two.open(RIVET);
      await two.question.waitFor();
      await one.fits([ASK, NAME, SKIP].map(one.button));

      // The request goes into the box, below the words of the person. The person sends it.
      await one.box.fill("My own words");
      await one.button(ASK).click();
      await one.button(ASK).click();
      const draft = await one.box.inputValue();
      assert.match(draft, /^My own words\n/);
      assert.deepEqual([draft.split("[pitch]").length, draft.includes("@everyone")], [2, false], "one request, for one agent");
      assert.equal(await one.box.evaluate(node => node === document.activeElement), true);
      assert.deepEqual(server.posts.map(([pathname]) => pathname), ["/api/agents/allow"], "nothing is sent by itself");

      await one.talk([{ id: "1", role: "user", text: draft, timestamp: 1766412100 },
        { id: "2", role: "assistant", text: PITCH, timestamp: 1766412101 }]);
      const use = one.button("Use Pebble");
      await use.waitFor();
      await one.fits([use]);
      await use.click();
      await one.question.waitFor({ state: "detached" });
      assert.deepEqual(chatPosts().map(([, body]) => body), [{ chat: RIVET, room_name: "Pebble", look: "rose" }]);
      await two.refresh();
      await two.question.waitFor({ state: "detached" });

      // A new room, also one of an agent without a name, asks nothing.
      const members = [{ ...fixture.members[0], id: "claude-moss", handle: "moss", label: "Moss",
        profile: { name: null, look: null, face: null } }];
      server.rooms.push({ id: ROOM, label: "Garden", kind: "room", form: "group", room_kind: "local" });
      await one.refresh();
      await one.open(ROOM);
      await one.emit({ ...fixture, room: { ...fixture.room, id: ROOM, label: "Garden" }, members, messages: [], earlier: null, images: {} });
      await one.page.locator(".room .empty-room").waitFor();
      assert.equal(await one.question.count(), 0);
      for (const name of [ASK, NAME, SKIP]) assert.equal(await one.button(name).count(), 0, name);
    }, { width, agents: [agentOf("Rivet")] });
  });
}

test("the other two answers end the question on both devices", async () => {
  const cases = [
    ["Skip", async ({ button }) => button(SKIP).dblclick(), { chat: RIVET, skip_name: true }],
    ["a name of the person", async ({ page, button }) => {
      await button(NAME).click();
      const dialog = page.locator("dialog.rename[open]");
      await dialog.locator("#rename-name").fill("Pebble");
      await dialog.getByRole("button", { name: "Save" }).click();
      await dialog.waitFor({ state: "detached" });
    }, { chat: RIVET, room_name: "Pebble" }],
  ];
  for (const [what, answer, body] of cases) {
    await withServer(async ({ device, chatPosts }) => {
      const [one, two] = [await device(), await device()];
      for (const { open, talk, question } of [one, two]) {
        await open(RIVET);
        await talk();
        await question.waitFor();
      }
      await answer(one);
      await one.question.waitFor({ state: "detached" });
      assert.deepEqual(chatPosts().map(([, sent]) => sent), [body], what);
      await two.refresh();
      await two.question.waitFor({ state: "detached" });
      const three = await device();
      await three.open(RIVET);
      await three.talk();
      await three.page.waitForTimeout(200);
      assert.equal(await three.question.count(), 0, `${what}: a new device`);
    }, { agents: [allowedOf("Rivet")] });
  }
});

test("who is asked about, and what the card offers", async () => {
  const cases = [
    ["a new agent", {}, [RIVET], [ASK, NAME, SKIP]],
    ["one that the page cannot write to", { ...PLAIN, write: false }, [RIVET], [NAME, SKIP]],
    ["one with the switch off", { write: false }, [RIVET], [NAME, SKIP]],
    ["one from before, or with an answer", {}, [], []],
  ];
  for (const [what, extra, open, offers] of cases) {
    await withServer(async ({ device }) => {
      const { page, open: openChat, talk, question } = await device();
      await openChat(RIVET);
      await talk();
      const shown = () => question.getByRole("button").allTextContents();
      // The answer about the switches can come after the list.
      if (offers.length) await until(async () => String(await shown()) === String(offers), what);
      await page.waitForTimeout(200);
      assert.deepEqual(await shown(), offers, what);
    }, { agents: [allowedOf("Rivet", extra)], open });
  }
});

test("a refused Skip leaves the question, with a line that says so", async () => {
  await withServer(async ({ device }) => {
    const { open, talk, question, button } = await device();
    await open(RIVET);
    await talk();
    await button(SKIP).click();
    await question.getByRole("alert").filter({ hasText: /\S/ }).waitFor();
    assert.equal(await button(SKIP).isVisible(), true);
  }, { agents: [allowedOf("Rivet")],
    refuse: pathname => pathname === "/api/settings/chat" ? { status: 503, json: { error: "room_unavailable" } } : null });
});
