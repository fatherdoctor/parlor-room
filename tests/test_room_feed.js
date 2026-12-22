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
  ...fixture, earlier: null, receipts: {}, images: {}, messages, ...extra,
});

async function withRoom(run, { sessions = [desk], viewport = { width: 1280, height: 720 }, send, history, summary, hash = "", touch = false, calm = false, late = null, locale = "en-US" } = {}) {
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
      if (late && url.pathname.endsWith("/look.css")) return late.then(() => serveApp(route, url.pathname));
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/${hash}`, { waitUntil: late ? "commit" : "load" });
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

test("an acknowledgement moves under the message it answers, once, or keeps its place", async () => {
  const { arrange } = await load("feed.js");
  const ack = (seq, target) => message(seq, { kind: "working", for_seq: target });
  const order = items => arrange(items).map(item => item.seq);
  assert.deepEqual(order([message(1), message(2), ack(3, 1), ack(4, 2), message(5)]), [1, 3, 2, 4, 5]);
  assert.deepEqual(order([message(7), ack(8, 1), message(9)]), [7, 8, 9]);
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
  const { cleanText } = await load("clean-text.js");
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
    ["chip.css", "picker.css", "image.css", "turn.css", "direct.css"]);
});

// --- The view ---

test("the view has its fixed parts with a room of two", async () => {
  await withRoom(async ({ page, emit }) => {
    assert.match(await page.evaluate(() => window.testStream.url), /^\/api\/room\/events\?room=desk$/);
    assert.equal(await page.locator(".connection").textContent(), "Connecting…");
    await emit(fixture);
    await waitForSeq(page, 415);
    assert.deepEqual(await page.locator(".room").evaluate(node => Array.from(node.children, child => child.classList[0])),
      ["room-head", "room-strip", "feed", "activity-bar", "composer"]);
    assert.equal(await page.locator("main.room").getAttribute("data-working"), "true");
    assert.equal(await page.locator(".room-title h1").textContent(), "Desk");
    assert.equal(await page.locator(".room-title .site").textContent(), "Example site");
    assert.equal(await page.locator(".room-head .count").textContent(), "1 person · 2 agents");
    assert.equal(await page.locator(".connection").textContent(), "");
    assert.equal(await page.locator("ol.turn, .picker, .skip, .stop").count(), 0, "no turn runs");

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
    assert.equal(await reply.locator(".handle").textContent(), "@claude-a");
    assert.equal(await reply.locator(".provider").textContent(), "Claude agent");
    const face = reply.locator(".face");
    assert.match(await face.evaluate(node => node.outerHTML),
      /^<span class="face" data-face="[a-z]+" data-color="teal" aria-hidden="true"><\/span>$/);
    const link = reply.locator(".reference a");
    assert.equal(await link.textContent(), "Mail thread");
    assert.equal(await link.getAttribute("href"), "https://mail.example.org/threads/t-4821a");
    assert.equal(await link.getAttribute("rel"), "noopener noreferrer");

    assert.equal(await page.locator('.message[data-seq="415"]').getAttribute("data-kind"), "notice");
    assert.equal(await page.locator('.message[data-seq="415"] .face').count(), 0);
    assert.match(await page.locator(".activity-bar").textContent(), /Planner is working/);

    const runner = page.locator(".room-side .member").nth(2);
    assert.equal(await runner.getAttribute("data-working"), "true");
    assert.equal(await runner.getAttribute("data-muted"), "true");
    assert.deepEqual(await runner.locator(".word").allTextContents(), ["Muted, still working"], "one state");
    const person = page.locator(".room-side .member").first();
    assert.equal(await person.getAttribute("data-role"), "operator");
    assert.deepEqual([await person.locator(".name").textContent(), await person.locator(".word").textContent()], ["You", "Here"]);
  });
});

test("an acknowledgement is drawn once and small, under the message it answers", async () => {
  await withRoom(async ({ page, emit }) => {
    const ack = message(3, { kind: "working", text: "On it.", for_seq: 1 });
    await emit(snapshotOf([message(1, { role: "user", sender_id: "operator" }), message(2), ack]));
    await waitForSeq(page, 3);
    await page.waitForFunction(() => document.documentElement.dataset.look);
    assert.deepEqual(await seqs(page), [1, 3, 2]);
    assert.equal(await page.getByText("On it.").count(), 1);
    const row = page.locator('.message[data-kind="working"]');
    assert.equal(await row.locator(".word").textContent(), "Acknowledged");
    const size = locator => locator.locator(".copy").evaluate(node => parseFloat(getComputedStyle(node).fontSize));
    assert.ok(await size(row) < await size(page.locator('.message[data-seq="2"]')));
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

test("each message is shown once across a reconnect", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(span(1, 5)));
    await waitForSeq(page, 5);
    await page.evaluate(() => window.dispatchEvent(new Event("offline")));
    await page.locator(".connection", { hasText: "Connection lost. Reconnecting…" }).waitFor();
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
    // The acknowledgement goes under message 1, above the reader.
    await emit(snapshotOf([...span(1, 32), message(33, { kind: "working", for_seq: 1, text: "On it." })]));
    const button = page.locator(".new-line button");
    await button.waitFor();
    assert.match(await button.textContent(), /^2 new messages/);
    assert.ok(Math.abs(await topOf(page, row) - top) <= 1, "the view stays where the reader is");
    assert.equal(await page.locator(".new-line").getAttribute("role"), "status");
    await button.click();
    await button.waitFor({ state: "detached" });
    assert.ok(await fromEnd(page) <= 1);
  });
});

test("a room stays at its newest message when the look arrives late", async () => {
  let arrive;
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(span(1, 30)));
    await waitForSeq(page, 30);
    const height = () => page.locator(".feed").evaluate(node => node.scrollHeight);
    const before = await height();
    arrive();
    await page.waitForFunction(() => document.documentElement.dataset.look);
    await page.waitForTimeout(200);
    assert.notEqual(await height(), before);
    assert.ok(await fromEnd(page) <= 1);
  }, { late: new Promise(resolve => { arrive = resolve; }) });
});

test("a room with a running turn opens at its newest message, above the strip and the bar", async () => {
  await withRoom(async ({ page, emit }) => {
    const ask = message(1, { role: "user", sender_id: "operator", text: "@everyone go" });
    const steps = [{ member: "claude-a", state: "replied", reply_seq: 2 }, { member: "planner-b", state: "working" }];
    await lookLoaded(page);
    await emit(snapshotOf([ask, ...span(2, 6)], { turn: { turn_id: "t1", seq: 1, state: "running", reason: null, steps } }));
    await page.locator(".activity-bar .stop").waitFor();
    await page.waitForTimeout(300);
    assert.ok(await fromEnd(page) <= 1, `${await fromEnd(page)} px from the end`);
  }, { viewport: { width: 390, height: 844 } });
});

test("a tap on a chat name opens the member's card, and the focus returns to the composer", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await page.locator('.message[data-seq="414"] button.name').click();
    const card = page.locator("dialog.room-dialog[open]");
    await card.waitFor();
    assert.equal(await card.locator("h2").textContent(), "Reviewer");
    const facts = await card.locator(".facts").textContent();
    for (const fact of ["@claude-a", "claude", "Not reported", "Live session", "Active"]) assert.ok(facts.includes(fact), fact);
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => document.activeElement === document.querySelector(".room .composer textarea"));
    await page.locator(".room-dialog").waitFor({ state: "detached" });
  });
});

test("an empty room offers its members", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([]));
    await page.getByRole("button", { name: "Write to Planner" }).click();
    await waitForDraft(page, "@planner-b ");
  });
});

test("on a phone the composer is one row, and the faces open the members", async () => {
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
    const members = page.getByRole("button", { name: "Members: 1 person · 2 agents" });
    assert.equal(await members.evaluate(node => Boolean(node.closest(".room-head"))), true, "with no turn there is no strip");
    const [head, feed] = [await boxOf(page, ".room-head"), await boxOf(page, ".feed")];
    assert.ok(Math.abs(feed.top - head.bottom) <= 1, "nothing stands between the head and the feed");
    await members.click();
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
  test(`at ${width} px a notice crosses the feed, the bar is inset and the composer is one row`, async () => {
    await withRoom(async ({ page, emit }) => {
      await emit(fixture);
      await waitForSeq(page, 415);
      await lookLoaded(page);
      const feed = await boxOf(page, ".feed");
      const notice = await boxOf(page, '.message[data-kind="notice"] .body');
      const middle = box => (box.left + box.right) / 2;
      assert.ok(notice.width > feed.width * 0.7, `the notice has ${notice.width} of ${feed.width} px`);
      assert.ok(Math.abs(middle(notice) - middle(feed)) < 8, "the notice is centered");

      const message = await boxOf(page, ".message");
      const bar = await boxOf(page, ".activity-bar");
      assert.ok(Math.abs(bar.left - message.left) <= 1 && bar.right < feed.right - 8, "the bar is as inset as the messages");
      assert.equal(await page.locator(".activity-bar > .face").count(), 1);
      assert.equal(await page.locator(".activity-bar button").count(), 0, "no dead button");

      const panel = await boxOf(page, ".room .composer");
      assert.ok(Math.abs(panel.width - feed.width) <= 1, "the panel has the width of the feed column");
      const parts = await Promise.all([".at-button", ".composer textarea", ".send-button"].map(part => boxOf(page, `.room ${part}`)));
      for (const part of parts) {
        assert.ok(Math.abs(part.bottom - parts[0].bottom) <= 1 && part.height >= 44 && part.width >= 44, JSON.stringify(parts));
      }
      assert.ok(parts[0].right <= parts[1].left && parts[1].right <= parts[2].left, "@, the text, Send");
      assert.ok(panel.height < 70, `no empty row: ${panel.height} px`);
    }, { viewport: { width, height } });
  });
}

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

test("a member has one face and one color in every place, and no two members share them", async () => {
  await withRoom(async ({ page, emit }) => {
    const members = [{ ...agents(1)[0], running: true, profile: { name: "First", face: "owl", look: "rose" } }, ...agents(5).slice(1)];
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
    assert.deepEqual(await facesIn(".activity-bar"), side.slice(0, 1));
    assert.deepEqual(await facesIn(".open-members"), side.slice(0, 3));
    assert.equal(await page.locator(".open-members .more").textContent(), "+2");
  });
});

test("on a touch screen the heads of all messages are equally high, and an acknowledgement is one line", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await waitForSeq(page, 415);
    await lookLoaded(page);
    const heads = await page.locator('.message[data-kind="message"] .by').evaluateAll(nodes => nodes.map(node => node.offsetHeight));
    assert.ok(Math.abs(heads[0] - heads[1]) <= 1 && heads[0] < 30, heads.join());
    assert.ok((await boxOf(page, ".feed button.name")).height >= 44, "the name keeps its target");
    assert.ok((await boxOf(page, '.message[data-kind="working"]')).height < 34);
  }, { viewport: { width: 390, height: 844 }, touch: true });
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

test("the menu opens inside the page, and with a draft the row stays and the hint stands above it", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await waitForSeq(page, 415);
    await lookLoaded(page);
    const button = page.getByRole("button", { name: "Add to the message" });
    const field = page.locator(".room .composer textarea");
    const inside = async () => {
      await button.click();
      const menu = await boxOf(page, ".entry-menu");
      assert.ok(menu.left >= 0 && menu.right <= 390, JSON.stringify(menu));
      await page.keyboard.press("Escape");
    };
    await inside();
    const narrow = await field.boundingBox();
    await field.fill("Hello");
    await page.locator(".send-line", { hasText: "Nobody is asked" }).waitFor();
    const text = await field.boundingBox();
    assert.ok(Math.abs(text.width - narrow.width) <= 1, "the text keeps its width");
    for (const part of [".at-button", ".entry-anchor", ".send-button"]) {
      const box = await page.locator(`.room .composer ${part}`).boundingBox();
      assert.ok(Math.abs(box.y + box.height - text.y - text.height) <= 1, part);
    }
    const line = await page.locator(".send-line").boundingBox();
    assert.ok(line.y + line.height <= text.y && line.height < 24, "one line above the row");
    await inside();
  }, { viewport: { width: 390, height: 844 } });
});

test("the clock of the work bar runs from the time of the server and draws no message again", async () => {
  await withRoom(async ({ page, emit }) => {
    // The clock of this device is an hour behind the server.
    const now = Math.floor(Date.now() / 1000) + 3600;
    const members = [{ ...fixture.members[0], running: true }, fixture.members[1]];
    const ask = message(1, { role: "user", sender_id: "operator", mentions: ["claude-a"], text: "@claude-a go", timestamp: now });
    await emit(snapshotOf([ask], { members }));
    const clock = page.locator(".activity-bar .clock");
    const seconds = async () => (await clock.textContent()).split(":").reduce((sum, part) => sum * 60 + Number(part), 0);
    await clock.waitFor();
    assert.equal(await clock.getAttribute("role"), "timer");
    const first = await seconds();
    assert.ok(first <= 5, `${first} s`);
    await page.evaluate(() => {
      window.changes = 0;
      new MutationObserver(records => { window.changes += records.length; })
        .observe(document.querySelector(".feed"), { subtree: true, childList: true, characterData: true, attributes: true });
    });
    await page.waitForTimeout(2300);
    assert.ok(await seconds() >= first + 2, "it runs, with reduced motion too");
    assert.equal(await page.evaluate(() => window.changes), 0);
    assert.equal(await page.locator(".pulse").evaluate(node => getComputedStyle(node).animationName), "none");
  }, { calm: true });
});

test("the clock learns from a message that arrives live, and never from an old one", async () => {
  const { clockWords, learnClock, secondsSince } = await load("clock.js");
  assert.deepEqual([0, 24, 60, 3599, 3661].map(clockWords), ["00:00", "00:24", "01:00", "59:59", "1:01:01"]);
  learnClock(400, false, 1000);
  assert.equal(secondsSince(990, 1000), 10, "an old message says nothing about the clock");
  learnClock(880, true, 1000);
  assert.equal(secondsSince(870, 1000), 10, "this device is two minutes ahead");
  learnClock(700, true, 1000);
  assert.equal(secondsSince(870, 1000), 10, "a late message changes nothing");
  assert.equal(secondsSince(990, 1000), 0, "never below zero");
});

test("the times follow the setting of the reader, in the feed and in a notice", async () => {
  for (const [locale, words] of [["en-US", /^\d{1,2}:\d\d\s[AP]M$/], ["de-DE", /^\d\d:\d\d$/]]) {
    await withRoom(async ({ page, emit }) => {
      await emit(fixture);
      await waitForSeq(page, 415);
      const times = await page.locator(".feed time").allTextContents();
      assert.equal(times.length, 4);
      for (const time of times) assert.match(time, words, locale);
    }, { locale });
  }
});

test("the message box shows the keyboard focus, and code has a ground of its own", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([message(1, { text: "```\ncode\n```" })]));
    await waitForSeq(page, 1);
    await lookLoaded(page);
    await page.locator(".room .composer textarea").focus();
    assert.equal(await page.locator(".room .composer textarea").evaluate(node => getComputedStyle(node).outlineStyle), "solid");
    const [bubble, pre, code] = await page.evaluate(() => [".message .body", ".message pre", ".message pre code"]
      .map(name => getComputedStyle(document.querySelector(name)).backgroundColor));
    assert.notEqual(pre, bubble);
    assert.equal(code, "rgba(0, 0, 0, 0)", "the text does not cover the ground of the box");
  });
});

// --- The operator's post ---

test("a post names its room, is cleaned, and leaves the box when the room has it", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    await field.fill("@claude-a\u00a0please look\u200d");
    await field.press("Enter");
    await waitForDraft(page, "");
    assert.equal(sends.length, 1);
    assert.equal(sends[0].room, "desk");
    assert.equal(sends[0].text, "@claude-a please look");
    assert.match(sends[0].client_msg_id, /^[0-9a-f]{32}$/);
    assert.deepEqual(Object.keys(sends[0]).sort(), ["client_msg_id", "room", "text"]);
  }, { send: route => route.fulfill({ json: { ok: true } }) });
});

test("a 429 keeps the draft and its client_msg_id, and says when to send again", async () => {
  const send = (route, body, count) => count === 1
    ? route.fulfill({ status: 429, json: { error: "rate_limited", retry_after: 1 } })
    : route.fulfill({ json: { ok: true } });
  await withRoom(async ({ page, emit, sends }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    await field.fill("One too many");
    await field.press("Enter");
    await sendLine(page, /^Too many messages\. Your text is kept\. Send it again after \d\d?:\d\d:\d\d(\s[AP]M)?\.$/).waitFor();
    assert.equal(await draftOf(page), "One too many");
    await field.press("Enter");
    assert.equal(sends.length, 1, "nothing goes out before the time");
    await sendLine(page, "You can send this message again now.").waitFor();
    await field.press("Enter");
    await waitForDraft(page, "");
    assert.equal(sends[1].client_msg_id, sends[0].client_msg_id);
  }, { send });
});

test("a post with no answer is repeated with one client_msg_id, then unconfirmed until it is edited", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    await field.fill("Is anybody there?");
    await field.press("Enter");
    await sendLine(page, /^Not confirmed\./).waitFor({ timeout: 20000 });
    assert.equal(sends.length, 4, "one try and three repeats");
    assert.equal(new Set(sends.map(body => body.client_msg_id)).size, 1);
    assert.equal(await draftOf(page), "Is anybody there?");

    await field.press("Enter");
    await page.waitForFunction(() => document.querySelector(".send-line").textContent.startsWith("The room refused"));
    assert.equal(sends[4].client_msg_id, sends[0].client_msg_id, "the unchanged draft is the same message");
    await field.fill("Is anybody there now?");
    await field.press("Enter");
    await waitForDraft(page, "");
    assert.notEqual(sends[5].client_msg_id, sends[0].client_msg_id, "an edited draft is a new message");
  }, { send: (route, body, count) => count <= 4 ? route.abort()
    : count === 5 ? route.fulfill({ status: 409, json: { error: "other" } }) : route.fulfill({ json: { ok: true } }) });
});

test("a message on the stream answers the post that is still waiting", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    await emit(snapshotOf(span(1, 3)));
    const field = page.locator(".room .composer textarea");
    await field.fill("Hello all");
    await field.press("Enter");
    await sendLine(page, "Sending…").waitFor();
    while (!sends.length) await new Promise(resolve => setTimeout(resolve, 10));
    const stored = message(4, { role: "user", sender_id: "operator", text: "Hello all", client_msg_id: sends[0].client_msg_id });
    await emit(snapshotOf([...span(1, 3), stored]));
    await waitForDraft(page, "");
    // Longer than the wait before the first repeat.
    await new Promise(resolve => setTimeout(resolve, 1500));
    assert.equal(sends.length, 1, "nothing is repeated");
    assert.equal(await page.getByText("Hello all").count(), 1);
  }, { send: route => new Promise(resolve => setTimeout(resolve, 300)).then(() => route.abort()) });
});

test("the menu button appears with its first entry and works by keyboard", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await waitForSeq(page, 415);
    await page.evaluate(async () => {
      const { entries } = await import("/room-feed/turn.js");
      entries.push({ id: "test", label: "Say hello", order: 10, run: context => context.writeDraft(text => `Hello ${text}`) });
    });
    const field = page.locator(".room .composer textarea");
    await field.fill("there");
    const button = page.getByRole("button", { name: "Add to the message" });
    const onEntry = () => page.waitForFunction(() => document.activeElement?.getAttribute("role") === "menuitem");
    await button.click();
    await onEntry();
    await page.keyboard.press("Escape");
    await page.locator(".entry-menu").waitFor({ state: "detached" });
    assert.equal(await field.evaluate(node => node === document.activeElement), true);
    assert.equal(await page.locator("#session-rail").isVisible(), true, "Escape closes only the menu");
    await button.click();
    await onEntry();
    await page.keyboard.press("Enter");
    await waitForDraft(page, "Hello there");
  });
});

// --- The row in the chat list ---

test("the row counts what this device has not shown, and opening the room ends the count", async () => {
  let last = 10;
  const summary = () => ({ room_generation: fixture.room_generation, last_seq: last, member_count: 2, paused: false, muted: false });
  await withRoom(async ({ page, emit }) => {
    const row = page.locator('#session-list [data-session="desk"]');
    await row.getByText("Connected").waitFor();
    assert.match(await row.textContent(), /Desk.*1 person · 2 agents/);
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
