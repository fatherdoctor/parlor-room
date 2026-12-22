// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The delivery chip under the operator's messages. The base is tests/fixtures/room_snapshot.json; every other message
// and record is invented, and no request leaves the test.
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
const load = () => import(pathToFileURL(path.join(web, "room-feed/chip.js")).href);

const EARLIEST = 1797728400;
const record = (word, extra = {}) => ({
  word, reason: null, earliest: null, reply_seq: null, outcome: null, image: null, ...extra,
});
const idOf = seq => `aa${String(seq).padStart(30, "0")}`;
const ask = (seq, mentions = ["claude-a"]) => ({
  id: idOf(seq), seq, kind: "message", role: "user", text: `Question ${seq}`, timestamp: 1797724800 + seq,
  sender_id: "operator", mentions, standing: "local",
});
const answer = seq => ({
  id: idOf(seq), seq, kind: "message", role: "assistant", text: `Answer ${seq}\nwith\nfour\nlines`,
  timestamp: 1797724800 + seq, sender_id: "claude-a", mentions: [],
});
const third = { ...fixture.members[1], id: "agy-c", handle: "agy-c", label: "Third", muted: false, running: false };
const roster = [...fixture.members, third];
const snapshotOf = (messages, receipts, extra = {}) => ({
  ...fixture, earlier: null, images: {}, members: roster, messages,
  receipts: Object.fromEntries(Object.entries(receipts).map(([seq, value]) => [idOf(seq), value])), ...extra,
});

// Every word of section 6.4: the record, `data-word` and the text.
const CASES = [
  [record("muted"), "muted", "Muted"],
  [record("replied", { reply_seq: 90 }), "replied", "Replied"],
  [record("replied", { reply_seq: 90, outcome: "uncertain" }), "replied_not_confirmed", "Replied, outcome not confirmed"],
  [record("declined"), "declined", "Declined"],
  [record("failed"), "failed", "Failed"],
  [record("failed", { outcome: "uncertain" }), "failed_not_confirmed", "Failed, outcome not confirmed"],
  [record("timeout"), "timeout", "Timed out"],
  [record("timeout", { outcome: "uncertain" }), "timeout_not_confirmed", "Timed out, outcome not confirmed"],
  [record("stopped"), "stopped", "Stopped"],
  [record("working", { reply_seq: 90 }), "working", "Working"],
  [record("no_response", { reply_seq: 90 }), "no_final_reply", "No final reply"],
  [record("read"), "read", "Read"],
  [record("delivered"), "delivered", "Delivered"],
  [record("no_response"), "no_response", "No response"],
  [record("not_confirmed"), "not_confirmed", "Not confirmed"],
  [record("woken"), "woken", "Woken"],
  [record("offline"), "offline", "Offline"],
  [record("left_to_mailbox"), "left_to_mailbox", "Left to the mailbox"],
  [record("waiting"), "waiting", "Waiting"],
  [record("waiting", { reason: "busy" }), "waiting", "Waiting: busy"],
  [record("waiting", { reason: "reply_limit" }), "waiting", "Waiting: reply limit"],
  [record("waiting", { reason: "floor" }), "waiting", "Waiting: floor"],
  [record("waiting", { reason: "window" }), "waiting", "Waiting: window"],
  [record("waiting", { reason: "off" }), "waiting", "Waiting: off"],
];

async function withRoom(run, options = { viewport: { width: 1280, height: 720 } }) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage(options);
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
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      return pathname === "/api/sessions"
        ? route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk] } }) : serveApp(route, pathname);
    });
    await page.goto(`${origin}/`);
    await page.waitForFunction(() => window.testStream);
    const emit = async data => {
      await page.evaluate(value => window.testStream.dispatchEvent(
        new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
      await page.locator(`.feed [data-seq="${data.messages.at(-1).seq}"]`).waitFor({ state: "attached" });
    };
    await run({ page, emit });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

const chipOf = (page, seq) => page.locator(`.message[data-seq="${seq}"] ul.receipts`);
const toggleOf = chip => chip.getByRole("button", { name: "Delivery details" });
// What a screen reader gets: the text without the parts that are hidden from it.
const spoken = chip => chip.locator(".receipt").evaluateAll(rows => rows.map(row => {
  const copy = row.cloneNode(true);
  for (const hidden of copy.querySelectorAll('[aria-hidden="true"]')) hidden.remove();
  return copy.textContent.replace(/\s+/g, " ").trim();
}));

// --- The words, without a browser ---

for (const [value, word, text] of CASES) {
  test(`the word "${text}"`, async () => {
    const { receiptWord } = await load();
    const found = receiptWord(value);
    assert.deepEqual([found.word, found.text], [word, text]);
    assert.ok(found.sign, "a sign stands beside the word");
  });
}

test("a word or a reason that the page does not know is never shown as another one", async () => {
  const { receiptWord } = await load();
  assert.equal(receiptWord(record("bogus")).text, "Unknown");
  assert.equal(receiptWord(record("constructor")).text, "Unknown");
  assert.equal(receiptWord(record("waiting", { reason: "constructor" })).text, "Waiting");
  assert.equal(receiptWord(record("read", { reason: "busy" })).text, "Read", "only a wait has a reason");
});

test("a message shows its named members, or a short summary when it names nobody", async () => {
  const { receiptRows } = await load();
  const receipts = { "agy-c": record("waiting"), "planner-b": record("read"), "claude-a": record("delivered") };
  const named = receiptRows(ask(1, ["agy-c", "claude-a"]), receipts, roster);
  assert.deepEqual(named.shown.map(row => row.member.id), ["claude-a", "agy-c"], "roster order");
  assert.deepEqual(named.rows.map(row => row.member.id), ["claude-a", "planner-b", "agy-c"]);
  assert.equal(named.summary, null);

  const summary = value => receiptRows(ask(1, []), value, roster).summary;
  assert.deepEqual([summary(receipts).word, summary(receipts).text], ["delivered", "Delivered to 2 of 3"]);
  const none = summary({ "claude-a": record("offline"), "planner-b": record("offline") });
  assert.deepEqual([none.word, none.text], ["offline", "Delivered to 0 of 2"]);
  const mixed = summary({ "claude-a": record("offline"), "planner-b": record("stopped") });
  assert.deepEqual([mixed.word, mixed.text], ["waiting", "Delivered to 0 of 2"]);

  const direct = receiptRows(ask(1, []), { "claude-a": record("replied", { reply_seq: 2 }) }, [roster[0]]);
  assert.deepEqual([direct.summary, direct.shown.map(row => row.text)], [null, ["Replied"]]);
  const gone = receiptRows(ask(1, ["left-d"]), { "left-d": record("read") }, roster);
  assert.deepEqual(gone.shown.map(row => row.member.id), ["left-d"]);
  assert.deepEqual(receiptRows(ask(1), undefined, roster).rows, []);
});

test("the chip names a member as the feed does, without importing the feed", async () => {
  const { receiptName } = await load();
  const { memberName } = await import(pathToFileURL(path.join(web, "room-feed/members.js")).href);
  const full = { id: "left-d", handle: "left", label: "Fourth", profile: { name: "Dora" } };
  for (const [member, name] of [
    [full, "Dora"], [{ ...full, profile: { name: " " } }, "Fourth"], [{ ...full, profile: null, label: 7 }, "left"],
    [{ ...full, profile: undefined, label: "", handle: null }, "left-d"], [{ id: "left-d" }, "left-d"],
  ]) assert.deepEqual([receiptName(member), memberName(member)], [name, name]);
  // feed.js imports the chip, so an import back would be a circle (tests/test_store.js).
  assert.doesNotMatch(fs.readFileSync(path.join(web, "room-feed/chip.js"), "utf8"), /from "\.\/feed\.js"/);
});

test("the style file holds layout and the page's color tokens only", () => {
  const styles = fs.readFileSync(path.join(web, "room-feed/chip.css"), "utf8");
  assert.doesNotMatch(styles, /#[0-9a-f]{3,8}\b|\b(rgb|hsl)a?\(|font|shadow|radius|data-look/i);
  for (const [, value] of styles.matchAll(/(?:color|background|border)[a-z-]*:\s*([^;]+);/g)) assert.match(value, /^var\(--[a-z-]+\)$/);
});

// --- In the page ---

test("each word is in the visible and the accessible text", async () => {
  await withRoom(async ({ page, emit }) => {
    const receipts = Object.fromEntries(CASES.map(([value], index) => [index + 1, { "claude-a": value }]));
    await emit(snapshotOf(CASES.map((_, index) => ask(index + 1)), receipts));
    for (const [index, [, word, text]] of CASES.entries()) {
      const chip = chipOf(page, index + 1);
      assert.deepEqual(await spoken(chip), [`Reviewer ${text}`]);
      assert.equal(await chip.locator(".receipt").getAttribute("data-word"), word);
      assert.equal(await chip.locator(".word").innerText(), text);
      assert.equal(await chip.locator(".receipt > .sign").getAttribute("aria-hidden"), "true");
    }
  });
});

test("the fixture's receipt: the word, and the image line in the list", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    const chip = chipOf(page, 412);
    assert.deepEqual(await spoken(chip), ["Reviewer Replied, outcome not confirmed"]);
    assert.equal(await toggleOf(chip).getAttribute("aria-expanded"), "false");
    await toggleOf(chip).click();
    await chip.locator(".receipt-detail").waitFor();
    assert.equal(await toggleOf(chip).getAttribute("aria-expanded"), "true");
    assert.deepEqual(await spoken(chip), ["Reviewer @claude-a Replied, outcome not confirmed Image fetched"]);
    assert.equal(await page.locator("ul.receipts").count(), 1, "only the operator's message has a chip");
  });
});

test("the list has every member, with the reason and the time of a wait; a new snapshot leaves it open", async () => {
  await withRoom(async ({ page, emit }) => {
    const receipts = {
      "claude-a": record("read", { image: "not_fetched" }), "planner-b": record("muted"),
      "agy-c": record("waiting", { reason: "busy", earliest: EARLIEST - 0.5 }),
    };
    await emit(snapshotOf([ask(1, ["agy-c"]), ask(2, [])], { 1: receipts, 2: receipts }));
    const chip = chipOf(page, 1);
    assert.deepEqual(await spoken(chip), ["Third Waiting: busy"]);
    assert.deepEqual(await spoken(chipOf(page, 2)), ["Delivered to 1 of 3"]);

    await toggleOf(chip).focus();
    await page.keyboard.press("Enter");
    await chip.locator("time").waitFor();
    const time = await page.evaluate(stamp => new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" })
      .format(new Date(stamp * 1000)).replace(/\s+/g, " "), EARLIEST);
    assert.deepEqual(await spoken(chip), [
      "Reviewer @claude-a Read Image not fetched", "Planner @planner-b Muted",
      `Third @agy-c Waiting: busy The member is busy with something else. Earliest time: ${time}`,
    ]);
    assert.equal(await chip.locator("time").getAttribute("datetime"), new Date(EARLIEST * 1000).toISOString());

    await emit(snapshotOf([ask(1, ["agy-c"]), ask(2, []), answer(3)],
      { 1: { ...receipts, "agy-c": record("woken") }, 2: receipts }));
    assert.equal((await spoken(chip))[2], "Third @agy-c Woken");
    assert.equal(await toggleOf(chip).evaluate(node => node === document.activeElement), true, "the focus stays");
    await page.keyboard.press("Enter");
    await chip.locator(".receipt").nth(1).waitFor({ state: "detached" });
    assert.deepEqual(await spoken(chip), ["Third Woken"]);
  });
});

test("the word links to the reply, and to the acknowledgement; a word without one is plain text", async () => {
  await withRoom(async ({ page, emit }) => {
    const ack = { ...answer(4), kind: "working", for_seq: 2, text: "On it." };
    const more = Array.from({ length: 40 }, (_, index) => answer(index + 5));
    await emit(snapshotOf([ask(1), ask(2), ask(3), ack, ...more], {
      1: { "claude-a": record("replied", { reply_seq: 30 }) },
      2: { "claude-a": record("working", { reply_seq: 4 }) },
      3: { "claude-a": record("read") },
    }));
    assert.equal(await chipOf(page, 3).locator(".word button").count(), 0);
    assert.equal(await chipOf(page, 2).getByRole("button", { name: "Working" }).getAttribute("title"), "Show the acknowledgement");
    await chipOf(page, 1).getByRole("button", { name: "Replied" }).click();
    await page.waitForFunction(() => {
      const view = document.querySelector(".feed").getBoundingClientRect();
      const row = document.querySelector('.feed [data-seq="30"]').getBoundingClientRect();
      return row.top >= view.top && row.bottom <= view.bottom;
    });
  });
});

test("the strip of a whole-room turn stands in place of the chips, and the list still opens", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([ask(1)], { 1: { "claude-a": record("read") } }));
    const chip = chipOf(page, 1);
    assert.equal(await chip.locator(".receipt").isVisible(), true);
    await page.locator('.message[data-seq="1"] .body').evaluate(body => {
      const strip = document.createElement("ol");
      strip.className = "turn";
      body.prepend(strip);
    });
    assert.equal(await chip.locator(".receipt").isVisible(), false);
    await toggleOf(chip).click();
    await chip.locator(".receipt").waitFor({ state: "visible" });
  });
});

test("on a phone the chip stays inside the page and its buttons are large enough", async () => {
  await withRoom(async ({ page, emit }) => {
    const long = { ...roster[0], profile: { name: "A-very-long-chat-name-without-any-space-in-it", look: "teal" } };
    await emit(snapshotOf([ask(1), answer(2)], {
      1: { "claude-a": record("replied", { reply_seq: 2, outcome: "uncertain", image: "fetched" }), "planner-b": record("muted") },
    }, { members: [long, ...roster.slice(1)] }));
    const chip = chipOf(page, 1);
    const check = async () => {
      for (const box of await chip.locator("button").evaluateAll(nodes => nodes.map(node => {
        const { width, height, right } = node.getBoundingClientRect();
        return { width, height, right };
      }))) assert.ok(box.width >= 44 && box.height >= 44 && box.right <= 360, JSON.stringify(box));
      const feed = await page.locator(".feed").evaluate(node => [node.scrollWidth, node.clientWidth]);
      assert.ok(feed[0] <= feed[1], "the feed does not scroll sideways");
    };
    await check();
    await toggleOf(chip).click();
    await chip.locator(".receipt-detail").waitFor();
    await check();
  }, { viewport: { width: 360, height: 740 }, hasTouch: true, isMobile: true });
});
