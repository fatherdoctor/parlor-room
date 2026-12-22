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
    const words = async row => (await row.locator(".note-line").first().innerText()).replace(/\s+/g, " ").trim();
    assert.match(await words(first), /^Rivet to Moss: Moss, blue it is\. Ship it\./);
    const line = await first.boundingBox();
    assert.ok(line.height <= 24, `one line without a bubble: ${line.height} px`);
    assert.equal(await first.locator("time").evaluate(node => Boolean(node.closest(".visually-hidden"))), true, "the time waits for a press");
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
    assert.equal(await second.locator("time").evaluateAll(nodes => nodes.some(node => node.closest(".visually-hidden"))), false);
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

test("a press on a note shows its time and a way to write to its agent, and sends nothing", () => withRoom(async ({ page, emit, sends }) => {
  await emit(snapshotOf(talk));
  const first = notesOf(page).first();
  const write = first.getByRole("button", { name: "Write to Rivet" });
  await first.locator(".copy").click();
  assert.equal(await first.locator("time").evaluate(node => Boolean(node.closest(".visually-hidden"))), false);
  assert.equal(await draftOf(page), "");
  await write.click();
  await write.click();
  assert.equal(await draftOf(page), "@rivet ", "once");
  assert.deepEqual(sends, []);
  await first.locator(".copy").click();
  assert.equal(await write.count(), 0, "a second press closes it");
  // A name opens its menu, and selected text is no press.
  await first.locator("button.name").click();
  await page.locator(".member-menu").waitFor();
  await page.keyboard.press("Escape");
  await first.locator(".copy").evaluate(node => getSelection().selectAllChildren(node));
  await first.evaluate(node => node.querySelector(".copy").click());
  assert.equal(await write.count(), 0);
}));

test("ten notes take the room of four answers at most", () => withRoom(async ({ page, emit }) => {
  const words = "The tide table is on the first page now, with today on top.";
  await emit(snapshotOf([...Array.from({ length: 10 }, (_, index) => note(index + 1, ["rivet", "moss", "kite"][index % 3], "Two are off by an hour.")),
    ...[11, 12, 13, 14].map(seq => say(seq, "kite", words))]));
  await notesOf(page).last().waitFor();
  const [notes, answers] = await page.locator(".feed").evaluate(feed => [1, 11].map(from => {
    const box = seq => feed.querySelector(`[data-seq="${seq}"]`).getBoundingClientRect();
    return box(from === 1 ? 10 : 14).bottom - box(from).top;
  }));
  assert.ok(notes <= answers, `${notes} and ${answers} px`);
}, { viewport: { width: 390, height: 780 } }));

test("markup in a note is text, an @ in it names nobody, and a member that is gone has its ID", () => withRoom(async ({ page, emit }) => {
  await emit(snapshotOf([note(1, "rivet", '<img src=x onerror="window.bad = 1"> @moss **look**', "scout"), note(2, "juniper", "I am gone.")]));
  await notesOf(page).last().waitFor();
  assert.equal(await notesOf(page).locator("img, .mention").count(), 0);
  assert.equal(await page.evaluate(() => window.bad), undefined);
  assert.match(await notesOf(page).first().locator(".note-line").innerText(), /to scout:/);
  assert.match(await notesOf(page).last().locator(".note-line").innerText(), /^\s*juniper:/);
  await notesOf(page).last().locator(".copy").click();
  assert.equal(await notesOf(page).last().getByRole("button", { name: /^Write/ }).count(), 0, "nobody is there to write to");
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
