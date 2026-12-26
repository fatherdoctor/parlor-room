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
const ASKS = "Claude Code asks to run a command.";
const allow = { id: "allow", label: "Allow once" };
const deny = { id: "deny", label: "Deny" };
const request = (parts, more) => ({ id: "question-1", summary: ASKS, parts, choices: [allow, deny], ...more });
const command = text => ({ name: "Command", text });
const questions = {
  claude: request([command(context), { name: "Description", text: "Print <b>names</b>" }]),
  gemini: { id: "question-2", summary: context, choices: [
    { id: "z", label: "Allow once" },
    { id: "y", label: "Allow for this session", scope: "Commands that <b>only</b>\nread" },
    { id: "x", label: "Always allow" }, { id: "w", label: "Reject" },
  ] },
  codex: { id: "legacy-1", summary: context },
};

let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH }); });
after(() => browser?.close());

async function open(id, viewport = { width: 1280, height: 800 }, more = {}) {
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
  ["claude", ["Allow once", "Deny"], 1, "deny"],
  ["gemini", questions.gemini.choices.map(choice => choice.label), 3, "w"],
  ["codex", ["Approve", "Deny"], 1, "decline"],
]) {
  test(`${provider}: the whole question and its choices show as text, and two presses send one decision`, async () => {
    const { page, decisions, emit, cards, buttons, notice } = await open(provider);
    const question = questions[provider];
    await emit([question]);
    assert.deepEqual(await buttons.allTextContents(), labels);
    // The context is the box of a permission request, which scrolls, and the summary of each other question, which
    // does not.
    const copy = cards.locator(question.parts ? ".approval-text" : ".copy");
    assert.equal(await copy.textContent(), context);
    if (question.choices) assert.equal(await copy.innerText(), context, "rendered context keeps line breaks and indentation");
    assert.deepEqual(await copy.evaluate(node => [node.children.length, node.scrollHeight <= node.clientHeight + 1, window.ran]),
      [0, !question.parts, undefined], "inert text that nothing cuts");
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
      const tooLate = /^Too late: .* before your answer came\. Nothing changed\.$/;
      if (name === "409") assert.match(await notice.textContent(), tooLate);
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

const more = page => page.locator("#approvals .approval-more");
const box = page => page.locator("#approvals .approval-text");

test("the first part and each long one have a box, the others a line, and all of it is inert", async () => {
  const { page, emit, cards } = await open("claude");
  const markup = "<img src=x onerror=\"window.ran = true\">";
  const parts = [command("ls"), { name: "Short", text: "a".repeat(80) }, { name: "Long", text: "b".repeat(81) },
    { name: "Two", text: `${markup}\n  indented` }, { name: "Note", text: markup }, { name: "Empty", text: "" }];
  await emit([request(parts)]);
  assert.deepEqual(await cards.locator(".approval-name").allTextContents(), ["Command", "Long", "Two"]);
  assert.deepEqual(await box(page).allTextContents(), ["ls", "b".repeat(81), `${markup}\n  indented`]);
  assert.deepEqual(await cards.locator(".approval-detail").allTextContents(),
    [`Short: ${"a".repeat(80)}`, `Note: ${markup}`, "Empty: "]);
  assert.deepEqual(await cards.evaluate(card => [card.querySelectorAll("img").length, window.ran]), [0, undefined]);
  assert.equal(await cards.locator(".approval-other").textContent(), "Other choices are in the terminal.");
  // Nothing to scroll: no line, and the keyboard passes the box.
  assert.equal(await more(page).filter({ visible: true }).count(), 0);
  assert.equal(await box(page).first().getAttribute("tabindex"), null);
  await page.close();
});

const script = Array.from({ length: 60 }, (_, index) => `echo step ${index + 1}`).join("\n");
const longLine = `echo ${"word ".repeat(352)}x`.padEnd(1766, "x");

for (const [view, viewport, options] of [
  ["phone", { width: 390, height: 844 }], ["tablet", { width: 1180, height: 820 }, { hasTouch: true }],
  ["desktop", { width: 2560, height: 1440 }],
]) {
  test(`${view}: a long command scrolls in its box, and both buttons are in sight without scrolling`, async () => {
    for (const [name, text, size] of [["script", script, "60 lines"], ["line", longLine, "1,766 characters"]]) {
      const { page, emit, buttons } = await open("claude", viewport, options);
      await emit([request([command(text), { name: "Description", text: "Print the steps" }])]);
      // The wide page has room for the whole long line; everywhere else the box is too low for its text.
      const scrolls = !(view === "desktop" && name === "line");
      if (scrolls) await more(page).waitFor();
      assert.equal(await box(page).evaluate(node => node.scrollHeight > node.clientHeight + 1), scrolls, name);
      assert.equal(await more(page).isVisible(), scrolls, name);
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/request-${view}-${name}.png` });
      const strip = await page.locator("#approvals").boundingBox();
      for (const button of await buttons.all()) {
        const place = await button.boundingBox();
        assert.ok(place.y >= strip.y && place.y + place.height <= strip.y + strip.height + 1, `${name}: in sight`);
        assert.ok(place.height >= 44, "a finger can hit it");
      }
      assert.equal(await page.locator("#approvals").evaluate(node => node.scrollTop), 0);
      assert.ok((await box(page).boundingBox()).height <= viewport.height * .31, "about 30% at most");
      assert.deepEqual(await page.evaluate(() => ["html", "#approvals", ".approval-text"].map(selector => {
        const node = document.querySelector(selector);
        return node.scrollWidth <= node.clientWidth;
      })), [true, true, true], "no sideways scroll");
      if (scrolls) {
        assert.equal(await more(page).textContent(), `${size}. Scroll to read all of it.`);
        const attributes = ["tabindex", "role", "aria-label"];
        assert.deepEqual(await box(page).evaluate((node, names) => names.map(at => node.getAttribute(at)), attributes),
          ["0", "region", "Command"]);
        await box(page).focus();
        await page.keyboard.press("End");
        await page.waitForFunction(() => {
          const node = document.querySelector(".approval-text");
          return node.scrollTop > 0 && node.scrollTop + node.clientHeight >= node.scrollHeight - 1;
        });
      }
      await page.close();
    }
  });
}

test("the line about scrolling comes and goes with the size of the window", async () => {
  const { page, emit } = await open("claude", { width: 390, height: 844 });
  await emit([request([command(script.split("\n").slice(0, 18).join("\n"))])]);
  await more(page).waitFor();
  assert.match(await more(page).textContent(), /^18 lines\./);
  await page.setViewportSize({ width: 2560, height: 1440 });
  await more(page).waitFor({ state: "hidden" });
  assert.equal(await box(page).getAttribute("tabindex"), null);
  await page.setViewportSize({ width: 390, height: 500 });
  await more(page).waitFor();
  await page.close();
});

test("a request that is not all there can only be denied", async () => {
  const { page, emit, cards, buttons, notice } = await open("claude", { width: 390, height: 844 });
  await emit([request([command(script)], { cut: true, choices: [deny] })]);
  assert.deepEqual(await buttons.allTextContents(), ["Deny"]);
  assert.equal(await cards.locator(".approval-cut").textContent(),
    "Not all of it can be shown here, so it cannot be allowed here. Read it in the terminal.");
  assert.equal(await notice.isVisible(), false);
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/request-phone-cut.png` });
  await emit([request([command(script)], { cut: true })]);
  assert.equal(await cards.count(), 0, "a cut request that offers to allow is not whole");
  assert.match(await notice.textContent(), /terminal/);
  await page.close();
});

test("an unchanged card keeps its scroll places, and a changed part builds new buttons", async () => {
  const { page, emit, buttons } = await open("claude", { width: 390, height: 844 });
  const question = request([command(script), { name: "Old text", text: script }]);
  await emit([question]);
  const places = () => page.evaluate(() => ["#approvals", ".approval-text"]
    .map(selector => document.querySelector(selector).scrollTop));
  await page.evaluate(() => {
    for (const selector of ["#approvals", ".approval-text"]) document.querySelector(selector).scrollTop = 90;
  });
  const before = await places();
  assert.ok(before.every(place => place > 0), before.join());
  const first = await buttons.first().elementHandle();
  await emit([question]);
  assert.deepEqual(await places(), before);
  assert.equal(await first.evaluate(node => node.isConnected), true);
  await emit([request([command(`${script}\necho more`), question.parts[1]])]);
  assert.equal(await first.evaluate(node => node.isConnected), false);
  assert.equal(await buttons.count(), 2);
  await page.close();
});
