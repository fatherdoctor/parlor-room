// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Notes between members on the page: their look, and the row of the room in the chat list. Every name is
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

async function withRoom(run, { viewport = { width: 1280, height: 720 }, summary, hash = "#s=desk", scheme = "dark", person } = {}) {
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
      if (url.pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site", person: person?.() ?? undefined }, sessions: [chat, desk] } });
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

const notesOf = page => page.locator('.feed .message[data-note]');

test("the number of the list is what is for the person, and other talk is only news", async () => {
  const { newsOf } = await import(pathToFileURL(path.join(web, "room-feed/row.js")).href);
  const feed = { messages: talk };
  assert.deepEqual(newsOf({ feed, seen: 2, fromFeed: true }), { forYou: 0, other: true });
  const mine = { messages: [...talk, say(10, "kite", "Done.", { to_person: true })] };
  assert.deepEqual(newsOf({ feed: mine, seen: 2, fromFeed: true }), { forYou: 1, other: true });
  assert.deepEqual(newsOf({ feed, seen: 9, fromFeed: true }), { forYou: 0, other: false });
  const summary = { last_seq: 4, last_note: 9, new: 1, new_to_person: 1, after: 2 };
  assert.deepEqual(newsOf({ summary, seen: 2 }), { forYou: 1, other: true });
  // The count was asked for another line, or the server is an older one: a dot, never a number.
  assert.deepEqual(newsOf({ summary, seen: 3 }), { forYou: 0, other: true });
  assert.deepEqual(newsOf({ summary: { last_seq: 4, new: 2, after: 2 }, seen: 2 }), { forYou: 0, other: true });
  assert.deepEqual(newsOf({ summary, seen: 9 }), { forYou: 0, other: false });
  assert.deepEqual(newsOf({ summary, seen: null }), { forYou: 0, other: false });
});

for (const width of [390, 1280]) {
  test(`a note looks like every other message at ${width} pixels, and begins with the name it goes to`, () => withRoom(async ({ page, emit, sends }) => {
    const words = "Blue it is. Ship it.";
    // Another member speaks between them, because a wide page shows the name of messages in a row once.
    const between = [2, 4, 6].map(seq => say(seq, "kite", "Good."));
    const talk = [say(1, "rivet", `@moss ${words}`, { mentions: ["moss"] }), note(3, "rivet", words, "moss"),
      note(5, "rivet", `@moss ${words}`, "moss"), note(7, "rivet", words)];
    await emit(snapshotOf([...talk, ...between].sort((a, b) => a.seq - b.seq)));
    await notesOf(page).last().waitFor();
    assert.equal(await page.locator(".feed .message").count(), 7, "each one stands alone");
    // Every part, but for the words in the name line: its place in the row, its size and how it is drawn.
    const drawn = seq => page.locator(`.feed [data-seq="${seq}"]`).evaluate(row => {
      const { left, top } = row.getBoundingClientRect();
      return [row, ...[".face", ".body", ".name", ".copy", ".mention", "time"].map(part => row.querySelector(part))].map(node => {
        const box = node.getBoundingClientRect();
        const style = getComputedStyle(node);
        return [box.left - left, box.top - top, box.width, box.height].map(Math.round).join() + [style.color, style.backgroundColor,
          style.border, style.borderRadius, style.fontSize, style.fontWeight, style.opacity, style.cursor].join();
      });
    });
    const answer = await drawn(1);
    assert.deepEqual(await drawn(3), answer);
    assert.deepEqual(await drawn(5), answer);
    const head = async seq => (await page.locator(`[data-seq="${seq}"] .by`).innerText()).replace(/\s+/g, " ").trim();
    for (const seq of [1, 3, 5, 7]) assert.match(await head(seq), /^Rivet \d/, "the name is enough");
    const copy = seq => page.locator(`[data-seq="${seq}"] .copy`).innerText();
    assert.equal(await copy(3), `Moss ${words}`);
    assert.equal(await copy(5), `Moss ${words}`, "the name is not doubled");
    assert.equal(await copy(7), words);
    assert.equal(await page.locator('[data-seq="3"] .mention').getAttribute("title"), "@moss");

    await notesOf(page).first().locator(".copy").click();
    assert.equal(await page.locator(".room .composer textarea").inputValue(), "");
    await notesOf(page).first().locator(".face").click();
    await page.locator(".member-menu").getByText("@rivet").waitFor();
    assert.deepEqual(sends, []);
  }, { viewport: { width, height: 780 } }));
}

test("a member without a chat name keeps its handle and its provider in the name line", () => withRoom(async ({ page, emit }) => {
  const plain = members.map(member => ({ ...member, profile: null }));
  await emit(snapshotOf([note(1, "rivet", "Seen.", "moss")], { members: plain }));
  assert.match((await notesOf(page).locator(".by").innerText()).replace(/\s+/g, " "), /^\s*Rivet @rivet Claude agent /);
}));

test("the name before a note is the chat name of today, in every kind of text, and offers no ask", () => withRoom(async ({ page, emit, sends }) => {
  const notes = [note(1, "rivet", "- one\n- two", "moss"), note(2, "rivet", "@mossy is new. @everyone @kite look", "moss"),
    note(3, "rivet", "```\n@moss\n```", "moss"), note(4, "rivet", "@Moss, look", "moss")];
  await emit(snapshotOf(notes));
  await notesOf(page).last().waitFor();
  const mentions = () => page.locator(".feed .mention").evaluateAll(nodes => nodes.map(node => [node.textContent, node.title]));
  assert.deepEqual(await mentions(), [["Moss", "@moss"], ["Moss", "@moss"], ["Moss", "@moss"], ["Moss", "@moss"]],
    "the name it goes to, and none from the text");
  assert.equal(await page.locator('[data-seq="3"] code').textContent(), "@moss", "code stays as it is");
  assert.equal(await page.locator('[data-seq="4"] .copy').innerText(), "Moss, look");
  await emit(snapshotOf(notes, { members: members.map(member => member.id === "moss"
    ? { ...member, handle: "pebble", handles: ["pebble", "moss"], profile: { ...member.profile, name: "Pebble" } } : member) }));
  await page.locator(".mention", { hasText: "Pebble" }).first().waitFor();
  assert.deepEqual(await mentions(), [["Pebble", "@pebble"], ["Pebble", "@pebble"], ["Pebble", "@pebble"], ["Pebble", "@pebble"]]);
  assert.equal(await page.locator(".feed .message button:not(.name, .code-copy)").count(), 0, "nothing to press but the sender");
  assert.equal(await page.locator(".feed .receipt, .new-line button").count(), 0);
  assert.deepEqual(sends, []);
}));

for (const width of [390, 1280]) test(`at ${width} px a line to the person has the person's name of today, marked, and the form of every other`, async () => {
  let person = { name: "Juniper", look: null, face: null };
  await withRoom(async ({ page, emit, sends }) => {
    const me = { to_person: true };
    const talk = [say(1, "kite", "Two are off.", me), say(2, "kite", "@juniper, two are off.", me), say(3, "kite", "@operator two are off.", me),
      note(4, "rivet", "The tests are green.", "operator"), note(5, "rivet", "Ask @Juniper about it.", "moss"),
      say(6, "kite", "Mail a@juniper.example, `@Juniper`, @Junipers."), say(7, "operator", "@Juniper is me.")];
    Object.assign(talk[3], me);
    await emit(snapshotOf(talk));
    await page.locator('.feed [data-seq="7"]').waitFor();
    const pills = () => page.locator(".feed .message").evaluateAll(rows => rows.map(row =>
      [Array.from(row.querySelectorAll(".at-person"), node => node.textContent).join(), row.dataset.toPerson === "true"]));
    const wanted = name => [[name, true], [name, true], [name, true], [name, true], [name, true], ["", false], ["", false]];
    assert.deepEqual(await pills(), wanted("Juniper"));
    assert.equal(await page.locator('[data-seq="1"] .copy').innerText(), "Juniper Two are off.");
    assert.equal(await page.locator('[data-seq="2"] .copy').innerText(), "Juniper, two are off.");
    assert.equal(await page.locator('[data-seq="1"] .at-person').getAttribute("title"), "@Juniper");
    assert.equal(await page.locator('[data-seq="2"] .at-person').getAttribute("title"), "@juniper");
    assert.equal(await page.locator('[data-seq="3"] .at-person').getAttribute("title"), "@operator");
    assert.equal(await page.locator('[data-seq="5"] .copy').innerText(), "Moss Ask Juniper about it.");
    const look = seq => page.locator(`[data-seq="${seq}"] .body`).evaluate(node => {
      const { backgroundColor, border, borderRadius, padding } = getComputedStyle(node);
      return [backgroundColor, border, borderRadius, padding, Math.round(node.getBoundingClientRect().left)];
    });
    assert.deepEqual(await look(1), await look(6), "the same bubble");
    const names = await page.locator('.feed [data-color="violet"] .name').evaluateAll(list => list.map(node => getComputedStyle(node).color));
    assert.deepEqual(new Set(names).size, 1, "one color of a name in every row");
    const accent = await page.locator('[data-seq="1"]').evaluate(row => {
      const probe = document.createElement("i");
      probe.style.color = "var(--accent)";
      row.append(probe);
      const main = getComputedStyle(probe).color;
      probe.remove();
      const { color, backgroundColor } = getComputedStyle(row.querySelector(".at-person"));
      const { boxShadow } = getComputedStyle(row.querySelector(".body"));
      return { text: color === main, ground: backgroundColor === main, edge: boxShadow.startsWith(main), plain: boxShadow === "none" };
    });
    // A phone fills the name and draws the edge. A wide page has the main color in the name, and no line at a message.
    assert.deepEqual(accent, width === 390 ? { text: false, ground: true, edge: true, plain: false }
      : { text: true, ground: false, edge: false, plain: true });
    assert.deepEqual(sends, []);

    // Another name in the profile: the old lines have it, but for what an agent typed.
    person = { ...person, name: "Pebble (P.)" };
    await page.reload();
    await page.waitForFunction(() => window.testStream);
    await emit(snapshotOf(talk));
    await page.locator('[data-seq="1"] .at-person', { hasText: "Pebble (P.)" }).waitFor();
    assert.equal(await page.locator('[data-seq="3"] .copy').innerText(), "Pebble (P.) two are off.");
    person = null;
    await page.reload();
    await page.waitForFunction(() => window.testStream);
    await emit(snapshotOf(talk));
    await page.locator('[data-seq="1"] .at-person', { hasText: "You" }).waitFor();
    // With one agent every message is for the person.
    await emit(snapshotOf(talk, { room: { ...fixture.room, label: "Moss", kind: "local", form: "direct" }, members: members.slice(2) }));
    await page.waitForFunction(() => document.querySelectorAll(".at-person").length === 0);
  }, { person: () => person, viewport: { width, height: 780 } });
});

test("markup in a note is text, an @ in it names nobody, and a member that is gone has its ID", () => withRoom(async ({ page, emit }) => {
  await emit(snapshotOf([note(1, "rivet", '<img src=x onerror="window.bad = 1"> @moss **look**', "scout"), note(2, "juniper", "I am gone.")]));
  await notesOf(page).last().waitFor();
  assert.equal(await notesOf(page).locator("img, .mention").count(), 0);
  assert.equal(await page.evaluate(() => window.bad), undefined);
  assert.match(await notesOf(page).first().locator(".copy").innerText(), /^@scout </);
  assert.match(await notesOf(page).last().locator(".by").innerText(), /^\s*juniper/);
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

test("the row of the room counts what is for the person, and a dot says that there is other talk", async () => {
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
    await row.locator(".session-list-status", { hasText: "3 agents" }).waitFor();
    assert.equal(await row.locator(".unread, .new-notes").count(), 0, "the first look starts the count");
    last = { last_seq: 4, last_note: 9, new: 0 };
    await refresh();
    await row.locator(".new-notes").waitFor();
    assert.equal(asked.at(-1), "4", "the server counts from what this device showed");
    assert.match(await row.textContent(), /new messages/);
    assert.equal(await row.locator(".unread").count(), 0);
    last = { last_seq: 12, last_note: 11, new: 2, new_to_person: 1 };
    await refresh();
    await row.locator(".unread", { hasText: "1 unread message for you" }).waitFor();
    assert.equal(await row.locator(".new-notes").count(), 0, "the count says enough");
  }, { hash: "#s=demo", summary: () => last });
});
