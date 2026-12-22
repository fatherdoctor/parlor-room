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

async function withRoom(run, { sessions = [desk], viewport = { width: 1280, height: 720 }, send, history, summary, hash = "" } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport });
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
    await page.goto(`${origin}/${hash}`);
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
  const { cleanText } = await load("index.js");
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

test("the view has its fixed parts while the five components draw nothing", async () => {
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
    assert.equal(await page.locator(".room-head .count").textContent(), "2 members");
    assert.equal(await page.locator(".connection").textContent(), "");
    assert.equal(await page.locator(".entry-anchor, .receipts, figure, ol.turn, .picker").count(), 0);

    const own = page.locator('.message[data-seq="412"]');
    assert.equal(await own.getAttribute("data-role"), "operator");
    assert.equal(await own.getAttribute("data-kind"), "message");
    assert.equal(await own.getAttribute("data-short"), null, "it has an image");
    assert.equal(await own.locator(".mention").textContent(), "@claude-a");
    assert.equal(await own.locator(".provider").textContent(), "Operator");

    const reply = page.locator('.message[data-seq="414"]');
    assert.equal(await reply.getAttribute("data-role"), "agent");
    assert.equal(await reply.getAttribute("data-color"), "teal");
    assert.equal(await reply.locator("button.name").textContent(), "Reviewer");
    assert.equal(await reply.locator(".handle").textContent(), "@claude-a");
    assert.equal(await reply.locator(".provider").textContent(), "claude agent");
    const face = reply.locator(".face");
    assert.equal(await face.evaluate(node => node.outerHTML), '<span class="face" data-face="blank" aria-hidden="true"></span>');
    const link = reply.locator(".reference a");
    assert.equal(await link.textContent(), "Mail thread");
    assert.equal(await link.getAttribute("href"), "https://mail.example.org/threads/t-4821a");
    assert.equal(await link.getAttribute("rel"), "noopener noreferrer");

    assert.equal(await page.locator('.message[data-seq="415"]').getAttribute("data-kind"), "notice");
    assert.equal(await page.locator('.message[data-seq="415"] .face').count(), 0);
    assert.match(await page.locator(".activity-bar").textContent(), /Planner is working/);

    const runner = page.locator(".room-side .member").nth(1);
    assert.equal(await runner.getAttribute("data-working"), "true");
    assert.equal(await runner.getAttribute("data-muted"), "true");
    assert.deepEqual(await runner.locator(".word").allTextContents(), ["Muted", "Working"]);
  });
});

test("an acknowledgement is drawn once and small, under the message it answers", async () => {
  await withRoom(async ({ page, emit }) => {
    const ack = message(3, { kind: "working", text: "On it.", for_seq: 1 });
    await emit(snapshotOf([message(1, { role: "user", sender_id: "operator" }), message(2), ack]));
    await waitForSeq(page, 3);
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

test("on a phone the text keeps its width, and Members opens the list", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await waitForSeq(page, 415);
    const sizes = await page.locator(".room .composer").evaluate(form => ({
      inner: form.clientWidth, text: form.querySelector("textarea").getBoundingClientRect(),
      row: form.querySelector(".composer-actions").getBoundingClientRect(), page: document.documentElement.scrollWidth,
    }));
    assert.ok(sizes.text.width >= sizes.inner * 0.75, `the text has ${sizes.text.width} of ${sizes.inner} px`);
    assert.ok(sizes.row.top >= sizes.text.bottom, "the controls are below the text");
    assert.ok(sizes.page <= 360, "the page does not scroll sideways");
    assert.equal(await page.locator(".room-side").isVisible(), false);
    assert.equal(await page.locator("#open-sessions").isVisible(), true);
    assert.equal(await page.locator("#open-menu").isVisible(), true);
    await page.locator(".open-members").click();
    assert.equal(await page.locator(".room-dialog .member").count(), 2);
  }, { viewport: { width: 360, height: 740 } });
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
    await sendLine(page, /^Too many messages\. Your text is kept\. Send it again after \d\d:\d\d:\d\d\.$/).waitFor();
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
    assert.match(await row.textContent(), /Desk.*2 members/);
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
