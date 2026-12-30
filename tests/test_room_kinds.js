// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The kind of a room in words, the heading of the rooms in the chat list, and the direct room. Every name is invented, and no
// request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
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

// `fresh` is true for a page that opens no chat. `summaries` is what the server says of a room beside the usual, by its ID: the
// values, or a function that gives them, also later.
async function withPage(sessions, run, { hash = "", viewport = { width: 1280, height: 720 }, fresh = false, summaries = {} } = {}) {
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
    await page.route(`${origin}/**`, async route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") {
        server.reads += 1;
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: server.sessions } });
      }
      if (url.pathname === "/api/room/summary") {
        const room = url.searchParams.get("room");
        const own = typeof summaries[room] === "function" ? await summaries[room]() : summaries[room];
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0,
          member_count: room === direct.id ? 1 : 2, paused: false, muted: false, ...own } });
      }
      if (Object.hasOwn(replaced, url.pathname)) {
        return route.fulfill({ contentType: "text/javascript", body: replaced[url.pathname] });
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/${hash}`);
    if (fresh) await page.locator("#session-list [data-session]").first().waitFor();
    else await page.waitForFunction(() => window.testStream);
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
    await run({ page, emit, refresh, server });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

// The list from top to bottom: a heading by its level and words, a row by its ID. The note of the order is in the list
// too: while it says nothing, a person sees and hears nothing of it, and it is no part of the order.
const waitForList = (page, expected, list = "#session-list") => page.waitForFunction(([selector, wanted]) => {
  const found = Array.from(document.querySelector(selector).children)
    .filter(node => node.getAttribute("role") !== "status" || node.textContent)
    .map(node => node.dataset.session ?? `${node.localName} ${node.textContent}`);
  return JSON.stringify(found) === JSON.stringify(wanted);
}, [list, expected], { timeout: 5000 });
const rowOf = (page, id) => page.locator(`#session-list [data-session="${id}"]`);
// The state and the details of a room's row. A phone shows them as one line. A wide page has the state as the label of the
// dot, and keeps the details for a screen reader: in a box of one pixel, which is no part of what the eye sees.
const waitForLine = async (row, state, detail) => {
  await row.getByRole("img", { name: state, exact: true }).waitFor();
  const line = row.getByText(`${state} · ${detail}`, { exact: true });
  if (row.page().viewportSize().width <= 704) return line.waitFor();
  const spoken = row.getByText(detail, { exact: true });
  await spoken.waitFor();
  const { width, height } = await spoken.boundingBox();
  assert.deepEqual([width, height].map(Math.round), [1, 1],`"${detail}" is for a screen reader only`);
  assert.equal(await line.isVisible(), false, "a wide page does not show the line");
};
const openKind = async (page, name) => {
  await page.locator("#open-menu").click();
  await page.getByRole("menuitem", { name, exact: true }).click();
  await page.locator("dialog[open]").waitFor();
};
const kindText = page => page.locator(".room-kind").innerText();

// --- The chat list ---

test("the rooms have a heading, and a direct room stands above it with the chats, whatever the order of the server", async () => {
  await withPage([desk, chat, direct], async ({ page, emit, refresh }) => {
    const all = ["h2 Agents", "demo", "planner-chat", "h2 Rooms", "desk"];
    await waitForList(page, all);
    await waitForList(page, all, "#mobile-session-list");

    await refresh([direct, desk, chat, { ...chat, id: "late", label: "Late chat" }]);
    await waitForList(page, ["h2 Agents", "planner-chat", "demo", "late", "h2 Rooms", "desk"]);
    await refresh([desk, direct]);
    await waitForList(page, ["h2 Agents", "planner-chat", "h2 Rooms", "desk"]);
    await refresh([desk]);
    await waitForList(page, ["h2 Rooms", "desk"]);
    // This server has no route for rooms, so without a room there is no heading and no button.
    await refresh([chat]);
    await waitForList(page, ["h2 Agents", "demo"]);

    await refresh([chat, desk]);
    await waitForList(page, ["h2 Agents", "demo", "h2 Rooms", "desk"]);
    await rowOf(page, "desk").click();
    await page.waitForFunction(() => window.testStream.url === "/api/room/events?room=desk");
    await emit(fixture);
    await page.locator(".room .message").first().waitFor();
  }, { hash: "#s=demo" });
});

test("a new draw of the list moves no row and keeps the focus", async () => {
  await withPage([desk, chat, direct], async ({ page, emit }) => {
    await waitForList(page, ["h2 Agents", "demo", "planner-chat", "h2 Rooms", "desk"]);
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

const VIEWS = [{ width: 412, height: 892 }, { width: 1440, height: 900 }];

for (const viewport of VIEWS) {
  test(`at ${viewport.width} px the kind is a word in the text of the row, and an unknown kind is not called local`, async () => {
    const odd = { ...desk, id: "odd", label: "Odd", room_kind: "constructor" };
    const annex = { ...desk, id: "annex", label: "Annex", room_kind: "shared" };
    await withPage([chat, desk, direct, odd, annex], async ({ page }) => {
      const drawer = viewport.width < 700;
      if (drawer) await page.locator("#open-sessions").click();
      const row = id => page.locator(`${drawer ? "#mobile-session-list" : "#session-list"} [data-session="${id}"]`);
      await waitForLine(row("desk"), "Connected", "2 agents");
      assert.doesNotMatch(await row("desk").textContent(), /Local|person/, "the usual kind is not said");
      assert.doesNotMatch(await row("planner-chat").textContent(), /Local|person|agents/, "a direct room is a chat with one agent");
      await waitForLine(row("odd"), "Connected", "2 agents");
      assert.doesNotMatch(await row("odd").textContent(), /Local|Shared/);
      await waitForLine(row("annex"), "Connected", "Shared · 2 agents");
      // What a screen reader says of the whole row: the state once, and the details.
      await page.getByRole("button", { name: /^Desk Connected 2 agents/ }).waitFor();
      await page.getByRole("button", { name: /^Annex Connected Shared · 2 agents/ }).waitFor();
    }, { viewport, hash: "#s=demo" });
  });
}

const talkedAt = 1797724890;
const longName = "A room for the plan of the garden and of the house beside it."; // 61 with the dot
const writable = { ...chat, send: true, summary: { status: "Connected", lastActivity: talkedAt } };
const second = { ...writable, id: "late", label: longName.slice(0, 60) };

for (const viewport of VIEWS) {
  test(`at ${viewport.width} px every row has one height and one left edge, in the usual and in the largest text`, async () => {
    const orchard = { ...desk, id: "orchard", label: longName.slice(0, 60), room_kind: "shared" };
    const summaries = { desk: { last_at: talkedAt, last_seq: 2 }, orchard: { last_at: talkedAt } };
    await withPage([writable, second, direct, desk, orchard], async ({ page, refresh }) => {
      await waitForLine(rowOf(page, "orchard"), "Connected", "Shared · 2 agents");
      await waitForLine(rowOf(page, "desk"), "Connected", "2 agents");
      await rowOf(page, "desk").locator('[data-face="house"]').waitFor();
      // The room with a count and the ones without have one height too, and a chat that comes is not opened.
      summaries.desk = { last_at: talkedAt, last_seq: 5, new_to_person: 100 };
      await refresh([writable, second, { ...writable, id: "third", label: "Third chat" }, direct, desk, orchard]);
      await rowOf(page, "desk").getByText("More than 99 unread messages for you").waitFor();
      await rowOf(page, "third").waitFor();
      assert.equal(await page.locator('#session-list [aria-current="true"]').count(), 0);

      for (const size of ["standard", "extra-large"]) {
        await page.evaluate(value => { document.documentElement.dataset.textSize = value; }, size);
        const { rows, headings, wide } = await page.locator("#session-list").evaluate(list => {
          const box = node => node.getBoundingClientRect();
          return {
            wide: document.documentElement.scrollWidth,
            headings: [...list.querySelectorAll("h2")].map(node => {
              const range = document.createRange();
              range.selectNodeContents(node);
              return box(range).left;
            }),
            rows: [...list.querySelectorAll("[data-session]")].map(row => {
              const [name, time, face] = ["strong", "time", ".face"].map(part => row.querySelector(part));
              return { id: row.dataset.session, height: box(row).height, left: box(row).left, right: box(row).right, face: box(face).left,
                name: [box(name).left, box(name).right], time: [box(time).left, box(time).right], hidden: time.hidden,
                cut: name.scrollWidth > name.clientWidth && getComputedStyle(name).textOverflow === "ellipsis",
                title: name.closest("[title]").title, picture: face.dataset.face };
            }),
          };
        });
        const words = `${size}: ${JSON.stringify(rows)}`;
        assert.equal(rows.length, 6);
        assert.ok(wide <= viewport.width, words);
        for (const row of rows) {
          for (const part of ["height", "left", "face"]) assert.ok(Math.abs(row[part] - rows[0][part]) <= .5, `${part}, ${words}`);
          assert.ok(Math.abs(row.name[0] - rows[0].name[0]) <= .5, words);
          if (row.id === direct.id) continue; // Nobody wrote in it, so it has no time.
          assert.equal(row.hidden, false, words);
          // The time stands on the second line under the name, beside the state, inside the row.
          assert.ok(row.time[0] >= row.name[0] && row.time[1] <= row.right, words);
        }
        for (const left of headings) assert.ok(Math.abs(left - rows[0].face) <= 1, `a heading at ${left}, ${words}`);
        for (const row of rows.filter(({ id }) => ["late", "orchard"].includes(id))) {
          assert.deepEqual([row.cut, row.title], [true, longName.slice(0, 60)], words);
        }
        const [one, two] = ["desk", "orchard"].map(id => rows.find(row => row.id === id).picture);
        assert.deepEqual([one, two], ["house", "table"]);
      }
    }, { viewport, fresh: true, summaries });
  });

  test(`at ${viewport.width} px the time of a room does not jump when it is opened and left`, async () => {
    const later = { ...fixture.messages[2], seq: 416, id: "aa000000000000000000000000000416", kind: "note", timestamp: talkedAt + 600 };
    await withPage([writable, desk], async ({ page, emit }) => {
      const list = viewport.width < 700 ? "#mobile-session-list" : "#session-list";
      const press = async id => {
        if (viewport.width < 700) await page.locator("#open-sessions").click();
        await page.locator(`${list} [data-session="${id}"]`).click();
      };
      const timeIs = seconds => page.waitForFunction(iso =>
        document.querySelector('#session-list [data-session="desk"] time').getAttribute("datetime") === iso,
      new Date(seconds * 1000).toISOString(), { timeout: 5000 });
      await timeIs(talkedAt);
      await page.evaluate(() => {
        window.times = new Set();
        const read = () => window.times.add(document.querySelector('#session-list [data-session="desk"] time').getAttribute("datetime"));
        read();
        new MutationObserver(read).observe(document.querySelector("#session-list"), { subtree: true, childList: true, attributes: true });
      });
      await press("desk");
      await page.waitForFunction(() => window.testStream.url.startsWith("/api/room/events"));
      await emit({ ...fixture, messages: [...fixture.messages, later] });
      await page.locator('.feed [data-seq="416"]').waitFor({ state: "attached" });
      await press("demo");
      await page.waitForFunction(() => window.testStream.url.startsWith("/api/events"));
      await page.waitForTimeout(100);
      assert.equal(await page.evaluate(() => window.times.size), 1, "before, during and after the visit");

      // A message that comes during a visit counts, also after it, when the last summary is older.
      await press("desk");
      await page.waitForFunction(() => window.testStream.url.startsWith("/api/room/events"));
      await emit({ ...fixture, messages: [...fixture.messages, later, { ...fixture.messages[0], seq: 417,
        id: "aa000000000000000000000000000417", timestamp: talkedAt + 900 }] });
      await timeIs(talkedAt + 900);
      await press("demo");
      await page.waitForFunction(() => window.testStream.url.startsWith("/api/events"));
      await timeIs(talkedAt + 900);
    }, { viewport, hash: "#s=demo", summaries: { desk: { last_at: talkedAt, last_seq: 414 } } });
  });
}

test("the time of a room is the one of its newest message, also after a clock that was set back", async () => {
  const { talkedAt: timeOf } = await import(pathToFileURL(path.join(web, "room-feed/row.js")).href);
  const line = (seq, timestamp, kind = "message") => ({ seq, timestamp, kind });
  const feed = (...messages) => ({ generation: "one", messages });
  const read = (last_seq, last_at, room_generation = "one") => ({ last_seq, last_at, room_generation });
  for (const [why, held, summary, current, time] of [
    ["nothing is known", undefined, undefined, false, null],
    ["nobody wrote", feed(), read(0, null), true, null],
    ["only the summary", undefined, read(4, 900), false, 900],
    ["a note and a notice do not count", feed(line(4, 900), line(5, 950, "notice"), line(6, 990, "note")), undefined, true, 900],
    ["the feed is newer, and its clock went back", feed(line(4, 900), line(5, 700)), read(4, 900), true, 700],
    ["the summary is newer, and its clock went back", feed(line(4, 900)), read(5, 700), false, 700],
    ["the feed begins after the newest message", feed(line(5, 950, "notice")), read(5, 900), true, 900],
    ["another generation, open", feed(line(4, 900)), read(9, 990, "two"), true, 900],
    ["another generation, not open", feed(line(4, 900)), read(9, 990, "two"), false, 990],
  ]) assert.equal(timeOf(held, summary, current), time, why);
});

test("an open room whose lines on the page hold no message has the time from the server", async () => {
  await withPage([chat, desk], async ({ page, emit }) => {
    await emit({ ...fixture, messages: fixture.messages.filter(({ kind }) => kind === "notice"), earlier: 415 });
    await page.waitForFunction(iso => document.querySelector('#session-list [data-session="desk"] time').getAttribute("datetime") === iso,
      new Date(talkedAt * 1000).toISOString(), { timeout: 5000 });
  }, { hash: "#s=desk", summaries: { desk: { last_at: talkedAt, last_seq: 415 } } });
});

test("the time of such a room is read again after an old summary and after a failed one", async () => {
  const notices = { ...fixture, messages: fixture.messages.filter(({ kind }) => kind === "notice"), earlier: 415 };
  const timeIs = (page, seconds) => page.waitForFunction(iso =>
    document.querySelector('#session-list [data-session="desk"] time').getAttribute("datetime") === iso,
  new Date(seconds * 1000).toISOString(), { timeout: 5000 });
  const newest = { last_at: talkedAt, last_seq: 415 };

  const old = { desk: { last_at: talkedAt - 900, last_seq: 2 } };
  await withPage([chat, desk], async ({ page, emit }) => {
    await timeIs(page, talkedAt - 900);
    old.desk = newest;
    await rowOf(page, "desk").click();
    await page.waitForFunction(() => window.testStream.url.startsWith("/api/room/events"));
    await emit(notices);
    await timeIs(page, talkedAt);
  }, { hash: "#s=demo", summaries: old });

  // An answer without `last_seq` is a failed one.
  const failed = { desk: { last_seq: null } };
  await withPage([chat, desk], async ({ page, emit, refresh }) => {
    const answered = page.waitForResponse(response => response.url().includes("/api/room/summary"));
    await emit(notices);
    await answered;
    failed.desk = newest;
    await refresh([chat, desk]);
    await timeIs(page, talkedAt);
  }, { hash: "#s=desk", summaries: failed });
});

test("a room that opens while an older read of its summary is held back has the newest time after both answers", async () => {
  const notices = { ...fixture, messages: fixture.messages.filter(({ kind }) => kind === "notice"), earlier: 415 };
  const newest = { last_at: talkedAt, last_seq: 415 };
  const failed = { last_seq: null }; // An answer without `last_seq` is a failed one.
  for (const [why, older, later, seconds] of [
    ["the older answer is old", { last_at: talkedAt - 900, last_seq: 2 }, newest, talkedAt],
    ["the older answer failed", failed, newest, talkedAt],
    ["both failed", failed, failed, null],
  ]) {
    let asked = 0;
    let release;
    const held = new Promise(resolve => { release = () => resolve(older); });
    const summaries = { desk: () => {
      asked += 1;
      return asked === 1 ? held : later;
    } };
    await withPage([chat, desk], async ({ page, emit, server }) => {
      // The page reads the list twice when it starts. After that only a refresh reads it.
      while (server.reads < 2 || asked < 1) await page.waitForTimeout(20);
      await rowOf(page, "desk").click();
      await page.waitForFunction(() => window.testStream.url.startsWith("/api/room/events"));
      await emit(notices);
      await page.locator(".feed .message").first().waitFor({ state: "attached" });
      await page.waitForTimeout(100);
      assert.equal(asked, 1, `${why}: the older read still runs`);
      const reads = server.reads;
      release();
      const time = rowOf(page, "desk").locator("time");
      if (seconds !== null) {
        await page.waitForFunction(iso => document.querySelector('#session-list [data-session="desk"] time').getAttribute("datetime") === iso,
          new Date(seconds * 1000).toISOString(), { timeout: 5000 });
      }
      await page.waitForTimeout(300);
      assert.equal(await time.isVisible(), seconds !== null, why);
      assert.equal(asked, 2, `${why}: one read more, and no loop`);
      assert.equal(server.reads, reads, `${why}: without a refresh of the list`);
    }, { hash: "#s=demo", summaries });
  }
});

// --- A fresh page ---

for (const viewport of VIEWS) {
  const phone = viewport.width < 700;

  for (const hash of ["", "#s=gone"]) {
    test(`at ${viewport.width} px a page at "${hash}" with two chats opens none, and the list, the menu and the keys work`, async () => {
      await withPage([writable, second], async ({ page }) => {
        const focused = () => page.evaluate(() => document.activeElement === document.body ? null
          : document.activeElement.dataset.session ?? document.activeElement.id);
        await page.waitForTimeout(200);
        assert.equal(await page.evaluate(() => window.testStream), undefined, "no stream");
        assert.equal(await page.locator('#session-list [aria-current="true"]').count(), 0);
        assert.equal(await focused(), null);
        assert.equal(await page.locator("#composer").isVisible(), false);
        const rail = await page.locator("#session-rail").boundingBox();
        assert.equal(await page.locator("#events").getByText("Choose an agent or a room").isVisible(), !phone);
        if (phone) assert.deepEqual([rail.x, rail.width], [0, viewport.width], "the list is the page");
        await page.keyboard.press("Tab");
        assert.equal(await focused(), "rail-search-field", "the search field stands above the list");
        await page.keyboard.press("Tab");
        assert.equal(await focused(), "demo", "the next Tab is in the list");

        await page.locator("#rail-settings").click();
        const settings = page.locator("#settings-dialog[open]");
        await settings.waitFor();
        await settings.evaluate(dialog => {
          // The close handler restores focus after the dialog loses its open attribute.
          window.settingsClosed = new Promise(resolve => dialog.addEventListener("close", () => resolve(), { once: true }));
        });
        await page.keyboard.press("Escape");
        await page.evaluate(() => window.settingsClosed);
        await settings.waitFor({ state: "detached" });

        await rowOf(page, "demo").focus();
        await page.keyboard.press("Enter");
        await page.waitForFunction(() => window.testStream?.url === "/api/events?session=demo");
        assert.equal(new URL(page.url()).hash, "#s=demo");
        assert.equal(await page.locator("#message").isVisible(), true);
        assert.equal(await focused(), phone ? "open-sessions" : "demo", "the focus is not lost");
      }, { viewport, hash, fresh: true });
    });
  }

  test(`at ${viewport.width} px a reload keeps the chat, Back shows the choice again, and the draft stays`, async () => {
    await withPage([writable, second], async ({ page }) => {
      const opened = () => page.waitForFunction(() => window.testStream?.url === "/api/events?session=late");
      await rowOf(page, "late").click();
      await opened();
      await page.locator("#message").fill("Half a thought");
      await page.goBack();
      const choice = phone ? page.locator("#session-rail") : page.locator("#events").getByText("Choose an agent or a room");
      await choice.waitFor();
      assert.equal(new URL(page.url()).hash, "");
      assert.equal(await page.locator('#session-list [aria-current="true"]').count(), 0);
      assert.equal(await page.locator("#message").isVisible(), false);
      await page.goForward();
      await page.locator("#message").waitFor();
      assert.equal(await page.locator("#message").inputValue(), "Half a thought");
      await page.reload();
      await opened();
      assert.equal(await rowOf(page, "late").getAttribute("aria-current"), "true");
    }, { viewport, fresh: true });
  });

  test(`at ${viewport.width} px Back finds the choice also after a chat that is gone`, async () => {
    // The address names a chat that was gone before the page came, or the open chat goes while the page is there.
    for (const [hash, fresh] of [["#s=gone", true], ["#s=demo", false]]) {
      await withPage([writable, second, desk], async ({ page, refresh }) => {
        if (!fresh) await refresh([second, desk]);
        const choice = page.locator(".workspace[data-fresh]");
        await choice.waitFor();
        await rowOf(page, "late").click();
        await page.waitForFunction(() => window.testStream?.url === "/api/events?session=late");
        assert.equal(new URL(page.url()).hash, "#s=late");
        await page.goBack();
        await choice.waitFor();
        assert.equal(new URL(page.url()).hash, "");
        assert.equal(await rowOf(page, "late").isVisible(), true);
        assert.equal(await page.locator('#session-list [aria-current="true"]').count(), 0);
      }, { viewport, hash, fresh });
    }
  });

  test(`at ${viewport.width} px one chat opens by itself, and an open one that goes leaves the choice`, async () => {
    for (const hash of ["", "#s=gone"]) {
      await withPage([writable], async ({ page, refresh }) => {
        const url = () => page.evaluate(() => window.testStream.url);
        assert.equal(await url(), "/api/events?session=demo");
        assert.equal(new URL(page.url()).hash, "#s=demo");
        await refresh([writable, second, desk]);
        await rowOf(page, "desk").waitFor({ state: "attached" });
        assert.equal(await url(), "/api/events?session=demo");
        await refresh([second, desk]);
        await page.locator(".workspace[data-fresh]").waitFor();
        assert.equal(await rowOf(page, "late").isVisible(), true);
        assert.equal(await page.locator('#session-list [aria-current="true"]').count(), 0);
        assert.equal(await url(), "/api/events?session=demo", "no other chat is opened");
        // One is left: the choice stays, and the press opens it.
        await refresh([second]);
        await rowOf(page, "desk").waitFor({ state: "detached" });
        assert.equal(await page.locator('#session-list [aria-current="true"]').count(), 0);
        assert.equal(await url(), "/api/events?session=demo", "the last one is not opened either");
        await rowOf(page, "late").click();
        await page.waitForFunction(() => window.testStream.url === "/api/events?session=late");
        assert.equal(new URL(page.url()).hash, "#s=late");
      }, { viewport, hash });
    }
    // The open one goes, and one is left at once.
    await withPage([writable, second], async ({ page, refresh }) => {
      await refresh([second]);
      await page.locator(".workspace[data-fresh]").waitFor();
      assert.equal(await rowOf(page, "late").isVisible(), true);
      await refresh([{ ...second, label: "Late chat" }]);
      await rowOf(page, "late").getByText("Late chat", { exact: true }).waitFor();
      assert.equal(await page.locator('#session-list [aria-current="true"]').count(), 0, "the next refresh opens none");
      assert.equal(await page.evaluate(() => window.testStream.url), "/api/events?session=demo");
    }, { viewport, hash: "#s=demo" });
  });
}

// The markup of index.html stands before any script runs, so it says what the view of the choice says.
test("the empty view of the markup says an agent or a room", () => {
  assert.match(fs.readFileSync(path.join(web, "index.html"), "utf8"), /<p class="empty">Choose an agent or a room<\/p>/);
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
    await openKind(page, "About this room");
    await page.locator("dialog[open]").getByText("Your messages here count as typed in each agent's terminal.").waitFor();
    // Only the menu item changed: the dialog behind it still says the kind.
    assert.equal(await page.locator("dialog[open] dd").first().textContent(), "Local room");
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
    await waitForLine(rowOf(page, "desk"), "Connected", "Shared · 2 agents");
    assert.match(await page.locator('#mobile-session-list [data-session="desk"]').textContent(), /Connected · Shared · 2 agents/);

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
    await rowOf(page, direct.id).getByRole("img", { name: "Connected", exact: true }).waitFor();
    assert.match(await page.locator(`#mobile-session-list [data-session="${direct.id}"]`).textContent(), /^\s*Planner\s*Connected/);
    await openKind(page, "About this chat");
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
