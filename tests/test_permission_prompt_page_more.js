// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser. Set SHOTS to a folder to save the
// pictures of the answered lines. The snapshots and the answers of the server are mocked. All commands and names are
// invented.
// The lines of the chat that stay for answered requests (approvals/answered.js): moved whole and unchanged from
// tests/test_permission_prompt_page.js, so that each of the two files stays at most 600 working lines. No test
// changed, none was added and none was lost. Each test file runs alone, so this file holds its own copy of the page
// setup of the other file, and no test case comes back into a second file. The count of tests did not change with the
// move: 22 test declarations in the two files together, and the 31 cases they run, as before: 7 in this file (2 of
// them from its one loop) and 24 in the other.
const assert = require("node:assert/strict");
const { after, before, test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const OPEN = "A question is open in the terminal.";
const sessions = ["claude", "gemini", "codex"].map(provider => ({
  id: provider, label: `${provider} chat`, provider, kind: "session", send: true, approvals: true,
}));
const context = ["Run this command in /srv/demo:", "", "  for name in one two; do", "    echo \"$name\"", "  done", "",
  "<img src=x onerror=\"window.ran = true\"> **bold** [link](https://example.com)",
  ...Array.from({ length: 40 }, (_, index) => `line ${index + 1} of the script`), "the last line"].join("\n");
const ASKS = "Claude wants to run a command";
const allow = { id: "allow", label: "Allow once" };
const deny = { id: "deny", label: "Deny" };
const request = (parts, more) => ({ id: "question-1", summary: ASKS, parts, choices: [allow, deny], ...more });
const command = text => ({ name: "Command", text });
const questions = {
  claude: request([command(context), { name: "Description", text: "Print <b>names</b>" }]),
  gemini: request([command(context)], { id: "question-2", summary: "Gemini wants to run a command",
    choices: [allow, { ...deny, scope: "Gemini stops what it was doing." }] }),
  codex: { id: "legacy-1", summary: context },
};

let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH }); });
after(() => browser?.close());

async function open(id, viewport = { width: 1280, height: 800 }, more = {}, entries = sessions) {
  const page = await browser.newPage({ viewport, ...more });
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.testStream = this;
      }

      close() {}
    };
    window.testEmit = (type, data) => window.testStream.dispatchEvent(
      new MessageEvent(type, { data: JSON.stringify(data) }));
  });
  const decisions = [];
  await page.route(`${origin}/**`, route => {
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") return route.fulfill({ json: { sessions: entries } });
    // Each decision stays open until the test answers it.
    if (file === "/api/decision") return decisions.push({ body: route.request().postDataJSON(), route });
    return serveApp(route, file);
  });
  await page.goto(`${origin}/#s=${id}`);
  await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
  const emit = (pending, extra) => page.evaluate(snapshot => window.testEmit("snapshot", snapshot),
    { status: pending.length ? OPEN : "Connected", send: true, generation: "demo", events: [], pending, ...extra });
  return { page, decisions, emit, cards: page.locator("#approvals .approval"), buttons: page.locator("#approvals button"),
    notice: page.locator("#notice") };
}

// The lines that stay in the chat of answered requests (approvals/answered.js).
const bubble = (id, role, at, text = `${role} ${id}`) => ({ id, kind: "message", role, text, timestamp: at });
const step = (id, at) => ({ id, kind: "tool", role: "system", text: "Bash", summary: "Bash", call_id: id, timestamp: at });
const line = (id, word, at, more) => ({ id, word, at, summary: ASKS, short: "git push",
  parts: [command("git push origin demo"), { name: "Description", text: "Send the work" }], ...more });
const talk = [bubble("u1", "user", 100, "Send the work, please"), bubble("a1", "assistant", 200, "I ask first.")];
const answers = page => page.locator("#events > .answered");
const heads = page => page.locator("#events > .answered > summary");
// What the chat shows, from the top: the ID of each line and bubble, and each group of steps by the IDs of its steps.
const shown = page => page.locator("#events > *").evaluateAll(rows => rows.flatMap(row =>
  row.dataset.answered?.slice("answered-".length) ?? row.dataset.messageId
  ?? (Array.from(row.querySelectorAll("[data-activity-id]"), node => node.dataset.activityId).join("+") || [])));

test("withAnswered puts each line at its time and never into a group of steps", async () => {
  const { page } = await open("claude");
  const group = [bubble("u", "user", 100), step("s1", 200), step("s2", 300), bubble("a", "assistant", 400)];
  const growing = group.slice(0, 3);
  const at = (id, time, more) => line(id, "allowed", time, more);
  const table = [
    ["no list", group, undefined, false, ["u", "s1", "s2", "a"]],
    ["between two bubbles", talk, [at("x", 150)], false, ["u1", "x", "a1"]],
    ["before all and after all", talk, [at("y", 900), at("x", 50)], false, ["x", "u1", "a1", "y"]],
    ["inside a group", group, [at("x", 250)], false, ["u", "x", "s1", "s2", "a"]],
    ["at the end of a group that may grow", growing, [at("x", 300)], false, ["u", "x", "s1", "s2"]],
    ["after a group, before its reply", group, [at("x", 350)], false, ["u", "x", "s1", "s2", "a"]],
    ["the reply of the same second", group, [at("x", 400)], false, ["u", "x", "s1", "s2", "a"]],
    ["two in one group, by time", group, [at("y", 260), at("x", 250)], false, ["u", "x", "y", "s1", "s2", "a"]],
    ["older than what is loaded", talk, [at("x", 50), at("y", 150)], true, ["u1", "y", "a1"]],
    ["no events yet", [], [at("x", 50)], true, ["x"]],
    ["malformed and unknown", talk, [null, at("", 150), at("a", "150"), at("b", 150, { word: "toString" }),
      at("c", 150, { parts: [] }), at("d", 150, { parts: [{ name: "Command" }] }), at("e", 150, { short: 1 })], false,
      ["u1", "a1"]],
  ];
  const results = await page.evaluate(async cases => {
    const { withAnswered } = await import("/approvals/answered.js");
    const { isStep } = await import("/messages/transcript-view.js");
    return cases.map(([name, events, answered, clipped]) => {
      const merged = withAnswered(events, answered, clipped);
      const added = merged.filter(item => !events.some(event => event.id === item.id));
      return [name, merged.map(item => item.id.replace("answered-", "")),
        added.every(item => item.kind === "answered" && item.role === "system" && !isStep(item))];
    });
  }, table);
  assert.deepEqual(results, table.map(([name, , , , expected]) => [name, expected, true]));
  await page.close();
});

test("each word has its closed line, which opens with a click and with Enter", async () => {
  const { page, emit } = await open("claude");
  const markup = "<img src=x onerror=\"window.ran = true\"> **bold**";
  await emit([], { events: talk, answered: [line("w1", "allowed", 110, { short: markup, summary: markup }),
    line("w2", "denied", 120, { cut: true }), line("w3", "expired", 130), line("w4", "unsure", 140)] });
  const labels = await heads(page).allTextContents();
  assert.deepEqual(labels.slice(0, 2), [`Allowed once: ${markup}`, "Denied: git push"]);
  assert.match(labels[2], /time.*over.*nothing.*allowed/i);
  assert.match(labels[3], /not known.*counted/i);
  assert.equal(await answers(page).locator("button").count(), 0);
  assert.equal(await answers(page).locator(".answered-body").filter({ visible: true }).count(), 0);
  for (const head of await heads(page).all()) assert.ok((await head.boundingBox()).height >= 44);
  assert.equal(await page.locator("#events > .activity, #events > .answered[data-message-id]").count(), 0);
  await heads(page).nth(0).click();
  await heads(page).nth(1).press("Enter");
  await heads(page).nth(2).press("Enter");
  await heads(page).nth(3).click();
  assert.deepEqual(await answers(page).evaluateAll(nodes => nodes.map(node => [node.open,
    node.querySelector(".approval-cut")?.textContent ?? "", node.querySelector(".answered-note")?.textContent ?? ""])), [
    [true, "", ""], [true, "Not all of it is shown here.", ""],
    [true, "", ""],
    [true, "", "Look in the terminal."]]);
  assert.equal(await answers(page).first().locator(".answered-summary").textContent(), markup);
  assert.deepEqual(await answers(page).first().locator(".approval-text").allTextContents(), ["git push origin demo"]);
  assert.deepEqual(await answers(page).first().locator(".approval-detail").allTextContents(),
    ["Description: Send the work"]);
  assert.deepEqual(await page.evaluate(() => [document.querySelectorAll("#events img").length, window.ran]),
    [0, undefined]);
  await heads(page).first().press("Enter");
  assert.equal(await answers(page).first().evaluate(node => node.open), false);
  await page.close();
});

test("Gemini shows a page answer and a terminal answer as closed rows", async () => {
  const { page, emit } = await open("gemini");
  const summary = questions.gemini.summary;
  const markup = '<img src=x onerror="window.ran = true">';
  await emit([], { events: talk, answered: [
    line("first", "denied", 110, { summary, by: "Moss" }),
    line("unnamed", "allowed", 115, { summary }),
    line("next", "terminal", 120, { summary, short: markup }),
  ] });
  assert.match(await heads(page).first().textContent(), /Denied on the page.*Moss/);
  assert.match(await heads(page).nth(1).textContent(), /^Allowed once on the page:/);
  assert.match(await heads(page).last().textContent(), /Answered in the terminal/);
  assert.deepEqual(await answers(page).evaluateAll(rows => rows.map(row => row.open)), [false, false, false]);
  await heads(page).last().click();
  assert.equal(await answers(page).last().locator("summary img").count(), 0);
  assert.ok((await heads(page).last().textContent()).includes(markup));
  await page.close();
});

test("a line keeps its place and stays open while steps come, and follows the server", async () => {
  const { page, emit } = await open("claude");
  const script = Array.from({ length: 60 }, (_, index) => `echo step ${index + 1}`).join("\n");
  const answered = [line("x", "unsure", 150, { parts: [command(script)] })];
  const events = [...talk.slice(0, 1), step("s1", 140)];
  await emit([], { events, answered });
  assert.deepEqual(await shown(page), ["u1", "x", "s1"]);
  await heads(page).press("Enter");
  const box = answers(page).locator(".approval-text");
  await box.evaluate(node => { node.scrollTop = 90; });
  const node = await answers(page).elementHandle();
  const kept = async () => assert.deepEqual([
    await answers(page).evaluate(row => row.open && document.activeElement === row.firstElementChild),
    await box.evaluate(row => row.scrollTop)], [true, 90]);
  for (const id of ["s2", "s3", "s4"]) {
    events.push(step(id, 160 + events.length));
    await emit([], { events, answered });
    await kept();
  }
  assert.deepEqual(await shown(page), ["u1", "x", "s1+s2+s3+s4"]);
  assert.equal(await node.evaluate(row => row.isConnected), true);
  // A change of an earlier row draws the whole list again.
  events[0] = { ...events[0], text: "Send the work now, please" };
  await emit([], { events, answered });
  await kept();
  // Only the answer changes.
  await emit([], { events, answered: [{ ...answered[0], word: "allowed" }] });
  assert.deepEqual(await heads(page).allTextContents(), ["Allowed once: git push"]);
  assert.equal(await answers(page).evaluate(row => row.open && document.activeElement === row.firstElementChild), true);
  // The connection drops: the line stays.
  await page.evaluate(() => window.testStream.dispatchEvent(new Event("error")));
  assert.equal(await answers(page).count(), 1);
  await emit([], { events });
  assert.deepEqual(await shown(page), ["u1", "s1+s2+s3+s4"], "gone when the server has it no more");
  await page.close();
});

test("a line stands between two bubbles, waits for older messages, and belongs to its own chat", async () => {
  const { page, emit } = await open("claude");
  const answered = [line("x", "denied", 50), line("y", "allowed", 150), line("z", "allowed", 900)];
  await emit([], { events: talk, answered, earlier: "more" });
  assert.deepEqual(await shown(page), ["u1", "y", "a1", "z"]);
  await emit([], { events: [...talk, bubble("u2", "user", 950)], answered, earlier: "more" });
  assert.deepEqual(await shown(page), ["u1", "y", "a1", "z", "u2"]);
  await emit([], { events: talk, answered });
  assert.deepEqual(await shown(page), ["x", "u1", "y", "a1", "z"]);
  // A window of older messages around a search result has no lines.
  await page.evaluate(async ({ events, answered }) => {
    const { renderEvents } = await import("/messages/ui-messages.js");
    renderEvents({ id: "claude", generation: "demo", events, answered, found: { events, earlier: null } });
  }, { events: talk, answered });
  assert.deepEqual(await shown(page), ["u1", "a1"]);
  await page.locator('#session-list [data-session="gemini"]').click();
  await emit([], { events: talk });
  assert.equal(await answers(page).count(), 0);
  await page.close();
});

for (const [view, viewport, options] of [
  ["phone", { width: 390, height: 844 }, { hasTouch: true }], ["desktop", { width: 1280, height: 800 }],
]) {
  test(`${view}: the answered lines fit the width, closed and open`, async () => {
    const { page, emit } = await open("claude", viewport, options);
    const long = "git push origin a-branch-with-a-long-name-that-says-what-the-work-was-about-and-more";
    await emit([], { events: [...talk, step("s1", 320), step("s2", 330), bubble("a2", "assistant", 400, "Done.")],
      answered: [line("w1", "allowed", 210, { short: long }), line("w2", "denied", 220),
        line("w3", "expired", 310), line("w4", "unsure", 325)] });
    const shot = name => process.env.SHOTS && page.screenshot({ path: `${process.env.SHOTS}/${name}-${view}.png` });
    // Not the list itself: on a phone the times of the bubbles wait beside it for a swipe.
    const fits = () => page.evaluate(() => {
      const list = document.querySelector("#events").getBoundingClientRect();
      return [...document.querySelectorAll("#events > .answered, #events > .answered *")].every(node => {
        const place = node.getBoundingClientRect();
        return !place.width || (place.left >= list.left - 1 && place.right <= list.right + 1);
      });
    });
    assert.equal(await fits(), true);
    await shot("answered");
    await heads(page).nth(2).click();
    assert.equal(await fits(), true);
    await shot("answered-open");
    await page.close();
  });
}

test("only a live expired Claude prompt can stop and send a single new message", async () => {
  const controls = { active: true, stop: "turn" };
  for (const [name, provider, word, stop, count] of [
    ["stopped", "claude", "expired", true, 1], ["refused", "claude", "expired", true, 0],
    ["timeout", "claude", "expired", true, 0], ["new turn", "claude", "expired", true, 0],
    ["no stop", "claude", "expired", false, 0], ["uncertain", "claude", "unsure", true, 0],
    ["automatic", "gemini", "expired", true, 0], ["viewer", "claude", "expired", true, 0],
    ["old", "claude", "expired", true, 0], ["unseen", "claude", "expired", true, 0],
    ["different prompt", "claude", "expired", true, 0],
  ]) {
    const entries = name === "viewer" ? sessions.map(row => ({ ...row, send: false, approvals: false })) : sessions;
    const { page, emit, notice } = await open(provider, undefined, {}, entries);
    const calls = [];
    let finishStop;
    const stopWait = new Promise(resolve => { finishStop = resolve; });
    await page.route("**/api/{control,send}", async route => {
      const call = route.request().postDataJSON();
      calls.push(call);
      if (name === "new turn" && call.action === "stop") await stopWait;
      return route.fulfill(name === "refused" ? { status: 409, json: {} } : { json: { ok: true } });
    });
    await page.clock.install();
    const answered = [line("last", word, Math.floor(Date.now() / 1000))];
    if (name === "old") await emit([], { answered });
    const waiting = { answered, status: OPEN, controls: stop ? controls : null };
    if (!["old", "unseen"].includes(name)) {
      await emit([{ ...questions[provider], id: name === "different prompt" ? "other" : "last" }],
        { controls: waiting.controls });
    }
    await emit([], waiting);
    const ask = notice.locator("button");
    if (!stop || ["uncertain", "automatic", "viewer", "old", "unseen", "different prompt"].includes(name)) {
      assert.equal(await ask.count(), 0, name);
    } else {
      const response = page.waitForResponse("**/api/control");
      await ask.evaluate(button => { button.click(); button.click(); });
      if (name === "new turn") {
        await emit([], { ...waiting, controls: { ...controls, stop: "next" } });
        await emit([], { answered, phase: "idle" });
      }
      finishStop();
      await response;
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => resolve())));
      await emit([], waiting);
      assert.deepEqual(calls.map(call => call.action), ["stop"], name);
      if (name === "timeout") {
        await page.clock.fastForward(4000);
        await page.evaluate(() => window.testEmit("heartbeat", {}));
        await page.clock.fastForward(4100);
      }
      if (!count) assert.match(await notice.innerText(), /nothing.*sent/i, name);
      await emit([], { answered });
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => resolve())));
      assert.equal(calls.length, 1, name);
      const sent = count && page.waitForRequest("**/api/send");
      await emit([], { answered, phase: "idle" });
      await emit([], { answered, phase: "idle" });
      if (sent) await sent;
      assert.equal(calls.length, count + 1, name);
      if (count) {
        assert.equal(calls[1].text, "Nobody answered your last question in time. Please ask it again.", name);
      }
    }
    await page.close();
  }
});
