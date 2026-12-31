// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The mention picker, the line that says what a message will do, and what a held Enter does. The snapshot is
// tests/fixtures/room_snapshot.json with invented changes, and no request leaves the test.
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const root = path.join(__dirname, "..");
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const picker = () => import(pathToFileURL(path.join(web, "room-feed/mention-picker.js")).href);
const asks = () => import(pathToFileURL(path.join(web, "room-feed/asks.js")).href);

const [claude, planner] = fixture.members;
const agy = { ...claude, id: "agy-c", handle: "agy-c", label: "Agy desk", provider: "gemini", profile: null };
const free = { ...planner, muted: false, running: false };
const three = { ...fixture, members: [claude, free, agy], mute: { active: [] } };
const withMember = (id, extra) => ({
  ...three, members: three.members.map(member => member.id === id ? { ...member, ...extra } : member),
});
const turn = { turn_id: "0d4e6f8a1b2c4d3e9f7a5b6c8d0e1f2a", seq: 412, state: "running", reason: null, steps: [
  { member: "claude-a", state: "replied", reply_seq: 414 }, { member: "planner-b", state: "asking", wait_until: 1797725120 },
  { member: "agy-c", state: "next" }] };

async function withRoom(run, { snapshot = three, context = { viewport: { width: 1280, height: 720 } } } = {}) {
  const { chromium } = require("playwright");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await (await browser.newContext(context)).newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          window.testStream = this;
        }

        close() {}
      };
    });
    const sends = [];
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk] } });
      if (url.pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, last_seq: 0, member_count: 3,
          paused: false, muted: false } });
      }
      if (url.pathname === "/api/room/send") {
        sends.push(route.request().postDataJSON());
        return route.fulfill({ json: { ok: true } });
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(origin);
    await page.waitForFunction(() => window.testStream);
    await page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), snapshot);
    await page.locator('.feed [data-seq="415"]').waitFor({ state: "attached" });
    await run({
      page, sends, field: page.locator(".room .composer textarea"), rows: page.locator(".picker [role=option]"),
      open: () => page.locator(".picker").waitFor(),
      closed: () => page.locator(".picker").waitFor({ state: "detached" }),
      line: text => page.waitForFunction(value => document.querySelector(".send-line").textContent === value, text),
      draft: text => page.waitForFunction(value => document.querySelector(".room .composer textarea").value === value, text),
      marked: () => page.locator('.picker [aria-selected="true"] .handle').allTextContents(),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

// --- Without a browser ---

test("the picker finds a handle with a hyphen, a label and a chat name, and leaves out who is offline", async () => {
  const { choicesFor, mentionAt } = await picker();
  const found = (text, snapshot = three, caret = text.length) => choicesFor(mentionAt(text, caret), snapshot).map(row => row.handle);
  assert.deepEqual(found("@"), ["claude-a", "planner-b", "agy-c", "everyone"]);
  assert.deepEqual(found("Ask @planner-"), ["planner-b"]);
  assert.deepEqual(found("@rev"), ["claude-a"], "the chat name");
  assert.deepEqual(found("@desk"), ["claude-a", "agy-c"], "a word of the label");
  assert.deepEqual(found("@al"), ["everyone"], "the other word for the same row");
  assert.deepEqual(found("@a"), ["agy-c", "claude-a", "everyone"], "a member that starts with the letters comes before Everyone");
  assert.deepEqual(found("@", withMember("agy-c", { state: "offline" })), ["claude-a", "planner-b", "everyone"]);
  assert.deepEqual(found("@", { ...three, room: { ...three.room, form: "direct" } }), [], "a direct room has no picker");
  for (const text of ["mail@", "\\@", "@@", "@ ", "@claude-a", "@everyone", "@all", "@nobody", ""]) {
    assert.deepEqual(found(text), [], JSON.stringify(text));
  }
  assert.deepEqual(found("@claude-a", three, 4), [], "a caret inside a complete handle asks for nothing");
  const near = { ...three, members: [{ ...agy, id: "agy-c1", handle: "agy-c1" }, agy] };
  assert.deepEqual(found("@agy-c", near), ["agy-c1", "agy-c"], "a longer handle can still follow");
});

test("the picker offers the local member and not the one of the other site with the same handle", async () => {
  const { choicesFor, mentionAt } = await picker();
  const local = { ...agy, id: "rivet", handle: "rivet", label: "Rivet", site: "local" };
  const outside = { ...local, id: "out.3b7a0e94d1c5", site: "outside" };
  const ids = (text, members) => choicesFor(mentionAt(text, text.length), { ...three, members })
    .map(({ handle, member }) => [handle, member?.id]);
  for (const members of [[local, outside], [outside, local]]) {
    assert.deepEqual(ids("@rive", members), [["rivet", "rivet"]]);
    assert.deepEqual(ids("@", members), [["rivet", "rivet"], ["everyone", undefined]]);
  }
  assert.deepEqual(ids("@rive", [outside]), [], "nobody here has the handle");
});

test("the picker finds a member by the formal name of the chat list", async () => {
  const { choicesFor, mentionAt } = await picker();
  const named = withMember("claude-a", { list_name: "Review desk" });
  const found = text => choicesFor(mentionAt(text, text.length), named).map(row => row.handle);
  assert.deepEqual(found("@review"), ["claude-a"], "a word of the formal name");
  assert.deepEqual(found("@formal"), [], "a word no name has");
});

test("recent calls and side menu order rank the matching members", async () => {
  const { choicesFor, mentionAt } = await picker();
  const members = ["rivet", "moss", "kite", "scout", "pebble", "juniper"].map(handle => ({
    id: handle, handle, label: ["moss", "kite"].includes(handle) ? `${handle} Scout` : handle,
    session: handle === "kite" ? "kite-chat" : null, state: handle === "juniper" ? "offline" : "ready",
  }));
  const sessions = [
    { id: "kite-chat", kind: "session" },
    { id: "scout-room", kind: "room", form: "direct", members: [{ id: "scout" }] },
    { id: "rivet-room", kind: "room", form: "direct", members: [{ id: "rivet" }] },
  ];
  const called = ["juniper", "missing", "moss", "pebble", "rivet"];
  for (const [query, recent, expected] of [
    ["@", undefined, ["kite", "scout", "rivet", "moss", "pebble", "everyone"]],
    ["@", called, ["moss", "pebble", "rivet", "kite", "scout", "everyone"]],
    ["@sc", called, ["scout", "moss", "kite"]],
  ]) {
    const snapshot = { ...three, members, ...(recent && { called: recent }) };
    assert.deepEqual(choicesFor(mentionAt(query, query.length), snapshot, sessions).map(row => row.handle), expected);
  }
});

// The blocks of a text are the server's own (room/mentions.py): the paragraphs, headings and list items without a
// quoted line, a line inside fenced code and a code span, each with the place where it begins. The picker asks
// `proseAt` about the place of an "@" before it offers a choice; `askedBy` reads the same blocks for the line that says
// whom a text asks.
test("a place in a quote, in code or in a span is not prose, and a word in code asks nobody", async () => {
  const { askedBy, proseAt } = await asks();
  // [the text, the place of its "@", whether a mention can stand there, and why]
  const places = [
    ["look at @plan", 8, true],
    ["> look at @plan", 10, false, "a quoted line"],
    ["```\nlook at @plan\n```", 12, false, "a line inside fenced code"],
    ["`look at @plan`", 9, false, "inside a code span"],
    ["``look at @plan``", 10, false, "a span of two backticks"],
    ["``look at @plan` x", 10, false, "a span closed by a shorter run"],
    ["a `look at @plan", 11, true, "backticks that nothing closes"],
    ["a `b\nlook at @plan` c", 13, false, "a span that ends with its block"],
    ["\\`look at @plan`", 10, true, "an escaped backtick opens no span"],
    ["- > see @plan", 8, false, "a list item that quotes"],
    ["look\n> quoted @plan", 14, false, "a quoted line after a prose line"],
    ["> look at @plan\n\nask @planner-b", 10, false, "a quoted line before a prose block"],
    ["```\nlook at @plan\n```\n\nask @planner-b", 12, false, "fenced code before a prose block"],
    ["# Head\n\nfirst\nsecond @plan", 21, true, "a paragraph after a heading"],
    ["look at @plan\nsecond line", 8, true, "a place in the first line of a paragraph"],
    ["# Head\n\n- see @plan", 14, true, "a list item after a heading"],
    ["look\n- see @plan", 11, true, "a list item after a line"],
    ["look at @plan\n- see", 8, true, "a paragraph before a list item"],
    ["- see\n\nlook at @plan", 15, true, "a paragraph after a list item"],
    ["# Head\r\n\r\nlook at @plan", 18, true, "the same text written with \r\n"],
    ["# Head\r\n\r\n@", 10, true, "a bare mention after \r\n"],
    ["a\r\nb\r\nc\r\n` @` y", 11, false, "a code span after \r\n lines"],
    ["", 0, false, "an empty text"],
  ];
  for (const [text, at, prose, why] of places) {
    assert.equal(proseAt(text, at), prose, why ?? JSON.stringify(text));
  }
  // The same blocks say whom a text asks: a handle in a quote or in a code span names nobody.
  const named = text => askedBy(text, [claude]).named.map(member => member.handle);
  assert.deepEqual(named("a `@claude-a` b"), [], "a handle in a code span");
  assert.deepEqual(named("a @claude-a` b"), ["claude-a"], "the same text without the span");
  assert.deepEqual(named("> a @claude-a` b"), [], "a handle in a quoted line");
});

// --- In the page ---

test("the keyboard chooses a member, and only the next Enter sends", async () => {
  await withRoom(async ({ page, sends, field, rows, open, closed, line, draft, marked }) => {
    await field.focus();
    await page.keyboard.type("Hello @");
    await open();
    assert.equal(await page.locator(".picker").getAttribute("role"), "listbox");
    assert.deepEqual(await rows.locator(".name").allTextContents(), ["Reviewer", "Planner", "Agy desk", "Everyone"]);
    assert.deepEqual(await rows.locator(".handle").allTextContents(), ["@claude-a", "@planner-b", "@agy-c", "@everyone"]);
    assert.deepEqual(await marked(), ["@claude-a"]);
    await page.keyboard.press("ArrowUp");
    assert.deepEqual(await marked(), ["@everyone"], "the list goes round");
    await page.keyboard.press("ArrowDown");
    assert.deepEqual(await marked(), ["@claude-a"]);
    assert.equal(await field.evaluate(node => document.getElementById(node.getAttribute("aria-activedescendant"))
      .querySelector(".handle").textContent), "@claude-a", "a screen reader hears the marked row");
    await page.keyboard.press("Enter");
    await draft("Hello @claude-a ");
    await closed();
    assert.equal(sends.length, 0, "the first Enter chose");
    assert.equal(await field.getAttribute("aria-activedescendant"), null);
    await page.keyboard.type("go");
    await page.keyboard.press("Enter");
    await draft("");
    assert.equal(sends.length, 1);
    assert.equal(sends[0].text, "Hello @claude-a go");
  });
});

test("a held Enter presses once: the choice in the list takes the first press, and the repeats send nothing", async () => {
  await withRoom(async ({ page, sends, field, open, closed, draft }) => {
    await field.focus();
    await page.keyboard.type("Hello @");
    await open();
    await page.keyboard.down("Enter");
    await draft("Hello @claude-a ");
    await closed();
    assert.equal(sends.length, 0, "the first press chose the member");
    // The key is still down. Each repeat of the hold waits for a fresh press: none of them sends, and the text stays.
    for (let count = 0; count < 3; count += 1) await page.keyboard.down("Enter");
    await draft("Hello @claude-a ");
    // A request that a repeat started would be here before the next press.
    await page.waitForTimeout(200);
    assert.deepEqual(sends, [], "the hold sends nothing");
    await page.keyboard.up("Enter");
    // A fresh press after the key is free sends the text once.
    await field.focus();
    await page.keyboard.press("Enter");
    await draft("");
    for (let round = 0; !sends.length && round < 200; round += 1) await page.waitForTimeout(5);
    assert.equal(sends.length, 1, "the fresh press sends the text once");
    assert.equal(sends[0].text, "Hello @claude-a");
  });
});

test("a row shows both names when the chat name and the formal name differ", async () => {
  await withRoom(async ({ page, field, rows, open }) => {
    await field.focus();
    await page.keyboard.type("@");
    await open();
    assert.equal(await rows.first().locator(".name").textContent(), "Reviewer", "the chat name on the first line");
    assert.equal(await rows.first().locator(".provider").textContent(), "Formal desk", "the formal name on the second");
    assert.equal(await rows.nth(1).locator(".provider").textContent(), "Agent", "the kind word when they agree");
  }, { snapshot: withMember("claude-a", { list_name: "Formal desk" }) });
});

test("the open picker keeps its order while a message arrives", async () => {
  await withRoom(async ({ page, sends, field, rows, open, draft, marked }) => {
    await field.focus();
    await page.keyboard.type("@");
    await open();
    const handles = () => rows.locator(".handle").allTextContents();
    const before = await handles();
    await page.evaluate(snapshot => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(snapshot) })), {
      ...three, called: ["planner-b", "agy-c"], messages: [...three.messages,
        { seq: 416, id: "new-message", kind: "message", role: "user", text: "@planner-b", mentions: ["planner-b"] }],
    });
    await page.locator('.feed [data-seq="416"]').waitFor({ state: "attached" });
    assert.deepEqual(await handles(), before);
    await page.keyboard.press("Tab");
    await draft("@agy-c ");
    assert.equal(sends.length, 0);
    assert.equal(await field.evaluate(node => node === document.activeElement), true, "Tab stays in the text");
    await page.keyboard.type("@");
    await open();
    assert.deepEqual(await marked(), ["@planner-b"]);
    await rows.last().click();
    await draft("@agy-c @everyone ");
    assert.equal(sends.length, 0);
  }, { snapshot: { ...three, called: ["agy-c"] } });
});

test("a whole handle typed by hand needs no choice", async () => {
  await withRoom(async ({ page, sends, field, open, closed, draft }) => {
    await field.focus();
    await page.keyboard.type("@planner-");
    await open();
    await page.keyboard.type("b");
    await closed();
    await page.keyboard.press("Enter");
    await draft("");
    assert.equal(sends[0].text, "@planner-b");
  });
});

test("Escape closes only the picker, until the next mention", async () => {
  await withRoom(async ({ page, field, open, closed }) => {
    await field.focus();
    await page.keyboard.type("@c");
    await open();
    await page.keyboard.press("Escape");
    await closed();
    assert.equal(await page.locator("#session-rail").isVisible(), true, "the chat list stays");
    await page.keyboard.type("l");
    assert.equal(await page.locator(".picker").count(), 0);
    await page.keyboard.type(" @");
    await open();
    await field.evaluate(node => node.blur());
    await closed();
  });
});

test("an edited handle is plain text again", async () => {
  await withRoom(async ({ page, field, closed, line, draft }) => {
    await field.fill("@claude-a look");
    await field.evaluate(node => node.setSelectionRange(9, 9));
    await page.keyboard.type("x");
    await draft("@claude-ax look");
    await page.keyboard.press("Backspace");
    await closed();
  });
});

test("a choice replaces the whole word at the caret and nothing around it", async () => {
  await withRoom(async ({ page, field, open, draft }) => {
    await field.fill("(@plan) and more");
    await field.evaluate(node => node.setSelectionRange(4, 4));
    await open();
    await page.keyboard.press("Enter");
    await draft("(@planner-b) and more");
    assert.equal(await field.evaluate(node => node.selectionStart), "(@planner-b".length);
    await field.fill("@plan please");
    await field.evaluate(node => node.setSelectionRange(5, 5));
    await open();
    await page.keyboard.press("Enter");
    await draft("@planner-b please");
    assert.equal(await field.evaluate(node => node.selectionStart), "@planner-b ".length);
  });
});

test("a row says busy and muted with a word and an attribute, and shows the face of the room", async () => {
  await withRoom(async ({ page, field, rows, open }) => {
    await field.focus();
    await page.keyboard.type("@");
    await open();
    const row = rows.nth(1);
    assert.equal(await row.locator(".face").getAttribute("data-busy"), "true");
    assert.equal(await row.locator(".face").getAttribute("data-away"), "true");
    assert.equal(await row.locator(".name").textContent(), "Planner, muted, busy");
    assert.equal(await rows.first().locator(".name").textContent(), "Reviewer", "no word for a member that is just there");
    assert.equal(await rows.first().getAttribute("data-color"), "teal");
    const faces = page.locator(".room-side .member[data-color] .face");
    assert.equal(await row.locator(".face").getAttribute("data-face"), await faces.nth(1).getAttribute("data-face"));
    // Everyone has no member, so its face is the group sign of the look.
    assert.equal(await rows.last().locator(".name").textContent(), "Everyone", "the sign adds no spoken word");
    assert.equal(await rows.last().locator(".face").getAttribute("aria-hidden"), "true");
    assert.equal(await rows.last().locator(".face").getAttribute("data-face"), "group");
    assert.match(await rows.last().locator(".face").evaluate(node => getComputedStyle(node).backgroundImage),
      /^linear-gradient/, "the look draws the sign");
    assert.equal(await rows.last().locator(".face").getAttribute("data-color"), null);
    assert.equal(await rows.last().locator(".face").getAttribute("data-busy"), null);
  }, { snapshot: { ...fixture, mute: { members: ["planner-b"] }, members: [claude, { ...planner, muted: false, running: true }] } });
});

test("on a phone a tap chooses, the text keeps its place and width, and each row is a full target", async () => {
  const many = Array.from({ length: 5 }, (_, index) => ({ ...agy, id: `helper-${index}`, handle: `helper-${index}`,
    label: "A helper with a label that is much too long for one line of a phone" }));
  await withRoom(async ({ page, field, rows, open, closed, line, draft }) => {
    await field.tap();
    await page.keyboard.type("x ");
    const boxes = () => page.evaluate(() => Object.fromEntries([".room .composer textarea", ".room .feed", ".room .composer"]
      .map(name => {
        const { top, bottom, width, height } = document.querySelector(name).getBoundingClientRect();
        return [name, { top, bottom, width, height }];
      })));
    const before = await boxes();
    await page.keyboard.type("@");
    await open();
    const after = await boxes();
    assert.deepEqual(after[".room .composer textarea"], before[".room .composer textarea"], "the text does not move");
    assert.deepEqual(after[".room .feed"], before[".room .feed"], "the feed does not move");
    const text = after[".room .composer textarea"];
    const inner = await page.locator(".room .composer").evaluate(node => node.clientWidth);
    assert.ok(text.width >= inner * 0.4, `the text has ${text.width} of ${inner} px`);
    const list = await page.locator(".picker").boundingBox();
    assert.ok(list.y >= 0 && list.x >= 0 && list.x + list.width <= 360, "the list is on the page");
    assert.ok(list.y + list.height <= after[".room .composer"].top, "the list does not cover the text");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth) <= 360, "the page does not scroll sideways");
    for (const height of await rows.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().height))) {
      assert.ok(height >= 44, `a row has ${height} px`);
    }

    await rows.first().tap();
    await draft("x @claude-a ");
    await closed();
    assert.equal(await field.evaluate(node => node === document.activeElement), true, "the keyboard stays open");
  }, { snapshot: { ...three, members: [...three.members, ...many] },
    context: { viewport: { width: 360, height: 740 }, isMobile: true, hasTouch: true } });
});

// The same partial name in four places: in a quote, in fenced code, in a code span with the caret inside it, and in
// ordinary prose. The first three are plain text and keep what the person typed; only prose offers a choice. Each "@"
// stands where a mention can start, so that only the place decides.
const PLACES = [
  ["> look at @plan", false],
  ["```\nlook at @plan\n```", false],
  ["`look at @plan`", false],
  ["look at @plan", true],
];

// A finger is the main pointer, as on a phone: the Return key makes a line and sends nothing (composer/box.js).
function underAFinger(page) {
  return page.evaluate(() => {
    const real = window.matchMedia.bind(window);
    window.matchMedia = query => query === "(pointer: coarse)"
      ? { matches: true, media: query, addEventListener() {}, removeEventListener() {} } : real(query);
  });
}

test("a name in a quote or in code stays as typed, and only in prose the list offers a choice", async () => {
  const name = "@plan";
  await withRoom(async ({ page, sends, field, rows, open, closed, draft }) => {
    await underAFinger(page);
    for (const [text, prose] of PLACES) {
      const at = text.indexOf(name);
      const caret = at + name.length;
      assert.ok(at >= 0, JSON.stringify(text));
      // What the press leaves in the box: the choice in place of the name, which the picker puts with the space that
      // ends a handle, the text ending at the name; or a line of its own at the caret, where no choice is offered.
      const chosen = text.replace(name, "@planner-b ");
      const lined = `${text.slice(0, caret)}\n${text.slice(caret)}`;
      await field.fill(text);
      await field.evaluate((node, place) => node.setSelectionRange(place, place), caret);
      if (prose) {
        await open();
        assert.deepEqual(await rows.locator(".handle").allTextContents(), ["@planner-b"], JSON.stringify(text));
        await page.keyboard.press("Enter");
        await draft(chosen);
        await closed();
        assert.equal(sends.length, 0, "the choice completes the name and sends nothing");
      } else {
        await closed();
        assert.equal(await page.locator(".picker").count(), 0, JSON.stringify(text));
        await page.keyboard.press("Enter");
        await draft(lined);
        assert.equal(sends.length, 0, "the Return adds a line and sends nothing");
      }
    }
  }, { context: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true } });
});
