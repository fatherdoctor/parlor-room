// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser. Set SHOTS to a folder to save the phone and
// desktop pictures of the card and of the terminal fallback.
// The snapshots and the answers of the server are mocked. All commands and names are invented.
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
const questions = {
  claude: { id: "question-1", summary: context, choices: [
    { id: "opaque/1", label: "Yes" },
    { id: "opaque/2", label: "Yes, and don't ask again for echo", scope: "Commands that start with echo\nin /srv/demo <b>only</b>" },
    { id: "opaque/3", label: "No" },
  ] },
  gemini: { id: "question-2", summary: context, choices: [
    { id: "z", label: "Allow once" }, { id: "y", label: "Allow for this session", scope: "Until the session ends" },
    { id: "x", label: "Always allow" }, { id: "w", label: "Reject" },
  ] },
  codex: { id: "legacy-1", summary: context },
};

let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH }); });
after(() => browser?.close());

async function open(id, viewport = { width: 1280, height: 800 }) {
  const page = await browser.newPage({ viewport });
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
    if (file === "/api/sessions") return route.fulfill({ json: { sessions } });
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

async function arrived(decisions, count) {
  const end = Date.now() + 10000;
  while (decisions.length < count) {
    assert.ok(Date.now() < end, `${decisions.length} of ${count} decisions went out`);
    await new Promise(resolve => setTimeout(resolve, 10));
  }
}

// Two presses in one moment, before the page can draw.
const pressTwice = button => button.evaluate(node => { node.click(); node.click(); });
const allDisabled = async (buttons, disabled) => assert.deepEqual(
  [...new Set(await buttons.evaluateAll(nodes => nodes.map(node => node.disabled)))], [disabled]);

for (const [provider, labels, pressed, decision] of [
  ["claude", questions.claude.choices.map(choice => choice.label), 1, "opaque/2"],
  ["gemini", questions.gemini.choices.map(choice => choice.label), 3, "w"],
  ["codex", ["Approve", "Deny"], 1, "decline"],
]) {
  test(`${provider}: the whole question and its choices show as text, and two presses send one decision`, async () => {
    const { page, decisions, emit, cards, buttons, notice } = await open(provider);
    const question = questions[provider];
    await emit([question]);
    assert.deepEqual(await buttons.allTextContents(), labels);
    const copy = cards.locator(".copy");
    assert.equal(await copy.textContent(), context);
    if (question.choices) assert.equal(await copy.innerText(), context, "rendered context keeps line breaks and indentation");
    assert.deepEqual(await copy.evaluate(node => [node.children.length, node.scrollHeight <= node.clientHeight + 1, window.ran]),
      [0, true, undefined], "inert text that nothing cuts");
    assert.deepEqual(await page.locator(".approval-scope").allTextContents(),
      (question.choices ?? []).flatMap(choice => choice.scope ?? []));
    assert.equal(await notice.isVisible(), false, "the card is enough");

    // Nothing that is typed in the composer answers the question.
    await page.locator("#message").focus();
    for (const key of ["1", "y", "Enter", "Escape"]) await page.keyboard.press(key);
    assert.equal(decisions.length, 0);

    await pressTwice(buttons.nth(pressed));
    await arrived(decisions, 1);
    await allDisabled(buttons, true);
    await emit([question]);
    await allDisabled(buttons, true);
    await decisions[0].route.fulfill({ json: { ok: true } });
    await cards.waitFor({ state: "detached" });
    // A snapshot from just before the decision does not bring the card back.
    await emit([question]);
    assert.equal(await cards.count(), 0);
    assert.doesNotMatch(await notice.textContent(), /^Answer /, "nor does it send the person to the terminal");
    assert.deepEqual(decisions.map(item => item.body), [{ session: provider, id: question.id, decision }]);
    await page.close();
  });
}

for (const provider of ["claude", "gemini"]) {
  test(`${provider}: closed, off and uncertain are three different answers, and none sends again`, async () => {
    const lines = {};
    const question = questions[provider];
    for (const [name, answer, kind] of [
      ["409", { status: 409, json: { error: "The question closed" } }, "closed"],
      ["410", { status: 410, json: {} }, "closed"],
      ["403", { status: 403, json: { error: "not_allowed" } }, "off"],
      ["the word disabled", { status: 409, json: { error: "disabled" } }, "off"],
      ["503", { status: 503, json: {} }, "unsure"],
      ["an answer that confirms nothing", { status: 200, body: "" }, "unsure"],
      ["no answer", null, "unsure"],
    ]) {
      const { page, decisions, emit, cards, buttons, notice } = await open(provider);
      await emit([question]);
      await pressTwice(buttons.first());
      await arrived(decisions, 1);
      if (answer) await decisions[0].route.fulfill(answer);
      else await decisions[0].route.abort();
      await notice.waitFor();
      (lines[kind] ??= new Set()).add(await notice.textContent());
      if (kind === "closed") {
        assert.equal(await cards.count(), 0, name);
      } else {
        await allDisabled(buttons, true);
        await page.evaluate(() => window.testEmit("heartbeat", {}));
        await allDisabled(buttons, true);
        // Fresh state says that the question is still open, so the person may choose again.
        await emit([question]);
        await allDisabled(buttons, false);
      }
      assert.equal(decisions.length, 1, `${name}: one request`);
      if (name === "410") {
        // The line does not stand beside the card of the next question. The other cases go on with the line in place.
        await emit([{ ...question, id: "next" }]);
        assert.deepEqual([await cards.count(), await notice.isVisible()], [1, false], name);
      }
      // A later question without a card is never hidden behind that line.
      await emit([]);
      await emit([], { status: OPEN });
      assert.match(await notice.textContent(), /^Answer .*in the terminal/, name);
      await page.close();
    }
    assert.match([...lines.closed].join(), /closed.*nothing changed/i);
    const all = Object.values(lines).flatMap(set => [...set]);
    assert.deepEqual([all.length, new Set(all).size], [3, 3], all.join(" | "));
  });
}

test("codex: an approval stays until its answer is known, and a refused decision keeps the text of the box", async () => {
  const { page, decisions, emit, cards, buttons, notice } = await open("codex");
  await emit([questions.codex]);
  await page.locator("#message").fill("Half a message");
  await buttons.first().click();
  await arrived(decisions, 1);
  await decisions[0].route.fulfill({ status: 503, json: {} });
  await notice.filter({ hasText: "could not be confirmed" }).waitFor();
  assert.equal(await cards.count(), 1);
  await allDisabled(buttons, true);
  // The server still waits for an answer.
  await emit([questions.codex]);
  assert.equal(await cards.count(), 1);
  await allDisabled(buttons, false);

  await buttons.first().click();
  await arrived(decisions, 2);
  await decisions[1].route.fulfill({ status: 401, json: {} });
  await cards.waitFor({ state: "detached" });
  assert.deepEqual(await page.locator("#recovered-drafts li").allTextContents(), ["Half a message"]);
  await page.close();
});

for (const [name, answer] of [
  ["confirmed", { json: { ok: true } }],
  ["closed", { status: 409, json: {} }],
]) {
  test(`${name}: an answer that comes after the next question does not hide that one`, async () => {
    const { page, decisions, emit, cards, buttons, notice } = await open("claude");
    await emit([questions.claude]);
    await buttons.first().click();
    await arrived(decisions, 1);
    // The next question has no card. The server sends no other snapshot while nothing changes.
    await emit([], { status: OPEN });
    assert.equal(await cards.count(), 0);
    const before = await notice.textContent();
    assert.match(before, /terminal/);
    await decisions[0].route.fulfill(answer);
    await page.waitForFunction(text => document.querySelector("#notice").textContent !== text, before);
    assert.match(await notice.textContent(), /terminal/);
    assert.equal(await notice.isVisible(), true);
    await page.close();
  });
}

test("a card goes with its question, its chat and the sign-in, and a changed question gets new buttons", async () => {
  const { page, decisions, emit, cards, buttons, notice } = await open("claude");
  const question = questions.claude;
  await emit([question]);
  // The keyboard reaches a choice as any other button.
  await buttons.first().focus();
  assert.equal(await buttons.first().evaluate(node => node === document.activeElement), true);
  const reversed = question.choices.toReversed();
  await emit([{ ...question, choices: reversed }]);
  assert.deepEqual(await buttons.allTextContents(), reversed.map(choice => choice.label));
  await emit([{ ...question, choices: [...reversed, { id: "no label" }] }]);
  assert.equal(await cards.count(), 0, "a question that is not whole has no card");
  assert.match(await notice.textContent(), /terminal/);
  await emit([question]);
  await emit([]);
  assert.equal(await cards.count(), 0, "answered in the terminal");
  assert.equal(await notice.isVisible(), false);

  // The answer to a decision of the chat before says nothing in this one.
  await emit([question]);
  await buttons.first().press("Enter");
  await arrived(decisions, 1);
  await page.locator('#session-list [data-session="gemini"]').click();
  assert.equal(await cards.count(), 0);
  await emit([questions.gemini]);
  await decisions[0].route.fulfill({ status: 409, json: {} });
  await page.waitForTimeout(50);
  assert.deepEqual(await buttons.allTextContents(), questions.gemini.choices.map(choice => choice.label));
  assert.equal(await notice.isVisible(), false);

  await buttons.first().press("Enter");
  await arrived(decisions, 2);
  await decisions[1].route.fulfill({ status: 401, json: {} });
  await cards.waitFor({ state: "detached" });
  assert.equal(await page.locator("#approvals").isVisible(), false);
  await page.close();
});

for (const [view, viewport] of [["phone", { width: 390, height: 844 }], ["desktop", { width: 1280, height: 800 }]]) {
  test(`${view}: a long question leaves the composer in sight, and its last choice can be reached`, async () => {
    const { page, emit, buttons, notice } = await open("claude", viewport);
    const shot = name => process.env.SHOTS && page.screenshot({ path: `${process.env.SHOTS}/permission-${view}-${name}.png` });
    await emit([questions.claude]);
    await shot("context");
    await buttons.last().scrollIntoViewIfNeeded();
    await shot("choices");
    const strip = await page.locator("#approvals").boundingBox();
    const last = await buttons.last().boundingBox();
    const composer = await page.locator("#composer").boundingBox();
    assert.ok(last.y >= strip.y && last.y + last.height <= strip.y + strip.height + 1, "the last choice is in sight");
    assert.ok(last.height >= 44, "a finger can hit it");
    assert.ok(strip.x >= 0 && strip.x + strip.width <= viewport.width, "the strip fits the width");
    assert.ok(composer.y + composer.height <= viewport.height, "the composer is in sight");
    assert.equal(await page.locator("#approvals").evaluate(node => node.scrollWidth <= node.clientWidth), true);
    await emit([], { status: OPEN });
    assert.equal(await notice.isVisible(), true);
    await shot("fallback");
    await page.close();
  });
}
