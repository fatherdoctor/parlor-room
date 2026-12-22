// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The mention picker and the line that says what a message will do. The snapshot is tests/fixtures/room_snapshot.json
// with invented changes, and no request leaves the test.
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const root = path.join(__dirname, "..");
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const picker = () => import(pathToFileURL(path.join(web, "room-feed/mention-picker.js")).href);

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

test("the page reads a draft as the server reads the message", async () => {
  const { readMentions } = await picker();
  const words = ["@claude-a", "@Planner-B", "@everyone", "@ALL"];
  const forms = [
    "{}", "Ask {}, then more", "({})", "**{}**", "{}'s plan", "\"{}\"", "cc:{}", "one\n{}", "- {}", "# For {}", "1. {}",
    "`{}`", "`ask {} now`", "``a ` {} ``", "`` ask {} `", "`one\n{} two`", "`code` {}", "a stray ` and {}",
    "a stray `\n\n{}, not `this`", "- a stray `\n- {} `", "`a\\` {}", "```\n{}\n```", "```\n{} never closed\n\n{}",
    "```\ncode\n```\n{}", "~~~\n{}\n```\n{}\n~~~", "````\n```\n{}\n````", "> {}", ">{}", "- > {}", "> quoted\n{}",
    "\\{}", "\\\\{}", "\\` {} \\`", "mail{}", "@{}", "{}s", "{}-", "{}-else", "{}_1", "{}.", "{}.example", "{}/tool",
    "{}@example.test", "{}\u00e9", "{} @agy-c {}", "@nobody-z {}", "@agy-c,{}", "/{}", "{}\\", "\u00e9{}",
  ];
  const drafts = ["", "everyone and all", "@", "@ claude-a", "@\u212Ailo",
    ...forms.flatMap(form => words.map(word => form.replaceAll("{}", word)))];
  const script = `
import json, sys
sys.path.insert(0, sys.argv[1])
from parlor_room.room import mentions
from parlor_room.site_config import RoomMember
roster = [RoomMember(name, name, "ab" * 32) for name in ("claude-a", "planner-b", "agy-c")]
print(json.dumps([[mentions.whole_room(text), mentions.parse(text, roster)] for text in json.load(sys.stdin)]))`;
  const server = JSON.parse(execFileSync("python3", ["-I", "-c", script, root],
    { input: JSON.stringify(drafts), encoding: "utf8" }));
  assert.ok(server.some(([everyone]) => everyone) && server.some(([, named]) => named.length === 2), "the server parser ran");
  drafts.forEach((draft, index) => {
    const { everyone, members } = readMentions(draft, three.members);
    assert.deepEqual([everyone, members.map(member => member.id)], server[index], JSON.stringify(draft));
  });
});

test("the preview cleans a draft exactly as the send does", async () => {
  const { cleanDraft } = await picker();
  const { cleanText } = await import(pathToFileURL(path.join(web, "room-feed/index.js")).href);
  const differs = [];
  for (let code = 0; code <= 0x10ffff; code++) {
    const text = `a${String.fromCodePoint(code)}b`;
    if (cleanDraft(text) !== cleanText(text)) differs.push(code.toString(16));
  }
  assert.deepEqual(differs, []);
  assert.equal(cleanDraft("@claude\u200d-a\u00a0look\n"), "@claude-a look\n");
});

test("without a text field the picker draws nothing", async () => {
  const { MentionPicker } = await picker();
  assert.equal(MentionPicker({}), null);
});

test("the line says what the message will do", async () => {
  const { previewText } = await picker();
  const all = "Will ask everyone in order: @claude-a, @planner-b, @agy-c";
  const cases = [
    ["", three, ""],
    [" \n", three, ""],
    ["Hello", three, "Nobody is asked for a reply"],
    ["@claude-a look", three, "Will ask @claude-a for one reply"],
    ["@claude\u200d-a look", three, "Will ask @claude-a for one reply"],
    ["@agy-c and @claude-a", three, "Will ask @agy-c and @claude-a for one reply each"],
    ["@agy-c, @claude-a, @planner-b", three, "Will ask @agy-c, @claude-a and @planner-b for one reply each"],
    ["@everyone", three, all],
    ["@all", three, all],
    ["@claude-a and @Everyone", three, all],
    ["@claude-a", withMember("claude-a", { muted: true }), "@claude-a is muted: no reply"],
    ["@claude-a", { ...three, mute: { active: [{ id: "m1", scope: "member", member: "claude-a" }] } }, "@claude-a is muted: no reply"],
    ["@claude-a", withMember("claude-a", { paused: true }), "@claude-a is paused: no reply"],
    ["@claude-a", withMember("claude-a", { state: "offline" }), "@claude-a is offline: no reply"],
    ["@claude-a @agy-c", withMember("claude-a", { paused: true }),
      "Will ask @agy-c for one reply. @claude-a is paused: no reply"],
    ["@everyone", withMember("planner-b", { paused: true }),
      "Will ask everyone in order: @claude-a, @agy-c. @planner-b is paused: no reply"],
    ["@everyone", withMember("agy-c", { wake: false }),
      "Will ask everyone in order: @claude-a, @planner-b. @agy-c cannot be woken: no reply"],
    ["@agy-c", withMember("agy-c", { wake: false }), "Will ask @agy-c for one reply"],
    ["@everyone", { ...three, policy: { ...three.policy, paused: true } }, "Room paused: nobody is asked"],
    ["@claude-a", { ...three, policy: { ...three.policy, paused: true } }, "Room paused: nobody is asked"],
    ["@claude-a", { ...three, mute: { active: [{ id: "m2", scope: "room" }] } }, "Room muted: nobody is asked"],
    ["@everyone", { ...three, turn }, "A whole-room turn is running (2 of 3)"],
    ["@all", { ...three, turn }, "A whole-room turn is running (2 of 3)"],
    ["@claude-a", { ...three, turn }, "Will ask @claude-a for one reply"],
    ["@everyone", { ...three, turn: { ...turn, state: "done" } }, all],
    ["Hello", { ...three, room: { ...three.room, form: "direct" }, members: [agy] }, "Will ask @agy-c for one reply"],
    ["Hello", undefined, ""],
  ];
  for (const [draft, snapshot, expected] of cases) assert.equal(previewText(draft, snapshot), expected, JSON.stringify(draft));
});

test("the picker finds a handle with a hyphen, a label and a chat name, and leaves out who is offline", async () => {
  const { choicesFor, mentionAt } = await picker();
  const found = (text, snapshot = three, caret = text.length) => choicesFor(mentionAt(text, caret), snapshot).map(row => row.handle);
  assert.deepEqual(found("@"), ["everyone", "claude-a", "planner-b", "agy-c"]);
  assert.deepEqual(found("Ask @planner-"), ["planner-b"]);
  assert.deepEqual(found("@rev"), ["claude-a"], "the chat name");
  assert.deepEqual(found("@desk"), ["claude-a", "agy-c"], "a word of the label");
  assert.deepEqual(found("@al"), ["everyone"], "the other word for the same row");
  assert.deepEqual(found("@", withMember("agy-c", { state: "offline" })), ["everyone", "claude-a", "planner-b"]);
  assert.deepEqual(found("@", { ...three, room: { ...three.room, form: "direct" } }), [], "a direct room has no picker");
  for (const text of ["mail@", "\\@", "@@", "@ ", "@claude-a", "@everyone", "@all", "@nobody", ""]) {
    assert.deepEqual(found(text), [], JSON.stringify(text));
  }
  assert.deepEqual(found("@claude-a", three, 4), [], "a caret inside a complete handle asks for nothing");
  const near = { ...three, members: [{ ...agy, id: "agy-c1", handle: "agy-c1" }, agy] };
  assert.deepEqual(found("@agy-c", near), ["agy-c1", "agy-c"], "a longer handle can still follow");
});

// --- In the page ---

test("the keyboard chooses a member, and only the next Enter sends", async () => {
  await withRoom(async ({ page, sends, field, rows, open, closed, line, draft, marked }) => {
    await field.focus();
    await page.keyboard.type("Hello @");
    await open();
    assert.equal(await page.locator(".picker").getAttribute("role"), "listbox");
    assert.deepEqual(await rows.locator(".name").allTextContents(), ["Everyone", "Reviewer", "Planner", "Agy desk"]);
    assert.deepEqual(await rows.locator(".handle").allTextContents(), ["@everyone", "@claude-a", "@planner-b", "@agy-c"]);
    assert.deepEqual(await marked(), ["@everyone"]);
    await page.keyboard.press("ArrowUp");
    assert.deepEqual(await marked(), ["@agy-c"], "the list goes round");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowDown");
    assert.deepEqual(await marked(), ["@planner-b"]);
    assert.equal(await field.evaluate(node => document.getElementById(node.getAttribute("aria-activedescendant"))
      .querySelector(".handle").textContent), "@planner-b", "a screen reader hears the marked row");
    await page.keyboard.press("Enter");
    await draft("Hello @planner-b ");
    await closed();
    assert.equal(sends.length, 0, "the first Enter chose");
    assert.equal(await field.getAttribute("aria-activedescendant"), null);
    await line("Will ask @planner-b for one reply");
    await page.keyboard.type("go");
    await page.keyboard.press("Enter");
    await draft("");
    assert.equal(sends.length, 1);
    assert.equal(sends[0].text, "Hello @planner-b go");
  });
});

test("Everyone puts @everyone into the draft", async () => {
  await withRoom(async ({ page, field, open, line, draft }) => {
    await field.focus();
    await page.keyboard.type("@");
    await open();
    await page.keyboard.press("Tab");
    await draft("@everyone ");
    assert.equal(await field.evaluate(node => node === document.activeElement), true, "Tab stays in the text");
    await line("Will ask everyone in order: @claude-a, @planner-b, @agy-c");
    await field.fill("@all please");
    await line("Will ask everyone in order: @claude-a, @planner-b, @agy-c");
  });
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
    await line("Will ask @claude-a for one reply");
    await field.evaluate(node => node.setSelectionRange(9, 9));
    await page.keyboard.type("x");
    await draft("@claude-ax look");
    await line("Nobody is asked for a reply");
    await page.keyboard.press("Backspace");
    await line("Will ask @claude-a for one reply");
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

test("a row says each state with a word and an attribute, and draws no face itself", async () => {
  await withRoom(async ({ page, field, rows, open }) => {
    await field.focus();
    await page.keyboard.type("@");
    await open();
    const row = rows.nth(2);
    assert.equal(await row.getAttribute("data-muted"), "true");
    assert.equal(await row.getAttribute("data-working"), "true");
    assert.deepEqual(await row.locator(".word").allTextContents(), ["Muted", "Working"]);
    assert.equal(await rows.nth(1).getAttribute("data-color"), "teal");
    assert.equal(await row.locator(".face").evaluate(node => node.outerHTML),
      '<span class="face" data-face="blank" aria-hidden="true"></span>');
    assert.equal(await rows.nth(0).locator(".face").count(), 0);
  }, { snapshot: { ...fixture, members: [claude, { ...planner, muted: false }] } });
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
    assert.ok(text.width >= inner * 0.75, `the text has ${text.width} of ${inner} px`);
    const list = await page.locator(".picker").boundingBox();
    assert.ok(list.y >= 0 && list.x >= 0 && list.x + list.width <= 360, "the list is on the page");
    assert.ok(list.y + list.height <= after[".room .composer"].top, "the list does not cover the text");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth) <= 360, "the page does not scroll sideways");
    for (const height of await rows.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().height))) {
      assert.ok(height >= 44, `a row has ${height} px`);
    }

    await rows.nth(1).tap();
    await draft("x @claude-a ");
    await closed();
    assert.equal(await field.evaluate(node => node === document.activeElement), true, "the keyboard stays open");
    await line("Will ask @claude-a for one reply");
  }, { snapshot: { ...three, members: [...three.members, ...many] },
    context: { viewport: { width: 360, height: 740 }, isMobile: true, hasTouch: true } });
});
