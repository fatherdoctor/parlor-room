// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// A whole-room turn in the page: the strip, Skip and Stop turn, and Ask everyone. The snapshot is
// tests/fixtures/room_snapshot.json with an invented turn, and no request leaves the test.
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
const load = () => import(pathToFileURL(path.join(web, "room-feed/turn.js")).href);

const TURN = "0d4e6f8a1b2c4d3e9f7a5b6c8d0e1f2a";
const QUESTION = "aa000000000000000000000000000431";
const question = {
  id: QUESTION, seq: 431, kind: "message", role: "user", text: "@everyone what is missing?", timestamp: 1797725000,
  sender_id: "operator", mentions: [], client_msg_id: "c1000000000000000000000000000431", standing: "local",
};
const members = [
  ...fixture.members.map(member => ({ ...member, running: false, muted: false })),
  { ...fixture.members[0], id: "agy-c", handle: "agy-c", label: "Critic", profile: null },
];
const turnOf = (steps, extra = {}) => ({ turn_id: TURN, seq: 431, state: "running", reason: null, steps, ...extra });
const second = turnOf([
  { member: "claude-a", state: "replied", reply_seq: 432 },
  { member: "planner-b", state: "asking", wait_until: 1797725120 },
  { member: "agy-c", state: "next" },
]);
const third = turnOf([second.steps[0], { member: "planner-b", state: "skipped", reason: "operator" },
  { member: "agy-c", state: "asking" }]);
const snapshotOf = (turn, extra = {}) => ({
  ...fixture, messages: [question], earlier: null, receipts: {}, images: {}, mute: { active: [] }, members, turn, ...extra,
});
const receiptOf = (member, word, reason = null) => ({ receipts: { [QUESTION]: { [member]: { word, reason } } } });

async function withRoom(run, { windows = 1, viewport = { width: 1280, height: 720 }, send, act } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const errors = [];
    const sends = [];
    const acts = [];
    const opened = [];
    for (let index = 0; index < windows; index++) {
      const page = await browser.newPage({ viewport });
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
      await page.route(`${origin}/**`, route => {
        const url = new URL(route.request().url());
        if (url.pathname === "/api/sessions") {
          return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk] } });
        }
        if (url.pathname === "/api/room/send") {
          sends.push(route.request().postDataJSON());
          return send(route);
        }
        if (url.pathname === "/api/room/turn") {
          acts.push(route.request().postDataJSON());
          return act ? act(route, acts.length) : route.fulfill({ json: { ok: true } });
        }
        return serveApp(route, url.pathname);
      });
      await page.goto(`${origin}/`);
      await page.waitForFunction(() => window.testStream);
      const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
        new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
      opened.push({ page, emit });
    }
    await run({ ...opened[0], opened, sends, acts });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

// The text without the parts that a screen reader leaves out.
const spoken = locator => locator.evaluate(node => {
  const copy = node.cloneNode(true);
  for (const part of copy.querySelectorAll("[aria-hidden=true]")) part.remove();
  return copy.textContent.replace(/\s+/g, " ").trim();
});
const step = (page, number) => page.locator(".feed ol.turn > li").nth(number);
const draftOf = page => page.locator(".room .composer textarea").inputValue();
const waitForDraft = (page, value) => page.waitForFunction(
  text => document.querySelector(".room .composer textarea").value === text, value);

// --- The words ---

// [the word, the `data-state`, the step, the receipt of its member, the state of the turn]
const CASES = [
  ["Next", "next", { state: "next" }],
  ["Asking now", "asking", { state: "asking" }],
  ["Asking now", "asking", { state: "asking" }, { word: "woken", reason: null }],
  ["Waiting: busy", "waiting", { state: "asking" }, { word: "waiting", reason: "busy" }],
  ["Waiting: busy", "waiting", { state: "waiting", reason: "busy" }],
  ["Waiting", "waiting", { state: "asking" }, { word: "waiting", reason: null }],
  ["Working", "working", { state: "working" }],
  ["Working", "working", { state: "asking" }, { word: "working", reason: null }],
  ["Replied", "replied", { state: "replied", reply_seq: 432 }],
  ["Replied late", "replied_late", { state: "replied_late", reply_seq: 440 }],
  ["No answer yet", "no_answer", { state: "no_answer" }],
  ["Declined", "declined", { state: "declined" }],
  ["Failed", "failed", { state: "failed" }],
  ["Timed out", "timeout", { state: "timeout" }],
  ["Stopped", "stopped", { state: "stopped" }],
  ["Stopped", "stopped", { state: "asking" }, undefined, "stopped"],
  ["Stopped", "stopped", { state: "next" }, undefined, "stopped"],
  ...[["offline", "offline"], ["muted", "muted"], ["paused", "paused"], ["member_paused", "paused"],
    ["reply_limit", "reply limit"], ["no_wake", "no wake"], ["not_woken", "not woken"], ["removed", "removed"],
    ["operator", "by you"]].map(([reason, words]) => [`Skipped: ${words}`, "skipped", { state: "skipped", reason }]),
  ["Skipped", "skipped", { state: "skipped", reason: "turn_skipped" }],
];

test("each step has its word, its sign and its state", async () => {
  const { stepWords } = await load();
  for (const [word, state, data, receipt, turn = "running"] of CASES) {
    const shown = stepWords({ state: turn }, data, receipt);
    assert.deepEqual([shown.word, shown.state], [word, state], JSON.stringify([data, receipt, turn]));
    assert.ok(shown.sign, word);
  }
  assert.equal(stepWords({ state: "running" }, { state: "held_back" }).word, "held back", "a new state is still a word");
  assert.equal(stepWords({ state: "running" }, { state: "skipped", reason: "<b>" }).word, "Skipped");
});

test("each step word is in the accessible text, beside the member's name", async () => {
  await withRoom(async ({ page, emit }) => {
    for (const [word, state, data, receipt, turn = "running"] of CASES) {
      const receipts = receipt ? { [QUESTION]: { "planner-b": receipt } } : {};
      await emit(snapshotOf(turnOf([{ member: "planner-b", ...data }], { state: turn }), { receipts }));
      const row = page.locator(`.feed ol.turn > li[data-state="${state}"]`);
      await row.getByText(word, { exact: true }).waitFor();
      assert.equal(await spoken(row), `Planner @planner-b ${word}`);
      assert.notEqual(await row.locator(":scope > .sign").textContent(), "");
    }
  });
});

// --- The strip ---

test("the strip stands under its message, in the order of the turn, with empty faces", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(second, { messages: [...fixture.messages, question] }));
    await step(page, 2).waitFor();
    assert.equal(await page.locator("ol.turn").count(), 1);
    assert.equal(await page.locator('.message[data-seq="431"] ol.turn').count(), 1);
    assert.deepEqual([await spoken(step(page, 0)), await spoken(step(page, 1)), await spoken(step(page, 2))],
      ["Reviewer @claude-a Replied", "Planner @planner-b Asking now", "Critic @agy-c Next"]);
    assert.equal(await step(page, 1).getAttribute("aria-current"), "step");
    assert.equal(await step(page, 1).getAttribute("data-working"), "true");
    assert.equal(await step(page, 0).getAttribute("data-working"), null);
    assert.equal(await step(page, 0).getAttribute("data-color"), "teal");
    assert.equal(await step(page, 0).locator(".face").evaluate(node => node.outerHTML),
      '<span class="face" data-face="blank" aria-hidden="true"></span>');
    assert.equal(await page.locator(".room-strip h2").textContent(), "Whole-room turn (2 of 3)");
  });
});

test("the strip does not import the feed, which imports it", () => {
  const source = fs.readFileSync(path.join(web, "room-feed/turn.js"), "utf8");
  const imports = Array.from(source.matchAll(/^import\s[^;]*?"([^"]+)";$/gm), ([, name]) => name);
  assert.deepEqual(imports, ["../core/api.js", "../core/store.js", "../vendor/preact-htm.js"]);
});

test("the strip shows each member as the member list does", async () => {
  const base = fixture.members[0];
  const profiles = [
    { name: "Reviewer", look: "teal", face: "owl" }, { name: "  ", look: "Teal<", face: "../x" }, null,
    { name: 7, look: "x", face: 7 },
  ];
  const varied = profiles.map((profile, index) => ({ ...base, id: `m-${index}`, handle: `m-${index}`, label: `Label ${index}`, profile }));
  varied.push({ ...base, id: "m-4", handle: "m-4", label: "", profile: null });
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(turnOf(varied.map(({ id }) => ({ member: id, state: "next" }))), { members: varied }));
    await step(page, 4).waitFor();
    const drawn = selector => page.locator(selector).evaluateAll(nodes => nodes.map(node => ({
      color: node.dataset.color ?? null, face: node.querySelector(".face").outerHTML,
      name: node.querySelector(".name").textContent, handle: node.querySelector(".handle").textContent,
    })));
    const strip = await drawn("ol.turn > li");
    assert.deepEqual(strip, await drawn(".room-side .member"));
    assert.deepEqual(strip.map(({ name, color }) => [name, color]),
      [["Reviewer", "teal"], ["Label 1", null], ["Label 2", null], ["Label 3", null], ["m-4", null]]);
  });
});

test("a turn that ended keeps its words and has no title and no button", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(turnOf([{ member: "claude-a", state: "replied" }, { member: "gone-d", state: "no_answer" }],
      { state: "done" })));
    await step(page, 1).waitFor();
    assert.equal(await spoken(step(page, 1)), "gone-d No answer yet", "a member that left is named by its ID");
    assert.equal(await page.locator(".room-strip h2, .stop, .skip, .turn-end").count(), 0);

    await emit(snapshotOf({ ...second, state: "stopped", reason: "paused" }));
    await page.locator(".turn-end").waitFor();
    assert.equal(await spoken(page.locator(".turn-end")), "Turn stopped: room paused");
    assert.deepEqual(await page.locator("ol.turn .word").allTextContents(), ["Replied", "Stopped", "Stopped"]);
    assert.equal(await page.locator(".room-strip h2, .stop, .skip").count(), 0);
  });
});

test("the strip is the same in two windows, also after an action in one of them", async () => {
  await withRoom(async ({ opened, acts }) => {
    const strips = () => Promise.all(opened.map(({ page }) => page.locator("ol.turn").evaluate(node => node.outerHTML)));
    for (const { page, emit } of opened) {
      await emit(snapshotOf(second, receiptOf("planner-b", "waiting", "busy")));
      await page.locator("ol.turn").getByText("Waiting: busy", { exact: true }).waitFor();
    }
    let [one, two] = await strips();
    assert.equal(one, two);

    await opened[0].page.getByRole("button", { name: "Skip Planner" }).click();
    await opened[0].page.getByRole("button", { name: "Skipping…" }).waitFor();
    assert.equal(acts.length, 1);
    [one, two] = await strips();
    assert.equal(one, two, "a press alone changes no word: the server decides");

    for (const { page, emit } of opened) {
      await emit(snapshotOf(third));
      await page.locator("ol.turn").getByText("Skipped: by you", { exact: true }).waitFor();
      await page.getByRole("button", { name: "Skip Critic" }).waitFor();
    }
    [one, two] = await strips();
    assert.equal(one, two);
  }, { windows: 2 });
});

test("on a phone the strip stays inside the page", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(second));
    await step(page, 2).waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth) <= 360);
    assert.ok(await page.locator(".feed").evaluate(node => node.scrollWidth <= node.clientWidth));
    for (const name of ["Skip Planner", "Stop turn"]) {
      const box = await page.locator(".turn-actions").getByRole("button", { name }).boundingBox();
      assert.ok(box.height >= 44 && box.width >= 44, name);
    }
  }, { viewport: { width: 360, height: 740 } });
});

// --- Skip and Stop turn ---

test("Skip sends one request for one step, however often it is pressed", async () => {
  await withRoom(async ({ page, emit, acts }) => {
    await emit(snapshotOf(second));
    const skip = page.locator(".turn-actions .skip");
    await skip.click();
    await page.getByRole("button", { name: "Skipping…" }).waitFor();
    // Playwright's own click waits for a button that is not aria-disabled.
    await skip.dispatchEvent("click");
    // The same step in the next snapshot does not free the button.
    await emit(snapshotOf(second));
    await skip.dispatchEvent("click");
    assert.equal(await skip.getAttribute("aria-disabled"), "true");
    assert.deepEqual(acts, [{ room: "desk", turn: TURN, action: "skip" }]);
    assert.equal(await skip.evaluate(node => node === document.activeElement), true, "the button keeps the focus");

    await emit(snapshotOf(third));
    await page.getByRole("button", { name: "Skip Critic" }).click();
    await page.getByRole("button", { name: "Skipping…" }).waitFor();
    assert.equal(acts.length, 2);
  });
});

test("Stop turn is in reach while the step still waits, and says when it failed", async () => {
  const act = (route, count) => count === 1 ? route.fulfill({ status: 503, json: { error: "policy_unavailable" } })
    : route.fulfill({ json: { ok: true } });
  await withRoom(async ({ page, emit, acts }) => {
    await emit(snapshotOf(second, receiptOf("planner-b", "waiting", "busy")));
    const stop = page.locator(".turn-actions .stop");
    await stop.waitFor();
    assert.equal(await page.locator(".activity-bar").isVisible(), false, "nobody works yet");
    await stop.click();
    await page.locator(".turn-actions [role=status]", { hasText: "Could not stop the turn. Try again." }).waitFor();
    assert.equal(await stop.textContent(), "Stop turn");
    await stop.click();
    await page.getByRole("button", { name: "Stopping…" }).waitFor();
    assert.deepEqual(acts, Array(2).fill({ room: "desk", turn: TURN, action: "stop" }));

    await emit(snapshotOf(second, receiptOf("planner-b", "woken")));
    await page.locator(".activity-bar .stop").waitFor();
  }, { act });
});

test("with no connection Skip and Stop turn send nothing", async () => {
  await withRoom(async ({ page, emit, acts }) => {
    await emit(snapshotOf(second));
    await step(page, 2).waitFor();
    await page.evaluate(() => window.dispatchEvent(new Event("offline")));
    await page.locator(".connection", { hasText: "Connection lost" }).waitFor();
    for (const name of ["skip", "stop"]) await page.locator(`.turn-actions .${name}`).click();
    await page.waitForFunction(() => [...document.querySelectorAll(".turn-actions [role=status]")]
      .every(node => node.textContent.startsWith("Not connected.")));
    assert.equal(acts.length, 0);
  });
});

// --- Ask everyone ---

test("Ask everyone puts the word first, once, and where the server reads it", async () => {
  const { askEveryone } = await load();
  assert.equal(askEveryone(""), "@everyone ");
  assert.equal(askEveryone("what is missing?"), "@everyone what is missing?");
  for (const text of ["@everyone hello", "@All hello", " @all"]) assert.equal(askEveryone(text), text);
  assert.equal(askEveryone("@all-hands hello"), "@everyone @all-hands hello");
  assert.equal(askEveryone("`@everyone` is a word"), "@everyone `@everyone` is a word");
  for (const text of ["> quoted", "```\ncode\n```", "- one", "1. one", "# Plan"]) {
    assert.equal(askEveryone(text), `@everyone\n${text}`);
  }
});

test("Ask everyone is in the menu, writes into the draft and sends nothing", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    await emit(snapshotOf(null));
    const field = page.locator(".room .composer textarea");
    await field.fill("what is missing?");
    const button = page.getByRole("button", { name: "Add to the message" });
    for (let press = 0; press < 2; press++) {
      await button.click();
      await page.getByRole("menuitem", { name: "Ask everyone" }).click();
      await waitForDraft(page, "@everyone what is missing?");
    }
    assert.equal(await field.evaluate(node => node === document.activeElement), true);
    assert.equal(sends.length, 0);

    await emit(snapshotOf(null, { room: { ...fixture.room, form: "direct" } }));
    await page.getByRole("menuitem", { name: "Ask everyone" }).waitFor({ state: "detached" });
    await button.waitFor({ state: "detached" });
  });
});

test("409 turn_running keeps the draft and says where the turn is", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    await emit(snapshotOf(second));
    const field = page.locator(".room .composer textarea");
    await field.fill("@everyone and now?");
    await field.press("Enter");
    await page.locator(".send-line", { hasText: "A whole-room turn is running (2 of 3). Your text is kept." }).waitFor();
    assert.equal(await draftOf(page), "@everyone and now?");
    assert.equal(sends.length, 1, "a refusal is not repeated");
  }, { send: route => route.fulfill({ status: 409, json: { error: "turn_running" } }) });
});
