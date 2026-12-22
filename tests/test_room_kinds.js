// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The kind of a room in words, the two headings of the chat list, and the direct room. Every name is invented, and no
// request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const chat = { id: "demo", label: "Demo chat", provider: "claude", kind: "session" };
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const direct = { id: "planner-chat", label: "Planner room", kind: "room", form: "direct", room_kind: "local" };
const directSnapshot = {
  ...fixture, messages: [], earlier: null, receipts: {}, images: {}, mute: { active: [] },
  room: { ...fixture.room, id: direct.id, label: direct.label, form: "direct" }, members: [fixture.members[1]],
};

// The picker and the two kinds of menu entries come from other files of the module. These stand in for them, so the
// tests show what the view does with whatever those files draw or export.
const source = name => fs.readFileSync(path.join(web, "room-feed", name), "utf8");
const entry = (id, label) => `\nentries.push({ id: "${id}", label: "${label}", order: 90, run() {} });\n`;
const replaced = {
  "/room-feed/mention-picker.js": `import { html } from "../vendor/preact-htm.js";
    export function MentionPicker() { return html\`<ul class="picker"><li>Test picker</li></ul>\`; }
    export function SendPreview() { return null; }`,
  "/room-feed/turn.js": source("turn.js") + entry("test-ask", "Test ask everyone"),
  "/room-feed/image.js": source("image.js") + entry("test-image", "Test add image"),
};

async function withPage(sessions, run, { hash = "", viewport = { width: 1280, height: 720 } } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport });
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
    const server = { sessions, reads: 0 };
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") {
        server.reads += 1;
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: server.sessions } });
      }
      if (url.pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0,
          member_count: url.searchParams.get("room") === direct.id ? 1 : 2, paused: false, muted: false } });
      }
      if (Object.hasOwn(replaced, url.pathname)) {
        return route.fulfill({ contentType: "text/javascript", body: replaced[url.pathname] });
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/${hash}`);
    await page.waitForFunction(() => window.testStream);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    // The page skips a refresh while another one runs, so this asks until the new list was read.
    const refresh = async next => {
      server.sessions = next;
      const before = server.reads;
      while (server.reads === before) {
        await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
        await new Promise(resolve => setTimeout(resolve, 50));
      }
    };
    await run({ page, emit, refresh });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

// The list from top to bottom: a heading by its level and words, a row by its ID.
const waitForList = (page, expected, list = "#session-list") => page.waitForFunction(([selector, wanted]) => {
  const found = Array.from(document.querySelector(selector).children,
    node => node.dataset.session ?? `${node.localName} ${node.textContent}`);
  return JSON.stringify(found) === JSON.stringify(wanted);
}, [list, expected], { timeout: 5000 });
const rowOf = (page, id) => page.locator(`#session-list [data-session="${id}"]`);
const kindText = page => page.locator(".room-kind").innerText();

// --- The chat list ---

test("one list has two headings, with a direct room under Chats, whatever the order of the server", async () => {
  await withPage([desk, chat, direct], async ({ page, emit, refresh }) => {
    const all = ["h2 Chats", "demo", "planner-chat", "h2 Rooms", "desk"];
    await waitForList(page, all);
    await waitForList(page, all, "#mobile-session-list");

    await refresh([direct, desk, chat, { ...chat, id: "late", label: "Late chat" }]);
    await waitForList(page, ["h2 Chats", "planner-chat", "demo", "late", "h2 Rooms", "desk"]);
    await refresh([desk, direct]);
    await waitForList(page, ["h2 Chats", "planner-chat", "h2 Rooms", "desk"]);
    await refresh([desk]);
    await waitForList(page, ["h2 Rooms", "desk"]);
    await refresh([chat]);
    await waitForList(page, ["demo"]);

    await refresh([chat, desk]);
    await waitForList(page, ["h2 Chats", "demo", "h2 Rooms", "desk"]);
    await rowOf(page, "desk").click();
    await page.waitForFunction(() => window.testStream.url === "/api/room/events?room=desk");
    await emit(fixture);
    await page.locator(".room-kind").waitFor();
  }, { hash: "#s=demo" });
});

test("a new draw of the list moves no row and keeps the focus", async () => {
  await withPage([desk, chat, direct], async ({ page, emit }) => {
    await waitForList(page, ["h2 Chats", "demo", "planner-chat", "h2 Rooms", "desk"]);
    await emit(fixture);
    await rowOf(page, "desk").focus();
    await page.evaluate(() => {
      window.changes = 0;
      new MutationObserver(records => { window.changes += records.length; })
        .observe(document.querySelector("#session-list"), { childList: true });
    });
    await emit(fixture);
    await emit(fixture);
    assert.equal(await page.evaluate(() => window.changes), 0);
    assert.equal(await page.evaluate(() => document.activeElement.dataset.session), "desk");
  }, { hash: "#s=desk" });
});

test("the kind is a word in the text of the row, and an unknown kind is not called local", async () => {
  const odd = { ...direct, id: "odd", label: "Odd", room_kind: "constructor" };
  await withPage([chat, desk, direct, odd], async ({ page }) => {
    await rowOf(page, "desk").getByText("Local · 1 person · 2 agents", { exact: true }).waitFor();
    await rowOf(page, "planner-chat").getByText("Local · 1 person · 1 agent", { exact: true }).waitFor();
    await page.getByRole("button", { name: /^Desk Local · 1 person · 2 agents/ }).first().waitFor();
    await rowOf(page, "odd").getByText("1 person · 2 agents", { exact: true }).waitFor();
    assert.doesNotMatch(await rowOf(page, "odd").textContent(), /Local|Shared/);
  }, { hash: "#s=demo" });
});

// --- The head of the view ---

test("the head follows the room key of the snapshot", async () => {
  await withPage([desk], async ({ page, emit }) => {
    await page.locator(".room-head").waitFor();
    assert.equal(await page.locator(".room-kind").count(), 0, "nothing is promised before the snapshot");
    await emit(fixture);
    await page.locator(".room-kind").waitFor();
    assert.equal(await kindText(page), "Local room");
    const target = await page.locator(".room-kind").boundingBox();
    assert.ok(target.height >= 44 && target.width >= 44, "the word is a full target");
    assert.equal(await page.getByText("count as typed").count(), 0, "the sentence is one tap away");
    await page.getByRole("button", { name: "Local room: what this means" }).click();
    await page.locator("dialog[open]").getByText("Your messages here count as typed in each agent's terminal.").waitFor();
    await page.keyboard.press("Escape");
    await page.locator("dialog[open]").waitFor({ state: "detached" });
    assert.equal(await page.locator(".direct-line").count(), 0);

    await emit({ ...fixture, room: { ...fixture.room, label: "Annex", kind: "shared" } });
    await page.locator(".room-kind", { hasText: "Shared room" }).waitFor();
    assert.equal(await kindText(page), "Shared room · Requests, not approvals");
    assert.equal(await page.locator(".room-title h1").textContent(), "Annex");
    assert.match(await rowOf(page, "desk").textContent(), /Shared · 1 person · 2 agents/);

    await emit({ ...fixture, room: { ...fixture.room, kind: "other" } });
    await page.locator(".room-kind").waitFor({ state: "detached" });
  });
});

test("on a phone the head keeps its title and its line inside the page", async () => {
  await withPage([desk], async ({ page, emit }) => {
    await emit({ ...fixture, room: { ...fixture.room, label: "A room with quite a long name for a phone" } });
    await page.locator(".room-kind").waitFor();
    const sizes = await page.locator(".room-head").evaluate(head => {
      const box = selector => head.querySelector(selector).getBoundingClientRect();
      return { title: box(".room-title"), faces: box(".open-members"), about: box(".room-about"),
        buttons: ["#open-sessions", "#open-menu"].map(name => document.querySelector(name).getBoundingClientRect().bottom),
        page: document.documentElement.scrollWidth };
    });
    assert.ok(sizes.page <= 360, "the page does not scroll sideways");
    assert.ok(sizes.title.width >= 100, `the title has ${sizes.title.width} px`);
    assert.ok(sizes.faces.top < sizes.title.bottom, "the faces stay beside the title");
    assert.ok(sizes.about.top >= sizes.title.bottom, "the kind is below the title");
    for (const bottom of sizes.buttons) assert.ok(sizes.about.top >= bottom - 1, "no button lies on the kind");
  }, { viewport: { width: 360, height: 740 } });
});

// --- The direct room ---

const menuItems = async page => {
  await page.getByRole("button", { name: "Add to the message" }).click();
  await page.locator(".entry-menu").waitFor();
  return page.locator(".entry-menu [role=menuitem]").allTextContents();
};

test("a group room shows the picker and Ask everyone", async () => {
  await withPage([desk], async ({ page, emit }) => {
    await emit(fixture);
    await page.locator(".picker").waitFor();
    const items = await menuItems(page);
    for (const label of ["Test ask everyone", "Test add image"]) assert.ok(items.includes(label), label);
  });
});

test("a direct room shows no picker and no Ask everyone, and keeps the image entry", async () => {
  await withPage([direct], async ({ page, emit }) => {
    await page.locator(".room .composer").waitFor();
    assert.equal(await page.locator(".picker").count(), 0, "the entry of the list is enough");
    assert.equal(await page.getByRole("button", { name: "Mention a member" }).count(), 0, "there is nobody to pick");
    await emit(directSnapshot);
    await page.locator(".direct-line").waitFor();
    assert.equal(await page.locator(".picker").count(), 0);
    const items = await menuItems(page);
    assert.ok(items.includes("Test add image"));
    assert.doesNotMatch(items.join("\n"), /everyone/i);
  });
});

test("a direct room has its member's label, its kind, and needs no handle", async () => {
  await withPage([direct], async ({ page, emit }) => {
    await emit(directSnapshot);
    await page.locator(".direct-line").waitFor();
    assert.equal(await page.locator(".room-title h1").textContent(), "Planner");
    assert.match(await rowOf(page, direct.id).textContent(), /^Planner Local · 1 person · 1 agent/);
    assert.equal(await kindText(page), "Local room");
    assert.equal(await page.locator(".empty-room .room-line").textContent(),
      "Your messages here count as typed in each agent's terminal.");
    assert.equal(await page.locator(".direct-line").innerText(),
      "Codex agent, per-turn runner. Every message is for Planner: no @ is needed.");
    assert.equal(await page.getByText("Name a member with @").isVisible(), false);

    await page.getByRole("button", { name: "Write to Planner" }).click();
    const field = page.locator(".room .composer textarea");
    assert.equal(await field.evaluate(node => node === document.activeElement), true);
    assert.equal(await field.inputValue(), "");
  });
});
