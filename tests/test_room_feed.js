// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser. The checks that need a browser are
// skipped when Playwright is not installed, as tests/test_access_devices.js skips its browser check.
// The view of a room: the list, the names of the people, the handles, the reconnect and the paging. The picture,
// the operator's post and the row in the chat list moved, unchanged, to tests/test_room_feed_more.js, so that each
// file stays under 1,000 lines. That file takes the shared helpers from here. The snapshot is
// tests/fixtures/room_snapshot.json; every other message is invented, and no request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // Playwright is not installed here; the checks that need a browser are skipped.
}
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const load = name => import(pathToFileURL(path.join(web, "room-feed", name)).href);

const hexId = (prefix, seq) => `${prefix}${String(seq).padStart(30, "0")}`;
const message = (seq, extra = {}) => ({
  id: hexId("aa", seq), seq, kind: "message", role: "assistant", text: `Message ${seq}\nwith\nfive\nshort\nlines`,
  timestamp: 1797724800 + seq, sender_id: "claude-a", mentions: [], ...extra,
});
const span = (from, to) => Array.from({ length: to - from + 1 }, (_, index) => message(from + index));
const snapshotOf = (messages, extra = {}) => ({
  ...fixture, earlier: null, images: {}, messages, ...extra,
});

async function withRoom(run, { sessions = [desk], viewport = { width: 1280, height: 720 }, send, history, summary, hash = "", touch = false, calm = false, locale = "en-US" } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport, locale, isMobile: touch, hasTouch: touch,
      reducedMotion: calm ? "reduce" : "no-preference" });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.streams = 0;
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          this.url = url;
          window.streams += 1;
          window.testStream = this;
        }

        close() {}
      };
    });
    const sends = [];
    const pages = [];
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions } });
      }
      if (url.pathname === "/api/room/summary") {
        return route.fulfill({ json: summary?.() ?? { room_generation: fixture.room_generation, last_seq: 0,
          member_count: 2, paused: false, muted: false } });
      }
      if (url.pathname === "/api/room/history") {
        pages.push(Object.fromEntries(url.searchParams));
        return route.fulfill(history(url.searchParams));
      }
      if (url.pathname === "/api/room/send") {
        const body = route.request().postDataJSON();
        sends.push(body);
        return send(route, body, sends.length);
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/${hash}`, { waitUntil: "load" });
    await page.waitForFunction(() => window.testStream);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await run({ page, emit, sends, pages });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

const seqs = page => page.locator(".feed .message").evaluateAll(rows => rows.map(row => Number(row.dataset.seq)));
const waitForSeq = (page, seq) => page.locator(`.feed [data-seq="${seq}"]`).waitFor({ state: "attached" });
const sendLine = (page, hasText) => page.locator(".send-line", { hasText });
const waitForDraft =(page, value) => page.waitForFunction(
  text => document.querySelector(".room .composer textarea").value === text, value);
const fromEnd = page => page.locator(".feed").evaluate(node => node.scrollHeight - node.scrollTop - node.clientHeight);
const topOf = (page, seq) => page.locator(`.feed [data-seq="${seq}"]`).evaluate(node => node.getBoundingClientRect().top);

async function scrollTo(page, top) {
  await page.locator(".feed").evaluate((node, value) => new Promise(resolve => {
    node.addEventListener("scroll", () => requestAnimationFrame(resolve), { once: true });
    node.scrollTop = value;
  }), top);
}

// The helpers above, and the two below, are shared with tests/test_room_feed_more.js, which takes them from here.
// The checks below run only when this file is started itself, so that file starts no test of this one.
const lookLoaded = page => page.waitForFunction(() => document.documentElement.dataset.look);
const agents = count => Array.from({ length: count }, (_, index) => ({
  ...fixture.members[0], id: `agent-${index}`, handle: `agent-${index}`, label: `Agent ${index}`, profile: null }));

module.exports = { agents, desk, fixture, fromEnd, lookLoaded, message, scrollTo, span, snapshotOf, waitForDraft,
  waitForSeq, withRoom };

if (require.main === module) {
// --- The list, without a browser ---

test("a snapshot joins the held list only when both hold one message", async () => {
  const { joinSnapshot, joinPage } = await load("feed.js");
  const held = joinSnapshot(undefined, snapshotOf(span(10, 20), { earlier: 10 }));
  const joined = joinSnapshot(held, snapshotOf(span(20, 30), { earlier: 20 }));
  assert.deepEqual(joined.messages.map(item => item.seq), span(10, 30).map(item => item.seq));
  assert.equal(joined.earlier, 10, "the next page still starts before the oldest message held");

  const replaced = joinSnapshot(joined, snapshotOf(span(31, 40), { earlier: 31 }));
  assert.deepEqual(replaced.messages.map(item => item.seq), span(31, 40).map(item => item.seq), "31 does not prove there is no hole");
  assert.equal(replaced.earlier, 31);
  assert.equal(joinSnapshot(joined, snapshotOf(span(20, 30), { room_generation: "another" })).messages.length, 11);

  const paged = joinPage(replaced, { messages: span(25, 31), earlier: 25, receipts: {}, images: {} });
  assert.deepEqual(paged.messages.map(item => item.seq), span(25, 40).map(item => item.seq));
  assert.equal(paged.earlier, 25);
});

test("a reference is a link only for a known kind, and its ID cannot leave its place in the address", async () => {
  const { referenceLink } = await load("feed.js");
  const links = { mail: { label: "Mail thread", url: "https://mail.example.org/threads/{id}" },
    bad: { label: "Bad", url: "javascript:alert({id})" } };
  assert.deepEqual(referenceLink({ kind: "mail", id: "a/../b?c#d" }, links),
    { label: "Mail thread", href: "https://mail.example.org/threads/a%2F..%2Fb%3Fc%23d" });
  for (const ref of [{ kind: "other", id: "1" }, { kind: "bad", id: "1" }, { kind: "mail", id: ".." },
    { kind: "toString", id: "1" }]) assert.equal(referenceLink(ref, links), null, `${ref.kind}:${ref.id}`);
  assert.equal(referenceLink({ kind: "mail", id: "1" }, undefined), null);
});

test("the text of a post is cleaned like the member command cleans it", async () => {
  const { cleanText } = await load("outbox.js");
  assert.equal(cleanText("a\u00a0b\u2003c\u2028d"), "a b c d");
  assert.equal(cleanText("a\u200db\u0007\u202e\ufeffc\r"), "abc");
  assert.equal(cleanText("one\n\ttwo é 漢 🙂"), "one\n\ttwo é 漢 🙂");
});

test("no script and no style file of the room holds a color, a face or the name of a look", () => {
  const folder = path.join(web, "room-feed");
  for (const name of fs.readdirSync(folder)) {
    const source = fs.readFileSync(path.join(folder, name), "utf8");
    assert.doesNotMatch(source, /#[0-9a-f]{3,8}\b|\b(rgb|hsl)a?\(|data-look|look-[a-z]|font-family|box-shadow|border-radius/i, name);
  }
  const styles = fs.readFileSync(path.join(folder, "room-feed.css"), "utf8");
  assert.deepEqual(Array.from(styles.matchAll(/^@import url\("([^"]+)"\);$/gm), ([, name]) => name),
    ["picker.css", "image.css"]);
});

// --- The view ---

test("the view has its fixed parts with a room of two", { skip: !chromium && "Playwright is not installed" }, async () => {
  await withRoom(async ({ page, emit }) => {
    assert.match(await page.evaluate(() => window.testStream.url), /^\/api\/room\/events\?room=desk$/);
    assert.equal(await page.locator(".send-line").textContent(), "Connecting…");
    await emit(fixture);
    await waitForSeq(page, 415);
    assert.deepEqual(await page.locator(".room").evaluate(node => Array.from(node.children, child => child.classList[0])),
      ["room-head", "feed", "draft-place", "composer"]);
    assert.equal(await page.locator(".room-title").textContent(), "Desk", "the head has the name alone");
    assert.equal(await page.locator(".send-line").textContent(), "");
    // Nobody follows the work of an agent here: no steps, no states of a delivery, no clock, no acknowledgement.
    assert.equal(await page.locator('.receipts, ol.turn, .activity-bar, .stop, [role=timer]').count(), 0);
    assert.deepEqual(await seqs(page), [412, 414, 415], "the acknowledgement 413 stays in the data");
    assert.doesNotMatch(await page.locator(".room, .room-side").allTextContents().then(texts => texts.join()),
      /On it|Working|Active|Replied|Next|Delivered|Acknowledged/);

    const own = page.locator('.message[data-seq="412"]');
    assert.equal(await own.getAttribute("data-role"), "operator");
    assert.equal(await own.getAttribute("data-kind"), "message");
    assert.equal(await own.getAttribute("data-short"), null, "it has an image");
    assert.equal(await own.locator(".mention").textContent(), "@claude-a");
    assert.equal(await own.locator(".provider").count(), 0, "You says it");

    const reply = page.locator('.message[data-seq="414"]');
    assert.equal(await reply.getAttribute("data-role"), "agent");
    assert.equal(await reply.getAttribute("data-color"), "teal");
    assert.equal(await reply.locator("button.name").textContent(), "Reviewer");
    assert.equal(await reply.locator(".handle, .provider").count(), 0, "a chat name is enough");
    const face = reply.locator(".face");
    assert.match(await face.evaluate(node => node.outerHTML),
      /^<span class="face" data-face="[a-z]+" data-color="teal" aria-hidden="true"><\/span>$/);
    const link = reply.locator(".reference a");
    assert.equal(await link.textContent(), "Mail thread");
    assert.equal(await link.getAttribute("href"), "https://mail.example.org/threads/t-4821a");
    assert.equal(await link.getAttribute("rel"), "noopener noreferrer");

    assert.equal(await page.locator('.message[data-seq="415"]').getAttribute("data-kind"), "notice");
    assert.equal(await page.locator('.message[data-seq="415"] .face').count(), 0);
    const person = page.locator(".room-side .member").first();
    assert.equal(await person.getAttribute("data-role"), "operator");
    assert.deepEqual([await person.locator(".name").textContent(), await person.locator("small").textContent()], ["You", "Here"]);
  });
});

test("a short message is marked, and text, names and mentions stay text", { skip: !chromium && "Playwright is not installed" }, async () => {
  await withRoom(async ({ page, emit }) => {
    const markup = "<img src=x onerror=alert(1)>";
    await emit(snapshotOf([
      message(1, { text: "Done." }), message(2, { text: "Use `make`" }), message(3, { text: "x".repeat(41) }),
      message(4, { text: `${markup} @planner-b and @nobody-c and \`@planner-b\``, mentions: ["planner-b"] }),
      message(5, { text: "Ref", ref: { kind: "ticket", id: "9" } }), message(6, { sender_id: "gone-d", text: "Bye" }),
    ]));
    await waitForSeq(page, 6);
    const short = await page.locator(".feed .message").evaluateAll(rows => rows.map(row => row.dataset.short ?? null));
    assert.deepEqual(short, ["true", null, null, null, null, "true"]);
    assert.equal(await page.locator(".feed img").count(), 0);
    assert.deepEqual(await page.locator(".mention").allTextContents(), ["@planner-b"]);
    const reference = page.locator('.message[data-seq="5"] .reference');
    assert.equal(await reference.textContent(), "ticket: 9");
    assert.equal(await reference.locator("a").count(), 0);
    assert.match(await page.locator('.message[data-seq="6"] .by').textContent(), /gone-d.*not in this room now/);
  });
});

// --- The names of the people ---

const signIn = (page, account) => page.evaluate(async value => {
  const { setMe } = await import("/core/me.js");
  setMe({ account: value, label: "", role: "owner", capabilities: ["read", "write", "administer"], mail: [], devices: [] });
}, account);
const PEOPLE = '.feed .message[data-role="operator"]';
const namesAre = (page, expected) => page.waitForFunction(([rows, words]) => words === JSON.stringify(
  [...document.querySelectorAll(`${rows} .name`)].map(node => node.textContent)), [PEOPLE, JSON.stringify(expected)])
  .catch(async () => assert.deepEqual(await page.locator(`${PEOPLE} .name`).allTextContents(), expected));
const from = (seq, sender) => message(seq, { role: "user", sender_id: sender, text: `Post ${seq}` });

test("a post of another person has the label of its account, and an own one says You", { skip: !chromium && "Playwright is not installed" }, async () => {
  // Nothing in this page sent the post of kite: it came from another device.
  const posts = [from(1, "kite"), from(2, "moss"), from(3, "operator"), from(4, "pebble"), message(5)];
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(posts));
    await waitForSeq(page, 5);
    await namesAre(page, ["You", "You", "You", "You"]);

    await signIn(page, "kite");
    await emit(snapshotOf(posts, { people: { kite: "Kite", moss: "<b>Moss</b>" } }));
    const names = ["You", "<b>Moss</b>", "Operator", "A person who left"];
    await namesAre(page, names);
    assert.equal(await page.locator(".feed b").count(), 0, "a label is text");
    assert.deepEqual(await page.locator(`${PEOPLE} button.name`).allTextContents(), ["You"], "only the own name opens the dialog");
    await lookLoaded(page);
    const faces = await page.locator(`${PEOPLE} .face`).evaluateAll(nodes => nodes.map(node => node.dataset.face));
    assert.equal(new Set(faces).size, 1, faces.join());
    assert.notEqual(faces[0], "blank");
    assert.equal(await page.locator('.feed [data-seq="5"] .name').textContent(), "Reviewer");
    // An answer to a person: with several people the room does not say to whom, so no name is guessed.
    const answers = [...posts, message(6, { to_person: true })];
    await emit(snapshotOf(answers, { people: { kite: "Kite" } }));
    await waitForSeq(page, 6);
    assert.equal(await page.locator(".at-person").count(), 0);
    await emit(snapshotOf(posts, { people: { kite: "Kite", moss: "<b>Moss</b>" } }));

    // A post that the room did not show yet is of this page.
    await page.locator(".room .composer textarea").fill("Hello");
    await page.locator(".room .composer textarea").press("Enter");
    await namesAre(page, [...names, "You"]);
  }, { send: route => route.fulfill({ json: { ok: true } }) });
});

test("the label that an older page brings stays when the next snapshot does not have it", { skip: !chromium && "Playwright is not installed" }, async () => {
  const history = () => ({ json: { messages: [from(1, "juniper"), message(2)], earlier: null, images: {}, people: { juniper: "Juniper" } } });
  await withRoom(async ({ page, emit }) => {
    await signIn(page, "kite");
    await emit(snapshotOf([message(3), from(4, "moss")], { earlier: 3, people: { moss: "Moss" } }));
    await waitForSeq(page, 4);
    await page.locator(".earlier").click();
    await namesAre(page, ["Juniper", "Moss"]);
    await emit(snapshotOf([from(4, "moss"), from(5, "scout")], { earlier: 4, people: { moss: "Moss", scout: "Scout" } }));
    await waitForSeq(page, 5);
    await namesAre(page, ["Juniper", "Moss", "Scout"]);
  }, { history });
});

// The first member was @claude-a before, and the second one @planner-b.
const renamed = [{ ...fixture.members[0], handle: "juniper", handles: ["juniper", "claude-a"] },
  { ...fixture.members[1], handle: "scout", handles: ["scout", "planner-b"] }];

test("an old handle is marked as it was written, and only for a member that the message names", { skip: !chromium && "Playwright is not installed" }, async () => {
  const cases = [
    ["@Claude-A, then @juniper", ["claude-a"], ["@Claude-A", "@juniper"]],
    ["@scout, not @claude-a or @juniper", ["planner-b"], ["@scout"]],
    ["@claude-a and @planner-b", ["claude-a", "planner-b"], ["@claude-a", "@planner-b"]],
    ["@claude-a", [], []],
  ];
  await withRoom(async ({ page, emit }) => {
    const marked = seq => page.locator(`.feed [data-seq="${seq}"] .mention`).allTextContents();
    await emit(snapshotOf(cases.map(([words, mentions], index) => message(index + 1, { text: words, mentions })),
      { members: renamed }));
    await waitForSeq(page, cases.length);
    for (const [index, [words, , expected]] of cases.entries()) assert.deepEqual(await marked(index + 1), expected, words);

    // Another member took the word: the message to that member marks it.
    await emit(snapshotOf([message(9, { text: "@claude-a", mentions: ["planner-b"] })], { members: [
      { ...renamed[0], handles: ["juniper"] }, { ...renamed[1], handle: "claude-a", handles: ["claude-a", "scout"] }] }));
    await waitForSeq(page, 9);
    assert.deepEqual(await marked(9), ["@claude-a"]);
  });
});

test("the list of the @ picker has no old handle", { skip: !chromium && "Playwright is not installed" }, async () => {
  const { choicesFor, mentionAt } = await load("mention-picker.js");
  const found = words => choicesFor(mentionAt(words, words.length), snapshotOf([], { members: renamed })).map(row => row.handle);
  assert.deepEqual(found("@"), ["juniper", "scout", "everyone"], "Everyone stands at the end");
  assert.deepEqual(found("@claude-a"), []);
});

test("each message is shown once across a reconnect", { skip: !chromium && "Playwright is not installed" }, async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(span(1, 5)));
    await waitForSeq(page, 5);
    await page.evaluate(() => window.dispatchEvent(new Event("offline")));
    await sendLine(page, "Connection lost. Reconnecting…").waitFor();
    assert.equal((await seqs(page)).length, 5, "the messages stay while the page is not connected");
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await page.waitForFunction(() => window.streams === 2);
    await emit(snapshotOf(span(3, 8), { earlier: 3 }));
    await waitForSeq(page, 8);
    assert.deepEqual(await seqs(page), [1, 2, 3, 4, 5, 6, 7, 8]);
    assert.equal(await page.locator(".earlier").count(), 0, "the held list still starts at the oldest message");
  });
});

test("a snapshot that does not reach the held list replaces it, and Earlier messages fills the hole", { skip: !chromium && "Playwright is not installed" }, async () => {
  let refuse = true;
  const history = params => {
    if (refuse) {
      refuse = false;
      return { status: 503, json: { error: "policy_unavailable" } };
    }
    const before = Number(params.get("before"));
    return { json: { messages: span(before - 20, before), earlier: null, receipts: {}, images: {} } };
  };
  await withRoom(async ({ page, emit, pages }) => {
    await emit(snapshotOf(span(1, 20)));
    await waitForSeq(page, 20);
    await emit(snapshotOf(span(41, 60), { earlier: 41 }));
    await waitForSeq(page, 60);
    assert.deepEqual(await seqs(page), span(41, 60).map(item => item.seq));

    await scrollTo(page, 0);
    const top = await topOf(page, 41);
    await page.locator(".earlier").click();
    await page.getByText("Could not load earlier messages. Try again.").waitFor();
    await page.locator(".earlier").click();
    await waitForSeq(page, 21);
    assert.deepEqual(pages, [{ room: "desk", before: "41" }, { room: "desk", before: "41" }]);
    assert.deepEqual(await seqs(page), span(21, 60).map(item => item.seq), "the repeated message 41 is dropped");
    assert.equal(await page.locator(".earlier").count(), 0);
    // The line about the failed try stood above the message for a moment, so the place is compared loosely.
    assert.ok(Math.abs(await topOf(page, 41) - top) < 60, "the reader keeps the place");
  }, { history });
});

test("an arrival does not move the view; the button counts and jumps", { skip: !chromium && "Playwright is not installed" }, async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(span(1, 30)));
    await waitForSeq(page, 30);
    assert.ok(await fromEnd(page) <= 1, "a room opens at its newest message");
    await emit(snapshotOf(span(1, 31)));
    await waitForSeq(page, 31);
    assert.ok(await fromEnd(page) <= 1, "a reader at the end follows");
    assert.equal(await page.locator(".new-line button").count(), 0);

    await scrollTo(page, 900);
    const row = await page.locator(".feed").evaluate(node => Number([...node.querySelectorAll(".message")]
      .find(item => item.getBoundingClientRect().top >= node.getBoundingClientRect().top).dataset.seq));
    const top = await topOf(page, row);
    // The acknowledgement is not drawn and not counted.
    await emit(snapshotOf([...span(1, 32), message(33, { kind: "working", for_seq: 1, text: "On it." }),
      message(34, { kind: "card", text: "From a newer room." })]));
    const button = page.locator(".new-line button");
    await button.waitFor();
    assert.match(await button.textContent(), /^1 new message /);
    assert.ok(Math.abs(await topOf(page, row) - top) <= 1, "the view stays where the reader is");
    assert.equal(await page.locator(".new-line").getAttribute("role"), "status");
    await button.click();
    await button.waitFor({ state: "detached" });
    assert.ok(await fromEnd(page) <= 1);
  });
});

test("an empty room offers its members", { skip: !chromium && "Playwright is not installed" }, async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([]));
    await page.getByRole("button", { name: "Write to Planner" }).click();
    await waitForDraft(page, "@planner-b ");
  });
});

test("the members stand once: in the column on a wide screen, as faces in the head on a narrow one", { skip: !chromium && "Playwright is not installed" }, async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await waitForSeq(page, 415);
    assert.equal(await page.locator(".face-row").isVisible(), false);
    assert.equal(await page.locator(".room-side .member[data-color]:not([data-role])").count(), 2);
    await page.setViewportSize({ width: 390, height: 740 });
    await page.locator(".face-row").waitFor();
    assert.equal(await page.locator(".room-side").isVisible(), false);
  });
});

test("a code box of an agent in a room has its copy button, and one of a person has none", { skip: !chromium && "Playwright is not installed" }, async () => {
  await withRoom(async ({ page, emit }) => {
    const code = "```\nmake test\n```";
    await emit(snapshotOf([message(1, { sender_id: agents(1)[0].id, text: code }), message(2, { role: "user", sender_id: "operator", text: code })],
      { members: agents(1) }));
    await waitForSeq(page, 2);
    assert.equal(await page.locator('.feed [data-seq="1"] pre button').count(), 1);
    assert.equal(await page.locator('.feed [data-seq="2"] pre button').count(), 0);
  });
});

test("on a phone the members are in the three-dot menu, and their faces in the head", { skip: !chromium && "Playwright is not installed" }, async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await waitForSeq(page, 415);
    const sizes = await page.locator(".room .composer").evaluate(form => ({
      inner: form.clientWidth, text: form.querySelector("textarea").getBoundingClientRect(),
      page: document.documentElement.scrollWidth,
    }));
    assert.ok(sizes.text.width >= sizes.inner * 0.4, `the text has ${sizes.text.width} of ${sizes.inner} px`);
    assert.ok(sizes.page <= 360, "the page does not scroll sideways");
    assert.equal(await page.locator(".room-side").isVisible(), false);
    assert.equal(await page.locator("#open-sessions").isVisible(), true);
    assert.equal(await page.locator("#open-menu").isVisible(), true);
    assert.equal(await page.locator(".room-head .face-row button").count(), 2);
    await page.locator("#open-menu").click();
    await page.getByRole("menuitem", { name: "Members" }).click();
    assert.equal(await page.locator(".room-dialog .member").count(), 3);
  }, { viewport: { width: 360, height: 740 } });
});
}

