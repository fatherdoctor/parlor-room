// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Notes between members on the page: their rows, the press, and the row of the room in the chat list. Every name is
// invented, and no request leaves the test. tests/test_room_notes.py has the server.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Signal Lab", kind: "room", form: "group", room_kind: "local" };
const chat = { id: "demo", label: "Demo chat", provider: "claude", kind: "session" };
const members = [["rivet", "Rivet", "amber"], ["moss", "Moss", "teal"], ["kite", "Kite", "violet"]].map(([id, name, look]) =>
  ({ ...fixture.members[0], id, handle: id, label: name, session: null, profile: { name, look, face: null } }));
const at = 1797724800;
const say = (seq, sender_id, text, extra = {}) => ({ id: `aa${String(seq).padStart(30, "0")}`, seq, kind: "message",
  role: sender_id === "operator" ? "user" : "assistant", text, timestamp: at + seq * 60, sender_id, mentions: [], ...extra });
const note = (seq, sender_id, text, to) => say(seq, sender_id, text, { kind: "note", mentions: to ? [to] : [] });
const talk = [
  say(1, "operator", "@everyone Which color does the panel get?"),
  say(2, "kite", "I would take blue. It reads best at night."),
  note(3, "rivet", "Moss, blue it is. Ship it.", "moss"),
  say(4, "kite", "Then the panel is blue from tonight."),
  ...["The tests are green.", "One is slow.", "Now it is quick.", "I clean up.", "Done, your turn."].map((text, index) =>
    note(5 + index, "moss", text, index === 4 ? "rivet" : undefined)),
];
const snapshotOf = (messages, extra = {}) => ({ ...fixture, room: { ...fixture.room, label: "Signal Lab", kind: "local" },
  earlier: null, images: {}, messages, members, removed: [], offers: [], mute: { members: [] }, ...extra });

async function withRoom(run, { viewport = { width: 1280, height: 720 }, summary, hash = "#s=desk", scheme = "dark" } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport, colorScheme: scheme });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) { super(); this.url = url; window.testStream = this; }
        close() {}
      };
    });
    const sends = [], asked = [];
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: [chat, desk] } });
      if (url.pathname === "/api/room/summary") {
        asked.push(url.searchParams.get("after"));
        return route.fulfill({ json: { room_generation: fixture.room_generation, member_count: 3, paused: false, muted: false,
          last_seq: 0, ...summary?.(url.searchParams.get("after")) } });
      }
      if (url.pathname === "/api/room/send") sends.push(route.request().postDataJSON());
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/${hash}`);
    await page.waitForFunction(() => window.testStream);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await run({ page, emit, sends, asked });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

const notesOf = page => page.locator('.feed .message[data-kind="note"]');
const draftOf = page => page.locator(".room .composer textarea").inputValue();

test("notes of one agent that follow each other are one row", async () => {
  const { rowsOf } = await import(pathToFileURL(path.join(web, "room-feed/feed.js")).href);
  assert.deepEqual(rowsOf(talk).map(items => items.map(item => item.seq)), [[1], [2], [3], [4], [5, 6, 7, 8, 9]]);
  assert.deepEqual(rowsOf([note(1, "rivet", "a"), note(2, "moss", "b"), note(3, "moss", "c", "rivet"), say(4, "moss", "d"), note(5, "moss", "e")])
    .map(items => items.length), [1, 2, 1, 1]);
});

test("the count of the list leaves the notes out", async () => {
  const { newsOf } = await import(pathToFileURL(path.join(web, "room-feed/row.js")).href);
  const feed = { messages: talk };
  assert.deepEqual(newsOf({ feed, seen: 2, fromFeed: true }), { unread: 1, notes: true });
  assert.deepEqual(newsOf({ feed, seen: 9, fromFeed: true }), { unread: 0, notes: false });
  const summary = { last_seq: 4, last_note: 9, new: 1, after: 2 };
  assert.deepEqual(newsOf({ summary, seen: 2 }), { unread: 1, notes: true });
  // The count was asked for another line, or the server is an older one: the difference of the numbers.
  assert.deepEqual(newsOf({ summary, seen: 3 }), { unread: 1, notes: true });
  assert.deepEqual(newsOf({ summary: { last_seq: 4 }, seen: 2 }), { unread: 2, notes: false });
  assert.deepEqual(newsOf({ summary, seen: 9 }), { unread: 0, notes: false });
  assert.deepEqual(newsOf({ summary, seen: null }), { unread: 0, notes: false });
});

for (const width of [360, 1280]) {
  test(`one note, five in a row and a note between two answers at ${width} pixels`, () => withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(talk));
    await notesOf(page).first().waitFor();
    assert.equal(await notesOf(page).count(), 2);
    const [first, second] = [notesOf(page).first(), notesOf(page).last()];
    assert.match((await first.locator(".by").innerText()).replace(/\s+/g, " "), /^Rivet to Moss /);
    assert.equal(await first.locator(".copy").innerText(), "Moss, blue it is. Ship it.");
    // Quieter than an answer, and still readable (tests/test_looks.js has the contrast of the color).
    const color = selector => page.locator(selector).first().evaluate(node => getComputedStyle(node).color);
    assert.notEqual(await color('.message[data-kind="note"] .copy'), await color('.message[data-role="agent"][data-kind="message"] .copy'));

    // The newest of five, and the rest behind one button.
    assert.equal(await second.locator(".copy").count(), 1);
    assert.equal(await second.locator(".copy").innerText(), "Done, your turn.");
    await second.getByRole("button", { name: "and 4 more" }).click();
    assert.deepEqual(await second.locator(".copy").allInnerTexts(),
      ["The tests are green.", "One is slow.", "Now it is quick.", "I clean up.", "Done, your turn."]);
    assert.equal(await draftOf(page), "", "the button writes nothing");
    // It stays open when another note joins.
    await emit(snapshotOf([...talk, note(10, "moss", "One more thing.")]));
    await second.locator(".copy", { hasText: "One more thing." }).waitFor();
    assert.equal(await second.locator(".copy").count(), 6);
    await second.getByRole("button", { name: "Show less" }).click();
    assert.equal(await second.locator(".copy").count(), 1);

    assert(await page.locator(".feed").evaluate(node => node.scrollWidth <= node.clientWidth), "nothing is wider than the feed");
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/notes-${width}.png` });
  }, { viewport: { width, height: 780 } }));
}

test("a press on a note names its agent in the box and sends nothing", () => withRoom(async ({ page, emit, sends }) => {
  await emit(snapshotOf(talk));
  const first = notesOf(page).first();
  await first.locator(".copy").click();
  assert.equal(await draftOf(page), "@rivet ");
  await first.locator(".copy").click();
  assert.equal(await draftOf(page), "@rivet ", "once");
  assert.deepEqual(sends, []);
  // A name opens its menu, and selected text is no press.
  await page.locator(".room .composer textarea").fill("");
  await first.locator("button.name").click();
  await page.locator(".member-menu").waitFor();
  await page.keyboard.press("Escape");
  await first.locator(".copy").evaluate(node => getSelection().selectAllChildren(node));
  await first.evaluate(node => node.querySelector(".copy").click());
  assert.equal(await draftOf(page), "");
}));

test("markup in a note is text, an @ in it names nobody, and a member that is gone has its ID", () => withRoom(async ({ page, emit }) => {
  await emit(snapshotOf([note(1, "rivet", '<img src=x onerror="window.bad = 1"> @moss **look**', "scout"), note(2, "juniper", "I am gone.")]));
  await notesOf(page).last().waitFor();
  assert.equal(await notesOf(page).locator("img, .mention").count(), 0);
  assert.equal(await page.evaluate(() => window.bad), undefined);
  assert.match(await notesOf(page).first().locator(".by").innerText(), /to scout/);
  assert.match(await notesOf(page).last().locator(".by").innerText(), /^juniper/);
  await notesOf(page).last().locator(".copy").click();
  assert.equal(await draftOf(page), "", "nobody is there to name");
}));

test("a note moves no reader and is no new message", () => withRoom(async ({ page, emit }) => {
  const long = Array.from({ length: 40 }, (_, index) => say(index + 1, "kite", `Line ${index + 1}\n\nof some length`));
  await emit(snapshotOf(long));
  await page.locator('.feed [data-seq="40"]').waitFor();
  await page.locator(".feed").evaluate(node => new Promise(done => {
    node.addEventListener("scroll", () => requestAnimationFrame(done), { once: true });
    node.scrollTop = 300;
  }));
  const before = await page.locator('.feed [data-seq="10"]').evaluate(node => node.getBoundingClientRect().top);
  await emit(snapshotOf([...long, note(41, "rivet", "Quiet.", "moss")]));
  await notesOf(page).waitFor({ state: "attached" });
  assert.equal(await page.locator(".new-line button").count(), 0);
  assert(Math.abs(await page.locator('.feed [data-seq="10"]').evaluate(node => node.getBoundingClientRect().top) - before) < 1);
  await emit(snapshotOf([...long, note(41, "rivet", "Quiet.", "moss"), say(42, "kite", "An answer.")]));
  await page.locator(".new-line button", { hasText: "1 new message" }).waitFor();
}));

test("the row of the room counts messages, and a dot says that there are notes", async () => {
  let last = { last_seq: 4, last_note: 0 };
  await withRoom(async ({ page, asked }) => {
    const row = page.locator('#session-list [data-session="desk"]');
    const refresh = async () => {
      const count = asked.length;
      while (asked.length === count) {
        await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
        await page.waitForTimeout(50);
      }
    };
    await row.locator("small", { hasText: "3 agents" }).waitFor();
    assert.equal(await row.locator(".unread, .new-notes").count(), 0, "the first look starts the count");
    last = { last_seq: 4, last_note: 9, new: 0 };
    await refresh();
    await row.locator(".new-notes").waitFor();
    assert.equal(asked.at(-1), "4", "the server counts from what this device showed");
    assert.match(await row.textContent(), /new notes/);
    assert.equal(await row.locator(".unread").count(), 0);
    last = { last_seq: 12, last_note: 11, new: 2 };
    await refresh();
    await row.locator(".unread", { hasText: "2 new" }).waitFor();
    assert.equal(await row.locator(".new-notes").count(), 0, "the count says enough");
  }, { hash: "#s=demo", summary: () => last });
});
