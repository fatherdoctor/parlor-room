// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The view of a room and its row in the chat list. The snapshot is tests/fixtures/room_snapshot.json; every other
// message is invented, and no request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const chat = { id: "demo", label: "Demo chat", provider: "claude", kind: "session" };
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
const draftOf = page => page.locator(".room .composer textarea").inputValue();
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

test("the view has its fixed parts with a room of two", async () => {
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

test("a short message is marked, and text, names and mentions stay text", async () => {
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

test("a post of another person has the label of its account, and an own one says You", async () => {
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

test("the label that an older page brings stays when the next snapshot does not have it", async () => {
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

test("an old handle is marked as it was written, and only for a member that the message names", async () => {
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

test("the list of the @ picker has no old handle", async () => {
  const { choicesFor, mentionAt } = await load("mention-picker.js");
  const found = words => choicesFor(mentionAt(words, words.length), snapshotOf([], { members: renamed })).map(row => row.handle);
  assert.deepEqual(found("@"), ["juniper", "scout", "everyone"], "Everyone stands at the end");
  assert.deepEqual(found("@claude-a"), []);
});

test("each message is shown once across a reconnect", async () => {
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

test("a snapshot that does not reach the held list replaces it, and Earlier messages fills the hole", async () => {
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

test("an arrival does not move the view; the button counts and jumps", async () => {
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

test("an empty room offers its members", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([]));
    await page.getByRole("button", { name: "Write to Planner" }).click();
    await waitForDraft(page, "@planner-b ");
  });
});

test("the members stand once: in the column on a wide screen, as faces in the head on a narrow one", async () => {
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

test("a code box of an agent in a room has its copy button, and one of a person has none", async () => {
  await withRoom(async ({ page, emit }) => {
    const code = "```\nmake test\n```";
    await emit(snapshotOf([message(1, { sender_id: agents(1)[0].id, text: code }), message(2, { role: "user", sender_id: "operator", text: code })],
      { members: agents(1) }));
    await waitForSeq(page, 2);
    assert.equal(await page.locator('.feed [data-seq="1"] pre button').count(), 1);
    assert.equal(await page.locator('.feed [data-seq="2"] pre button').count(), 0);
  });
});

test("on a phone the members are in the three-dot menu, and their faces in the head", async () => {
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

// --- The picture: sizes and places with the look of the page ---

const boxOf = (page, selector) => page.locator(selector).first().evaluate(node => {
  const { left, right, top, bottom, width, height } = node.getBoundingClientRect();
  return { left, right, top, bottom, width, height };
});
const lookLoaded = page => page.waitForFunction(() => document.documentElement.dataset.look);
const agents = count => Array.from({ length: count }, (_, index) => ({
  ...fixture.members[0], id: `agent-${index}`, handle: `agent-${index}`, label: `Agent ${index}`, profile: null }));

for (const [width, height] of [[1280, 720], [390, 844], [320, 640]]) {
  test(`at ${width} px a notice crosses the feed and the message box has its width`, async () => {
    await withRoom(async ({ page, emit }) => {
      await emit(fixture);
      await waitForSeq(page, 415);
      await lookLoaded(page);
      const feed = await boxOf(page, ".feed");
      const notice = await boxOf(page, '.message[data-kind="notice"] .body');
      const middle = box => (box.left + box.right) / 2;
      assert.ok(notice.width > feed.width * 0.7, `the notice has ${notice.width} of ${feed.width} px`);
      assert.ok(Math.abs(middle(notice) - middle(feed)) < 8, "the notice is centered");

      const panel = await boxOf(page, ".room .composer");
      // On a wide page the person's own message, the first one, is as wide as its text.
      const bubble = await boxOf(page, `.message[data-kind="message"]${width > 704 ? '[data-role="agent"]' : ""} > .body`);
      assert.ok(Math.abs(panel.left - bubble.left) <= 1 && Math.abs(panel.right - bubble.right) <= 1, "the box has the edges of the messages");
      const parts = await Promise.all([".composer textarea", ".at-button", ".add-button", ".send-button"].map(part => boxOf(page, `.room ${part}`)));
      const [text, at, , send] = parts;
      for (const part of parts) assert.ok(part.height >= 44 && part.width >= 44, JSON.stringify(parts));
      for (const [index, part] of parts.slice(2).entries()) {
        assert.ok(part.bottom === at.bottom && part.left >= parts[index + 1].right, "@, + and Send stand in one row");
      }
      if (width > 704) assert.ok(text.right <= at.left && text.bottom === at.bottom, "the text, then its buttons");
      else assert.ok(text.bottom <= at.top && text.width >= width * 0.8, "the text above its buttons");
      assert.ok(panel.right - send.right < 10 && panel.height < (width > 704 ? 60 : 110), `${panel.height} px`);
    }, { viewport: { width, height } });
  });
}

for (const width of [640, 704, 768, 1440]) {
  test(`at ${width} px "@", "+" and Send lie side by side at the end of the box, with one gap`, async () => {
    await withRoom(async ({ page, emit }) => {
      const one = { members: fixture.members.slice(0, 1), room: { ...fixture.room, needs_mention: false } };
      // The words about whom the text asks stand before the buttons, and a room with one agent has no "@".
      for (const [extra, text, names] of [[{}, "", [".at-button", ".add-button", ".send-button"]],
        [{}, "@claude-a please look", [".asks button", ".at-button", ".add-button", ".send-button"]],
        [one, "", [".add-button", ".send-button"]]]) {
        await emit({ ...fixture, ...extra });
        await waitForSeq(page, 415);
        await lookLoaded(page);
        await page.locator(".room .composer textarea").fill(text);
        await page.locator(`.room ${names[0]}`).waitFor();
        await page.waitForFunction(count => document.querySelectorAll(".room .at-button").length === count, names.includes(".at-button") ? 1 : 0);
        const parts = await Promise.all(names.map(name => boxOf(page, `.room ${name}`)));
        const words = `${text}: ${JSON.stringify(parts)}`;
        for (const [index, part] of parts.entries()) {
          if (index) assert.ok(part.left >= parts[index - 1].right && part.bottom === parts[0].bottom, words);
          if (names[index].startsWith(".asks")) continue;
          assert.ok(Math.abs(part.width - 44) <= .5, words);
          if (index && !names[index - 1].startsWith(".asks")) assert.ok(Math.abs(part.left - parts[index - 1].right - 4) <= .5, words);
        }
        assert.ok((await boxOf(page, ".room .composer")).right - parts.at(-1).right < 10, words);
      }
    }, { viewport: { width, height: 740 } });
  });
}

test("on a phone of 360 px the message box takes at least 85 % of the page, and the text grows to five lines", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await waitForSeq(page, 415);
    await lookLoaded(page);
    const lines = async () => (await boxOf(page, ".room .composer textarea")).height - 44;
    assert.ok((await boxOf(page, ".room .composer")).width >= 360 * 0.85, "the box");
    const field = page.locator(".room .composer textarea");
    assert.ok((await boxOf(page, ".room .composer textarea")).width >= 360 * 0.85, "the text too");
    for (const [count, more] of [[1, 0], [3, 48], [5, 96], [9, 96]]) {
      await field.fill(Array(count).fill("A line").join("\n"));
      assert.ok(Math.abs(await lines() - more) <= 1, `${count} lines: ${await lines()}`);
    }
    const outline = await field.evaluate(node => getComputedStyle(node).outlineStyle);
    assert.equal(outline, "none", "the box has one line around it, not two");
  }, { viewport: { width: 360, height: 740 }, touch: true });
});

test("the person's own message is filled: on a phone as wide as the others with its face, on a wide page at the right with its time alone", async () => {
  for (const width of [390, 1280]) {
    await withRoom(async ({ page, emit }) => {
      await emit(snapshotOf([message(1, { role: "user", sender_id: "operator", text: "Short." }), message(2, { text: "Short." })]));
      await waitForSeq(page, 2);
      await lookLoaded(page);
      const [own, other, face, name] = await Promise.all(['[data-seq="1"] .body', '[data-seq="2"] .body', '[data-seq="1"] .face',
        '[data-seq="1"] .name'].map(part => boxOf(page, `.feed ${part}`)));
      if (width === 390) {
        assert.ok(Math.abs(own.width - other.width) <= 1, `${own.width} and ${other.width}`);
        assert.ok(face.left > name.right && face.top < name.bottom, "the face is at the right, in the line of the name");
        assert.ok(face.right < own.right && face.top > own.top, "inside the bubble");
      } else {
        assert.ok(Math.abs(own.right - other.right) <= 1 && own.width < other.width * .75, `${own.width} and ${other.width}`);
        const time = await boxOf(page, '.feed [data-seq="1"] time');
        assert.ok(face.width === 0 && time.width > 0 && time.right < own.left && time.top >= own.top && time.bottom <= own.bottom, "the time stands before it");
      }
      const [fill, plain] = await page.locator(".feed .body").evaluateAll(nodes => nodes.map(node => getComputedStyle(node).backgroundColor));
      assert.notEqual(fill, plain);
    }, { viewport: { width, height: 740 } });
  }
});

test("nothing scrolls the page sideways at 320 px or at twice the text size", async () => {
  await withRoom(async ({ page, emit }) => {
    const wide = `| ${"Column | ".repeat(12)}\n|${"---|".repeat(12)}\n| ${"value | ".repeat(12)}`;
    await emit(snapshotOf([message(1, { text: "x".repeat(300) }), message(2, { text: `https://example.org/${"a".repeat(300)}` }),
      message(3, { text: `\`\`\`\n${"code ".repeat(80)}\n\`\`\`` }), message(4, { text: wide })],
    { members: [...fixture.members, ...agents(10)] }));
    await waitForSeq(page, 4);
    await lookLoaded(page);
    for (const size of ["100%", "200%"]) {
      await page.evaluate(value => { document.documentElement.style.fontSize = value; }, size);
      const over = await page.evaluate(() => ["html", ".room", ".feed", ".room-head", ".room .composer"].filter(name => {
        const node = document.querySelector(name);
        return node.scrollWidth > node.clientWidth;
      }));
      assert.deepEqual(over, [], size);
      const head = await boxOf(page, ".room-head");
      const faces = await boxOf(page, ".open-members");
      assert.ok(faces.bottom <= head.bottom && faces.right <= head.right, "the head holds its button");
    }
    const table = await page.locator(".table-scroll").evaluate(node => [node.scrollWidth, node.clientWidth]);
    assert.ok(table[0] > table[1], "a wide table scrolls in its own box");
  }, { viewport: { width: 320, height: 640 } });
});

for (const width of [360, 412]) {
  test(`at ${width} px the faces of four agents all stand beside the title`, async () => {
    await withRoom(async ({ page, emit }) => {
      await emit(snapshotOf(span(1, 3), { room: { ...fixture.room, label: "House" }, members: agents(4) }));
      await waitForSeq(page, 3);
      await lookLoaded(page);
      const targets = await page.locator(".face-row button").evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
      const title = await page.locator(".room-title h1").evaluate(node => ({ ...node.getBoundingClientRect().toJSON(),
        cut: node.scrollWidth > node.clientWidth || node.offsetHeight > 1.5 * parseFloat(getComputedStyle(node).lineHeight) }));
      assert.equal(targets.length, 4);
      assert.equal(await page.locator(".open-members").count(), 0);
      assert.equal(title.cut, false, "the name is whole and has one line");
      for (const [index, box] of targets.entries()) {
        assert.ok(box.width >= 40 && box.height >= 44 && box.left >= (index ? targets[index - 1].right : title.right), JSON.stringify(targets));
        assert.equal(box.top, targets[0].top, "one row");
      }
      assert.ok(targets[3].right <= (await boxOf(page, "#open-menu")).left, "clear of the three dots");
      assert.ok((await boxOf(page, ".room-head")).height <= 56);
    }, { viewport: { width, height: 740 }, touch: true });
  });
}

test("an address too wide for a phone is one shortened line, whole for a reader and for a copy", async () => {
  await withRoom(async ({ page, emit }) => {
    const long = `https://example.org/${"tides/".repeat(30)}harbor`;
    await emit(snapshotOf([message(1, { text: `Look here: ${long}.` }), message(2, { text: "Short: https://example.org/a." })]));
    await waitForSeq(page, 2);
    const [wide, short] = await page.locator(".feed a.address").evaluateAll(list => list.map(node => {
      const { height, right } = node.getBoundingClientRect();
      const body = node.closest(".body").getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(node);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      return { text: node.textContent, copied: String(getSelection()), cut: node.scrollWidth > node.clientWidth, height, inside: right <= body.right };
    }));
    assert.deepEqual([wide.text, wide.copied, wide.cut, wide.inside], [long, long, true, true]);
    assert.deepEqual([short.text, short.cut, short.inside], ["https://example.org/a", false, true]);
    assert.ok(Math.abs(wide.height - short.height) < 1, "one line");
    assert.equal(await page.locator(".feed").evaluate(node => node.scrollWidth <= node.clientWidth), true);
  }, { viewport: { width: 360, height: 740 }, touch: true });
});

test("a member has one face and one color in every place, and no two members share them", async () => {
  await withRoom(async ({ page, emit }) => {
    const members = [{ ...agents(1)[0], profile: { name: "First", face: "owl", look: "rose" } }, ...agents(5).slice(1)];
    await emit(snapshotOf(members.map((member, index) => message(index + 1, { sender_id: member.id })), { members }));
    await waitForSeq(page, 5);
    await lookLoaded(page);
    const facesIn = selector => page.locator(`${selector} .face`).evaluateAll(nodes =>
      nodes.map(node => `${node.dataset.face} ${node.dataset.color}`));
    const side = await facesIn(".room-side .member[data-color]");
    assert.equal(side[0], "owl rose");
    assert.equal(new Set(side.map(words => words.split(" ")[0])).size, 5);
    assert.equal(new Set(side.map(words => words.split(" ")[1])).size, 5);
    assert.ok(side.every(words => !/blank|slate|undefined/.test(words)), side.join());
    assert.deepEqual(await facesIn(".feed"), side);
    assert.deepEqual(await facesIn(".face-row"), side);
    for (const [width, count, rest] of [[412, 3, "+2"], [360, 3, "+2"], [340, 2, "+3"]]) {
      await page.setViewportSize({ width, height: 740 });
      await page.waitForFunction(text => document.querySelector(".open-members")?.textContent === text, rest);
      assert.deepEqual(await facesIn(".face-row"), side.slice(0, count));
      const targets = await page.locator(".face-row button").evaluateAll(nodes => nodes.map(node => {
        const { left, right, width: wide, height } = node.getBoundingClientRect();
        return { left, right, wide, height };
      }));
      for (const [index, box] of targets.entries()) {
        assert.ok(box.wide >= 40 && box.height >= 44 && (!index || box.left >= targets[index - 1].right), JSON.stringify(targets));
      }
      assert.ok(targets[0].left >= (await boxOf(page, ".room-title")).right, "beside the title");
    }
  });
});

test("in the head of a phone the busy faces come first, and none moves while they are in use", async () => {
  await withRoom(async ({ page, emit }) => {
    const five = busy => agents(5).map((member, index) => ({ ...member, profile: { name: `Agent ${index}`,
      look: ["teal", "amber", "blue", "rose", "green"][index] }, running: busy.includes(index) }));
    const show = busy => emit(snapshotOf(span(1, 3), { members: five(busy) }));
    const row = page.locator(".face-row");
    const button = row.locator("button").first();
    const colors = () => row.locator(".face").evaluateAll(nodes => nodes.map(node => node.dataset.color));
    const waitFor = expected => page.waitForFunction(words => words === [...document.querySelectorAll(".face-row .face")]
      .map(node => node.dataset.color).join(), expected.join());
    const signs = () => row.locator(".face").evaluateAll(nodes => nodes.map(node => node.dataset.busy ?? ""));
    await show([]);
    await waitFor(["teal", "amber", "blue"]);
    await show([1, 4]);
    await waitFor(["amber", "green", "teal"]);
    assert.deepEqual(await signs(), ["true", "true", ""]);
    assert.equal(await row.locator(".open-members").textContent(), "+2");

    for (const [hold, release] of [[() => button.focus(), () => page.evaluate(() => document.activeElement.blur())], [() => row.hover(), () => page.mouse.move(5, 600)]]) {
      await hold();
      await show([3]);
      await page.waitForFunction(() => !document.querySelector(".face-row .face[data-busy]"));
      assert.deepEqual(await colors(), ["amber", "green", "teal"], "nothing jumps");
      await release();
      await waitFor(["rose", "teal", "amber"]);
      await show([1, 4]);
      await waitFor(["amber", "green", "teal"]);
    }

    // The sign stays clear of the middle of the face.
    await lookLoaded(page);
    const sign = await row.locator(".face").first().evaluate(node => {
      const { width, height, right, bottom } = getComputedStyle(node, "::after");
      return { left: node.offsetWidth - parseFloat(right) - parseFloat(width), top: node.offsetHeight - parseFloat(bottom)
        - parseFloat(height), face: node.offsetWidth };
    });
    assert.ok(sign.left > sign.face / 2 && sign.top > sign.face * .75, JSON.stringify(sign));
  }, { viewport: { width: 411, height: 844 } });
});

test("on a touch screen the heads of all messages are equally high, and each control is a full target", async () => {
  await withRoom(async ({ page, emit }) => {
    const long = message(416, { text: "A line\n".repeat(30) });
    await emit({ ...fixture, messages: [...fixture.messages, long] });
    await waitForSeq(page, 416);
    await lookLoaded(page);
    const heads = await page.locator('.message[data-kind="message"] .by').evaluateAll(nodes => nodes.map(node => node.offsetHeight));
    assert.ok(Math.abs(heads[0] - heads[1]) <= 1 && heads[0] < 30, heads.join());
    await page.evaluate(() => { document.documentElement.dataset.textSize = "small"; });
    for (const part of [".feed button.name", ".fold", ".face-row button", ".at-button", ".add-button", ".send-button"]) {
      const box = await boxOf(page, `.room ${part}`);
      assert.ok(box.height >= 44 && box.width >= (part.startsWith(".face-row") ? 40 : 44), `${part}: ${box.width} x ${box.height}`);
    }
  }, { viewport: { width: 390, height: 844 }, touch: true });
});

test("in full screen the controls stay clear of the round corners of a phone, and a tab loses no space", async () => {
  for (const [width, height] of [[390, 844], [390, 480]]) {
    await withRoom(async ({ page, emit }) => {
      await emit(snapshotOf(span(1, 9), { room: { ...fixture.room, label: "Signal Lab" }, members: agents(5), offers: ["nudge", "mute"] }));
      await waitForSeq(page, 9);
      await lookLoaded(page);
      // The icon has to stay clear, not the space for the finger around it.
      const corners = ["#open-sessions > span", "#open-menu > span", ".room .composer"];
      const boxes = () => Promise.all(corners.map(name => boxOf(page, name)));
      const [menu, more, box] = await boxes();
      assert.deepEqual([box.left, width - box.right], [12, 12], "a tab");
      assert.ok(Math.abs(menu.left - 12) <= 1 && width - more.right < 24, `a tab: ${menu.left}, ${width - more.right}`);
      assert.ok(menu.top < 28 && height - box.bottom === 8, `a tab: ${menu.top}, ${height - box.bottom}`);

      // The browser allows full screen only after a press.
      await page.evaluate(() => document.addEventListener("click", () => document.documentElement.requestFullscreen(), { once: true }));
      await page.locator(".message .copy").last().click();
      await page.waitForFunction(() => matchMedia("(display-mode: fullscreen)").matches);
      const away = async name => {
        for (const box of await page.locator(name).evaluateAll(nodes => nodes.filter(node => node.offsetWidth).map(node => {
          const { left, top, right, bottom } = node.getBoundingClientRect();
          return [left, top, innerWidth - right, innerHeight - bottom];
        }))) {
          assert.ok(Math.min(box[0], box[2]) >= 19.5 && Math.min(box[1], box[3]) >= 17.5, `${name}: ${box}`);
        }
      };
      for (const name of corners) await away(name);
      const full = await boxes();
      const lines = await page.locator(".room-title h1").evaluate(node => node.offsetHeight / parseFloat(getComputedStyle(node).lineHeight));
      assert.ok(lines < 1.5, "the title keeps one line");
      assert.ok(full[0].top <= 44 && height - full[2].bottom <= 20, "no more space than that");
      assert.ok(full[2].right - full[2].left >= width * 0.85, "the box keeps its width");

      await page.locator(".open-members").click();
      await away("dialog.room-dialog");
      await page.locator(".room-dialog .member button.name").last().click();
      await away(".member-menu button"); // The sheet itself lies on the lower edge.
      await page.keyboard.press("Escape");
      if (await page.locator("dialog[open]").count()) await page.keyboard.press("Escape");

      // An upright page of 480 px has the keyboard below it, so the box has no round corners there. A long text stops
      // at five lines and leaves a part of the messages in sight.
      await page.locator(".room .composer textarea").fill("A line\n".repeat(12));
      await page.locator(".room .composer textarea").focus();
      const below = height - (await boxOf(page, ".room .composer")).bottom;
      assert.ok(height === 480 ? below < 6 : below >= 17.5, `while typing: ${below}`);
      assert.ok((await boxOf(page, ".feed")).height > 100, "messages stay in sight");
    }, { viewport: { width, height }, touch: true });
  }
});

test("a key in the text draws no message again", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(span(1, 30)));
    await waitForSeq(page, 30);
    await lookLoaded(page);
    // Each draw of the feed measures where the reader is, so it asks the rows for their boxes.
    await page.evaluate(() => {
      window.measured = 0;
      const { getBoundingClientRect } = Element.prototype;
      Element.prototype.getBoundingClientRect = function () {
        if (this.matches(".message")) window.measured += 1;
        return getBoundingClientRect.call(this);
      };
    });
    await page.locator(".room .composer textarea").click();
    await page.keyboard.type("Hello there");
    assert.equal(await page.evaluate(() => window.measured), 0);
  });
});

test("the @ button types an @ at the cursor, apart from the word before it", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    const button = page.getByRole("button", { name: "Mention a member" });
    await button.click();
    await waitForDraft(page, "@");
    assert.equal(await field.evaluate(node => node === document.activeElement), true);
    await field.fill("ask now");
    await field.evaluate(node => node.setSelectionRange(3, 3));
    await button.click();
    await waitForDraft(page, "ask @ now");
    assert.equal(await field.evaluate(node => node.selectionStart), 5);
  });
});

test("the times follow the setting of the reader, in the feed and in a notice", async () => {
  for (const [locale, words] of [["en-US", /^\d{1,2}:\d\d\s[AP]M$/], ["de-DE", /^\d{1,2}:\d\d$/]]) {
    await withRoom(async ({ page, emit }) => {
      await emit(fixture);
      await waitForSeq(page, 415);
      const times = await page.locator(".feed time").allTextContents();
      assert.equal(times.length, 3);
      for (const time of times) assert.match(time, words, locale);
    }, { locale });
  }
});

test("the message box shows the keyboard focus, and code has a ground of its own", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([message(1, { text: "```\ncode\n```" })]));
    await waitForSeq(page, 1);
    await lookLoaded(page);
    const line = () => page.locator(".room .composer").evaluate(node => getComputedStyle(node).borderTopColor);
    const before = await line();
    await page.locator(".room .composer textarea").focus();
    assert.notEqual(await line(), before, "the line around the box changes");
    const [bubble, pre, code] = await page.evaluate(() => [".message .body", ".message pre", ".message pre code"]
      .map(name => getComputedStyle(document.querySelector(name)).backgroundColor));
    assert.notEqual(pre, bubble);
    assert.equal(code, "rgba(0, 0, 0, 0)", "the text does not cover the ground of the box");
  });
});

// --- The operator's post ---

// The person's own messages: the text, the word of the mark, and the line below, if there is one.
const ownRows = page => page.locator('.feed .message[data-role="operator"]').evaluateAll(rows => rows.map(row =>
  [row.querySelector(".copy").textContent, row.querySelector(".receipt")?.dataset.word ?? null, row.querySelector(".again")?.textContent ?? null]));
const ownMark = (page, text, word) => page.locator('.feed .message[data-role="operator"]').filter({ hasText: text })
  .locator(`.receipt[data-word="${word}"]`).waitFor({ state: "attached" });
const again = page => page.locator(".receipt .again");
const stored = (seq, body) => message(seq, { role: "user", sender_id: "operator", text: body.text, client_msg_id: body.client_msg_id });
const sendsReach = async (sends, count) => {
  const end = Date.now() + 10000;
  while (sends.length < count) {
    assert.ok(Date.now() < end, `${sends.length} of ${count} posts went out`);
    await new Promise(resolve => setTimeout(resolve, 10));
  }
};

test("a post stands in the feed at once, is filled when the room has it, and never shows twice", async () => {
  let answer = null;
  await withRoom(async ({ page, emit, sends }) => {
    await emit(snapshotOf(span(1, 30)));
    await waitForSeq(page, 30);
    await lookLoaded(page);
    await scrollTo(page, 200);
    const field = page.locator(".room .composer textarea");
    await field.fill("@claude-a\u00a0please look\u200d");
    await page.locator(".room .composer").getByRole("button", { name: "Send" }).tap(); // Enter makes a line under a finger.
    await ownMark(page, "please look", "Sent");
    assert.equal(await draftOf(page), "", "the box is empty and ready");
    assert.equal(await field.evaluate(node => node === document.activeElement), true);
    assert.equal(await page.getByText("Sending").count(), 0);
    assert.ok(await fromEnd(page) <= 1, "the person sees the own message");
    await sendsReach(sends, 1);
    assert.equal(sends[0].room, "desk");
    assert.equal(sends[0].text, "@claude-a please look");
    assert.match(sends[0].client_msg_id, /^[0-9a-f]{32}$/);
    assert.deepEqual(Object.keys(sends[0]).sort(), ["client_msg_id", "room", "text"]);

    // The same element from the press to the copy of the room, at the same place: nothing flickers and nothing moves.
    const row = page.locator('.feed .message[data-role="operator"]');
    await row.evaluate(node => { window.ownRow = node; });
    const places = () => row.evaluate(node => [".body", ".sign"].map(name => {
      const { left, top, width, height } = node.querySelector(name).getBoundingClientRect();
      return [left, top, width, height].map(Math.round);
    }));
    const before = await places();
    await answer();
    await ownMark(page, "please look", "Received");
    assert.deepEqual(await places(), before);
    await emit(snapshotOf([...span(1, 30), stored(31, sends[0])]));
    await waitForSeq(page, 31);
    assert.deepEqual((await ownRows(page)).map(([, word]) => word), ["Received"]);
    assert.equal(await row.evaluate(node => node === window.ownRow), true);
    assert.deepEqual(await places(), before);
  }, { viewport: { width: 390, height: 844 }, touch: true,
    send: route => new Promise(resolve => { answer = async () => { await route.fulfill({ json: { ok: true } }); resolve(); }; }) });
});

test("two posts in a row keep their order, and each has its own mark", async () => {
  const answers = [];
  await withRoom(async ({ page, emit, sends }) => {
    await emit(snapshotOf(span(1, 3)));
    const field = page.locator(".room .composer textarea");
    for (const text of ["One", "Two"]) {
      await field.fill(text);
      await field.press("Enter");
    }
    await ownMark(page, "Two", "Sent");
    assert.deepEqual(await ownRows(page), [["One", "Sent", null], ["Two", "Sent", null]]);
    await sendsReach(sends, 1);
    await new Promise(resolve => setTimeout(resolve, 100));
    assert.deepEqual(sends.map(body => body.text), ["One"], "the second one waits for the answer of the first");
    await answers[0].fulfill({ status: 409, json: { error: "other" } });
    await ownMark(page, "One", "Not sent");
    await sendsReach(sends, 2);
    await answers[1].fulfill({ json: { ok: true } });
    await ownMark(page, "Two", "Received");
    assert.deepEqual(await ownRows(page), [["One", "Not sent", "Not sent. Tap to try again"], ["Two", "Received", null]]);
  }, { send: route => { answers.push(route); } });
});

for (const [width, touch] of [[360, true], [390, true], [900, false], [1024, true], [1440, false]]) {
  test(`at ${width} px the mark of a post lies on the lower right edge of its bubble, as in a chat, and covers nothing`, async () => {
    const answers = [];
    await withRoom(async ({ page, emit, sends }) => {
      await emit(snapshotOf(span(1, 3)));
      await waitForSeq(page, 3);
      await lookLoaded(page);
      const field = page.locator(".room .composer textarea");
      for (const text of ["Yes", "No", "Later"]) {
        await field.fill(text);
        await field.press(touch ? "Control+Enter" : "Enter"); // Enter makes a line under a finger.
      }
      await sendsReach(sends, 1);
      await answers[0].fulfill({ json: { ok: true } });
      await sendsReach(sends, 2);
      await answers[1].fulfill({ status: 409, json: { error: "other" } });
      await sendsReach(sends, 3);
      for (const [text, word] of [["Yes", "Received"], ["No", "Not sent"], ["Later", "Sent"]]) await ownMark(page, text, word);
      const rows = await page.locator('.feed .message[data-role="operator"]').evaluateAll(nodes => nodes.map(node => Object.fromEntries(
        [["sign", ".sign"], ["bubble", ".body"], ["face", ".face"], ["time", "time"], ["text", ".copy > p"], ["line", ".again"]]
          .map(([name, part]) => [name, node.querySelector(part)?.getBoundingClientRect().toJSON() ?? null]))));
      assert.equal(rows.length, 3);
      for (const [index, { sign, bubble, face, time, text, line }] of rows.entries()) {
        const name = `${index}: ${JSON.stringify({ sign, bubble })}`;
        assert.deepEqual([sign.width, sign.height], [18, 18], name);
        assert.ok(Math.abs(sign.top + 9 - bubble.bottom) <= 1, `half over the edge, ${name}`);
        assert.ok(Math.abs(bubble.right - sign.right - 12) <= 1, `at the right, ${name}`);
        // The ring around the mark has 2 px.
        for (const above of [face, time, text]) assert.ok(above.bottom <= sign.top - 1, `${name}: ${JSON.stringify(above)}`);
        const next = rows[index + 1]?.bubble;
        if (next) assert.ok(next.top >= sign.bottom + 2 && next.top >= (line?.bottom ?? 0), `the next bubble is free, ${name}`);
      }
    }, { viewport: { width, height: 844 }, touch, send: route => { answers.push(route); } });
  });
}

test("a 429 keeps the text and its client_msg_id, and says when to try again", async () => {
  const send = (route, body, count) => count === 1
    ? route.fulfill({ status: 429, json: { error: "rate_limited", retry_after: 1 } })
    : route.fulfill({ json: { ok: true } });
  await withRoom(async ({ page, emit, sends }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    await field.fill("One too many");
    await field.press("Enter");
    await again(page).waitFor();
    assert.equal(await again(page).textContent(), "Not sent: too many messages. Tap to try again after 1 second");
    await field.fill("Another text");
    await field.press("Enter");
    assert.equal(sends.length, 1, "nothing goes out before the time");
    assert.equal(await draftOf(page), "Another text");
    await page.waitForFunction(() => document.querySelector(".send-line").textContent === "");
    await again(page).click();
    await ownMark(page, "One too many", "Received");
    assert.equal(sends[1].client_msg_id, sends[0].client_msg_id);
  }, { send });
});

test("a post with no answer is repeated with one client_msg_id, then unsure, and a press tries again", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    await field.fill("Is anybody there?");
    await field.press("Enter");
    await ownMark(page, "Is anybody there?", "Sent");
    await again(page).waitFor({ timeout: 20000 });
    assert.equal(await again(page).textContent(), "Not sure it arrived. Tap to try again");
    assert.equal(sends.length, 4, "one try and three repeats");
    assert.equal(await draftOf(page), "");
    assert.equal(await page.locator(".send-line").textContent(), "", "one line about it, at the message");

    await again(page).click();
    await ownMark(page, "Is anybody there?", "Not sent");
    await again(page).click();
    await ownMark(page, "Is anybody there?", "Received");
    assert.equal(new Set(sends.map(body => body.client_msg_id)).size, 1, "the room can never store it twice");
  }, { send: (route, body, count) => count <= 4 ? route.abort()
    : count === 5 ? route.fulfill({ status: 409, json: { error: "other" } }) : route.fulfill({ json: { ok: true } }) });
});

test("a reload keeps each post with its client_msg_id, and sends nothing by itself", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    const field = page.locator(".room .composer textarea");
    const reload = async (messages = span(1, 3)) => {
      await page.reload();
      await page.waitForFunction(() => window.testStream);
      await emit(snapshotOf(messages));
      await waitForSeq(page, 3);
    };
    await emit(snapshotOf(span(1, 3)));
    for (const text of ["Is anybody there?", "And here?"]) {
      await field.fill(text);
      await field.press("Enter");
    }
    await sendsReach(sends, 1);
    await reload();
    await again(page).first().waitFor();
    assert.deepEqual(await ownRows(page), [["Is anybody there?", "Not sure", "Not sure it arrived. Tap to try again"],
      ["And here?", "Not sent", "Not sent. Tap to try again"]]);
    assert.equal(await draftOf(page), "");
    assert.equal(sends.length, 1);
    await again(page).first().click();
    await ownMark(page, "Is anybody there?", "Received");
    assert.equal(sends[1].client_msg_id, sends[0].client_msg_id);

    // The room has the first one now, so only the other one comes back.
    await emit(snapshotOf([...span(1, 3), stored(4, sends[0])]));
    await waitForSeq(page, 4);
    await reload([...span(1, 3), stored(4, sends[0])]);
    await again(page).waitFor();
    assert.deepEqual((await ownRows(page)).map(([text, word]) => [text, word]), [["Is anybody there?", null], ["And here?", "Not sent"]]);
  }, { send: (route, body, count) => count === 1 ? new Promise(() => {}) : route.fulfill({ json: { ok: true } }) });
});

test("a message on the stream answers the post that is still waiting", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    await emit(snapshotOf(span(1, 3)));
    const field = page.locator(".room .composer textarea");
    await field.fill("Hello all");
    await field.press("Enter");
    await sendsReach(sends, 1);
    await emit(snapshotOf([...span(1, 3), stored(4, sends[0])]));
    await waitForSeq(page, 4);
    assert.deepEqual(await ownRows(page), [["Hello all", "Received", null]]);
    // Longer than the wait before the first repeat.
    await new Promise(resolve => setTimeout(resolve, 1500));
    assert.equal(sends.length, 1, "nothing is repeated");
    assert.equal(await page.getByText("Hello all").count(), 1);
  }, { send: route => new Promise(resolve => setTimeout(resolve, 300)).then(() => route.abort()) });
});

// --- The row in the chat list ---

test("the row counts what this device has not shown, and opening the room ends the count", async () => {
  let last = 10;
  const summary = () => ({ room_generation: fixture.room_generation, last_seq: last, member_count: 2, paused: false, muted: false });
  await withRoom(async ({ page, emit }) => {
    const row = page.locator('#session-list [data-session="desk"]');
    await row.getByText("Connected").waitFor();
    assert.match(await row.textContent(), /Desk.*Connected · 2 agents/);
    assert.equal(await row.locator(".unread").count(), 0, "an old history is not news on a new device");
    last = 13;
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await row.getByText("3 new").waitFor();

    await row.click();
    await page.waitForFunction(() => window.testStream.url.startsWith("/api/room/events"));
    await emit(snapshotOf(span(1, 13)));
    await row.locator(".unread").waitFor({ state: "detached" });
    const seen = await page.evaluate(() => JSON.parse(localStorage.getItem("parlor-room:room-seen:desk")));
    assert.deepEqual(seen, { generation: fixture.room_generation, seq: 13 });
  }, { sessions: [chat, desk], summary, hash: "#s=demo" });
});
