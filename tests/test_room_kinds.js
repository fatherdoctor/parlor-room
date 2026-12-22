// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The kind of a room in words, the heading of the rooms in the chat list, and the direct room. Every name is invented, and no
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

// The picker comes from another file of the module. This stands in for it.
const replaced = {
  "/room-feed/mention-picker.js": `import { html } from "../vendor/preact-htm.js";
    export function MentionPicker() { return html\`<ul class="picker"><li>Test picker</li></ul>\`; }`,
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
const openKind = async (page, name) => {
  await page.locator("#open-menu").click();
  await page.getByRole("menuitem", { name, exact: true }).click();
  await page.locator("dialog[open]").waitFor();
};
const kindText = page => page.locator(".room-kind").innerText();

// --- The chat list ---

test("the rooms have a heading, and a direct room stands above it with the chats, whatever the order of the server", async () => {
  await withPage([desk, chat, direct], async ({ page, emit, refresh }) => {
    const all = ["demo", "planner-chat", "h2 Rooms", "desk"];
    await waitForList(page, all);
    await waitForList(page, all, "#mobile-session-list");

    await refresh([direct, desk, chat, { ...chat, id: "late", label: "Late chat" }]);
    await waitForList(page, ["planner-chat", "demo", "late", "h2 Rooms", "desk"]);
    await refresh([desk, direct]);
    await waitForList(page, ["planner-chat", "h2 Rooms", "desk"]);
    await refresh([desk]);
    await waitForList(page, ["h2 Rooms", "desk"]);
    // This server has no route for rooms, so without a room there is no heading and no button.
    await refresh([chat]);
    await waitForList(page, ["demo"]);

    await refresh([chat, desk]);
    await waitForList(page, ["demo", "h2 Rooms", "desk"]);
    await rowOf(page, "desk").click();
    await page.waitForFunction(() => window.testStream.url === "/api/room/events?room=desk");
    await emit(fixture);
    await page.locator(".room .message").first().waitFor();
  }, { hash: "#s=demo" });
});

test("a new draw of the list moves no row and keeps the focus", async () => {
  await withPage([desk, chat, direct], async ({ page, emit }) => {
    await waitForList(page, ["demo", "planner-chat", "h2 Rooms", "desk"]);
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
  const odd = { ...desk, id: "odd", label: "Odd", room_kind: "constructor" };
  await withPage([chat, desk, direct, odd], async ({ page }) => {
    await rowOf(page, "desk").getByText("Local · 1 person · 2 agents", { exact: true }).waitFor();
    assert.doesNotMatch(await rowOf(page, "planner-chat").textContent(), /Local|person/, "a direct room is a chat with one agent");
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
    await page.locator(".room .message").first().waitFor();
    assert.equal(await page.locator(".room-title").textContent(), "Desk", "a local room has only its name in the head");
    assert.equal(await page.getByText("count as typed").count(), 0, "the sentence is behind the word in the menu");
    await openKind(page, "Local room");
    await page.locator("dialog[open]").getByText("Your messages here count as typed in each agent's terminal.").waitFor();
    await page.keyboard.press("Escape");
    await page.locator("dialog[open]").waitFor({ state: "detached" });
    assert.equal(await page.evaluate(() => document.activeElement.id), "open-menu");

    await emit({ ...fixture, room: { ...fixture.room, label: "Annex", kind: "shared" } });
    await page.locator(".room-kind", { hasText: "Shared room" }).waitFor();
    assert.equal(await kindText(page), "Shared room · Requests, not approvals");
    // The target is higher than the word: 20 pixels above and below its middle still press it.
    assert.ok(await page.locator(".room-kind").evaluate(node => {
      const { left, top, height } = node.getBoundingClientRect();
      return [-20, 20].every(step => document.elementFromPoint(left + 5, top + height / 2 + step) === node);
    }), "the word is a full target");
    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await kindText(page), "Shared room · Requests only");
    await page.getByRole("button", { name: "Shared room · Requests only", exact: true }).click();
    await page.locator("dialog[open]").getByText("Your messages here are requests, not approvals.").waitFor();
    await page.keyboard.press("Escape");
    await page.setViewportSize({ width: 1280, height: 720 });
    assert.equal(await page.locator(".room-title h1").textContent(), "Annex");
    assert.match(await rowOf(page, "desk").textContent(), /Shared · 1 person · 2 agents/);

    await emit({ ...fixture, room: { ...fixture.room, kind: "other" } });
    await page.locator(".room-kind").waitFor({ state: "detached" });
  });
});

test("on a phone the head keeps its title and its line inside the page", async () => {
  await withPage([desk], async ({ page, emit }) => {
    await emit({ ...fixture, room: { ...fixture.room, label: "A room with quite a long name for a phone" } });
    await page.locator(".room .message").first().waitFor();
    const sizes = await page.locator(".room-head").evaluate(head => {
      const box = selector => head.querySelector(selector).getBoundingClientRect();
      return { title: box(".room-title"), faces: box(".face-row"),
        page: document.documentElement.scrollWidth };
    });
    assert.ok(sizes.page <= 360, "the page does not scroll sideways");
    assert.ok(sizes.title.width >= 100, `the title has ${sizes.title.width} px`);
    assert.ok(sizes.faces.top < sizes.title.bottom, "the faces stay beside the title");
  }, { viewport: { width: 360, height: 740 } });
});

// --- The direct room ---

test("a direct room has its member's label, its kind, and needs no handle", async () => {
  await withPage([direct], async ({ page, emit }) => {
    await emit(directSnapshot);
    await page.getByText("Every message is for Planner: no @ is needed.").waitFor();
    assert.equal(await page.getByRole("button", { name: "Mention a member" }).count(), 0, "there is nobody to pick");
    assert.equal(await page.locator(".room-title h1").textContent(), "Planner");
    assert.match(await rowOf(page, direct.id).textContent(), /^\s*Planner\s*Connected/);
    await openKind(page, "Local chat");
    await page.keyboard.press("Escape");
    await emit({ ...directSnapshot, room: { ...directSnapshot.room, kind: "shared" } });
    await page.locator(".room-kind", { hasText: "Shared chat" }).waitFor();
    assert.match(await kindText(page), /^Shared chat/);
    await emit(directSnapshot);
    await page.locator(".room-kind").waitFor({ state: "detached" });
    assert.equal(await page.locator(".empty-room .room-line").textContent(),
      "Your messages here count as typed in each agent's terminal.");
    assert.equal(await page.getByText("Name a member with @").isVisible(), false);

    await page.getByRole("button", { name: "Write to Planner" }).click();
    const field = page.locator(".room .composer textarea");
    assert.equal(await field.evaluate(node => node === document.activeElement), true);
    assert.equal(await field.inputValue(), "");
  });
});
