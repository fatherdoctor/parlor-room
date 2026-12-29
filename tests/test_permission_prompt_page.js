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

// The cards take a press only when they stood still for a second (test_approval_press.js).
const settled = page => page.waitForTimeout(1100);
// Two presses in one moment, before the page can draw.
const pressTwice = button => button.evaluate(node => { node.click(); node.click(); });
const allDisabled = async (buttons, disabled) => assert.deepEqual(
  [...new Set(await buttons.evaluateAll(nodes => nodes.map(node => node.disabled)))], [disabled]);

for (const [provider, labels, pressed, decision] of [
  ["claude", ["Allow once", "Deny"], 1, "deny"],
  ["gemini", ["Allow once", "Deny"], 1, "deny"],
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
    // What a choice does is there for a screen reader, and takes no room below the buttons.
    assert.deepEqual(await buttons.evaluateAll(nodes => nodes.map(node => node.getAttribute("aria-description"))),
      labels.map((_, index) => question.choices?.[index].scope ?? null));
    assert.equal(await cards.evaluate(card => card.lastElementChild.textContent), labels.join(""));
    assert.equal(await notice.isVisible(), false, "the card is enough");

    // Nothing that is typed in the composer answers the question.
    await page.locator("#message").focus();
    for (const key of ["1", "y", "Enter", "Escape"]) await page.keyboard.press(key);
    assert.equal(decisions.length, 0);

    await settled(page);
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
      await settled(page);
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
  await settled(page);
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
    await settled(page);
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
  await settled(page);
  await buttons.first().press("Enter");
  await arrived(decisions, 1);
  await page.locator('#session-list [data-session="gemini"]').click();
  assert.equal(await cards.count(), 0);
  await emit([questions.gemini]);
  await decisions[0].route.fulfill({ status: 409, json: {} });
  await page.waitForTimeout(50);
  assert.deepEqual(await buttons.allTextContents(), questions.gemini.choices.map(choice => choice.label));
  assert.equal(await notice.isVisible(), false);

  await settled(page);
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

const box = page => page.locator("#approvals .approval-text");
// The boxes at which the keyboard stops: those with something to scroll.
const scrolling = page => page.locator('#approvals .approval-text[tabindex="0"]');
const cardFits = page => page.locator("#approvals").evaluate(node => node.scrollHeight <= node.clientHeight + 1);

// The same parts as nodes, called straight from the module that owns them (approvals/ui-approvals.js). The card of a
// request and the answered line build them from there, and the parts take no word about what is cut.
test("partNodes takes the parts alone, and gives the first one and each long one a box", async () => {
  const { page } = await open("claude");
  const shape = list => page.evaluate(async parts => {
    const { partNodes } = await import("/approvals/ui-approvals.js");
    return partNodes(parts).map(node => ({ tag: node.tagName, class: node.className, text: node.textContent,
      inside: [...node.querySelectorAll("*")].map(child => `${child.tagName}.${child.className}`) }));
  }, list);
  assert.deepEqual(await shape([{ name: "Command", text: "ls -l" }, { name: "Folder", text: "/srv/demo" }]), [
    { tag: "DIV", class: "approval-part", text: "Commandls -l", inside: ["P.approval-name", "PRE.approval-text"] },
    { tag: "P", class: "approval-detail", text: "Folder: /srv/demo", inside: [] },
  ]);
  assert.deepEqual(await shape([{ name: "Long", text: "c".repeat(81) }]),
    [{ tag: "DIV", class: "approval-part", text: `Long${"c".repeat(81)}`,
      inside: ["P.approval-name", "PRE.approval-text"] }]);
  // The parts are all it takes. It once took a second word about what is cut and never read it, and a caller that gives
  // such a word again changes nothing a person sees, so the number of words is the one thing that says it is gone.
  assert.equal(await page.evaluate(async () => (await import("/approvals/ui-approvals.js")).partNodes.length), 1);
  await page.close();
});

test("the first part and each long one have a box, the others a line, and all of it is inert", async () => {
  const { page, emit, cards } = await open("claude");
  const markup = "<img src=x onerror=\"window.ran = true\">";
  const parts = [command("ls"), { name: "Short", text: "a".repeat(80) }, { name: "Long", text: "b".repeat(81) },
    { name: "Two", text: `${markup}\n  indented` }, { name: "Note", text: markup }, { name: "Empty", text: "" }];
  await emit([request(parts)]);
  assert.deepEqual(await cards.locator(".approval-name").allTextContents(), [ASKS, "Long", "Two"]);
  assert.deepEqual(await box(page).allTextContents(), ["ls", "b".repeat(81), `${markup}\n  indented`]);
  assert.deepEqual(await cards.locator(".approval-detail").allTextContents(),
    [`Short: ${"a".repeat(80)}`, `Note: ${markup}`, "Empty: "]);
  assert.deepEqual(await cards.evaluate(card => [card.querySelectorAll("img").length, window.ran]), [0, undefined]);
  // Nothing to scroll: the keyboard passes the box.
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
    const details = [{ name: "Description", text: "Print the steps" }, { name: "Folder", text: "/srv/demo" }];
    for (const [name, text, others] of [["script", script, details], ["line", longLine, details],
      ["script-alone", script, []], ["line-alone", longLine, []]]) {
      const { page, emit, buttons } = await open("claude", viewport, options);
      await emit([request([command(text), ...others])]);
      // The wide page has room for the whole long line; everywhere else the box is too low for its text.
      const scrolls = !(view === "desktop" && text === longLine);
      if (scrolls) await scrolling(page).waitFor();
      assert.equal(await box(page).evaluate(node => node.scrollHeight > node.clientHeight + 1), scrolls, name);
      assert.equal(await scrolling(page).count(), scrolls ? 1 : 0, name);
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/request-${view}-${name}.png` });
      const strip = await page.locator("#approvals").boundingBox();
      for (const button of await buttons.all()) {
        const place = await button.boundingBox();
        assert.ok(place.y >= strip.y && place.y + place.height <= strip.y + strip.height + 1, `${name}: in sight`);
        assert.ok(place.height >= 44, "a finger can hit it");
      }
      assert.equal(await page.locator("#approvals").evaluate(node => node.scrollTop), 0);
      const place = await box(page).boundingBox();
      const foot = await page.locator("#approvals .approval-foot").boundingBox();
      assert.ok(place.y >= strip.y && place.y + place.height <= foot.y + 1, `${name}: the box ends above the buttons`);
      // With one part the whole card is in sight. The short lines below a full box have their own test below.
      if (!others.length) assert.ok(await cardFits(page), name);
      assert.ok(strip.height <= viewport.height * .5 + 1, "half of what is visible at most");
      assert.deepEqual(await page.evaluate(() => ["html", "#approvals", ".approval-text"].map(selector => {
        const node = document.querySelector(selector);
        return node.scrollWidth <= node.clientWidth;
      })), [true, true, true], "no sideways scroll");
      if (scrolls) {
        const attributes = ["tabindex", "role", "aria-label"];
        assert.deepEqual(await box(page).evaluate((node, names) => names.map(at => node.getAttribute(at)), attributes),
          ["0", "region", ASKS]);
        await box(page).focus();
        await page.keyboard.press("End");
        await page.waitForFunction(() => {
          const node = document.querySelector(".approval-text");
          return node.scrollTop > 0 && node.scrollTop + node.clientHeight >= node.scrollHeight - 1;
        });
      }
      if (others.length) {
        await page.locator("#approvals").evaluate(node => { node.scrollTop = node.scrollHeight; });
        const last = await page.locator("#approvals .approval-detail").last().boundingBox();
        const buttonsAt = await page.locator("#approvals .approval-foot").boundingBox();
        assert.ok(last.y >= strip.y && last.y + last.height <= buttonsAt.y + 1, `${name}: the last line can be read`);
      }
      await page.close();
    }
  });
}

// The short lines below a box take their room from the box (approvals.css): on a phone the whole card of a long command
// stands in the strip without a scroll of it.
const twoRows = "Print what each step of the script does and where each one writes";
test("phone: a long command with short lines below the box shows the whole card", async () => {
  // How many rows of text stand in an element: its own height over the height of one row.
  const room = page => page.evaluate(() => {
    const rows = node => {
      const style = getComputedStyle(node);
      return (node.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom))
        / parseFloat(style.lineHeight);
    };
    return { box: rows(document.querySelector("#approvals .approval-text")),
      lines: [...document.querySelectorAll("#approvals .approval-detail")].map(rows) };
  });
  for (const [name, others, shortLines] of [
    ["a description of two rows and a folder",
      [{ name: "Description", text: twoRows }, { name: "Folder", text: "/srv/demo" }], [2, 1]],
    ["one part", [], []],
  ]) {
    const { page, emit, buttons } = await open("claude", { width: 390, height: 844 });
    await emit([request([command(script), ...others])]);
    await scrolling(page).waitFor();
    const space = await room(page);
    assert.deepEqual(space.lines.map(count => Math.round(count)), shortLines, name);
    // One part keeps all the rows of the box that is left; short lines below it take their room from it.
    assert.equal(space.box >= 14, !shortLines.length, `${name}: ${space.box} rows of the box`);
    assert.ok(await cardFits(page), `${name}: the strip does not scroll`);
    const strip = await page.locator("#approvals").boundingBox();
    const foot = await page.locator("#approvals .approval-foot").boundingBox();
    assert.ok(strip.height <= 844 * .5 + 1, name);
    for (const line of await page.locator("#approvals .approval-detail").all()) {
      const place = await line.boundingBox();
      assert.ok(place.y >= strip.y && place.y + place.height <= foot.y + 1, `${name}: above the buttons`);
    }
    for (const button of await buttons.all()) {
      const place = await button.boundingBox();
      assert.ok(place.y >= strip.y && place.y + place.height <= strip.y + strip.height + 1, `${name}: in sight`);
      assert.ok(place.height >= 44, "a finger can hit it");
    }
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/short-lines-${shortLines.length}.png` });
    await page.close();
  }
});

for (const [view, viewport] of [["phone", { width: 390, height: 844 }], ["desktop", { width: 1280, height: 800 }]]) {
  test(`${view}: a long command of Gemini wraps in its box, and the whole of it is there`, async () => {
    const { page, emit, buttons } = await open("gemini", viewport);
    const text = [`   ${longLine}`, `   ${"unbroken".repeat(40)}`, "     indented", "   the end"].join("\n");
    await emit([{ ...questions.gemini, parts: [command(text)] }]);
    await scrolling(page).waitFor();
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/gemini-${view}.png` });
    assert.equal(await box(page).textContent(), text);
    const seen = await box(page).evaluate(node => {
      const range = document.createRange();
      range.selectNodeContents(node);
      const place = node.getBoundingClientRect();
      const style = getComputedStyle(node);
      return {
        fits: node.scrollWidth <= node.clientWidth,
        inside: [...range.getClientRects()].every(row => row.left >= place.left - 1 && row.right <= place.right + 1),
        rows: (node.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom))
          / parseFloat(style.lineHeight),
      };
    });
    assert.deepEqual([seen.fits, seen.inside], [true, true], "no sideways overflow");
    assert.ok(await cardFits(page), "the card itself does not scroll");
    if (view === "phone") {
      assert.ok(seen.rows >= 14, `${seen.rows} rows`);
      const [allowAt, denyAt] = [await buttons.first().boundingBox(), await buttons.last().boundingBox()];
      assert.ok(Math.abs(allowAt.width - denyAt.width) <= 1, "two buttons of the same width");
      assert.ok(Math.abs(allowAt.y - denyAt.y) <= 1 && denyAt.x >= allowAt.x + allowAt.width, "in one row");
    }
    await page.close();
  });
}

test("phone: a shortened command with short lines shows the whole card", async () => {
  const { page, emit } = await open("claude", { width: 390, height: 844 });
  await emit([request([command(script), { name: "Description", text: twoRows },
    { name: "Folder", text: "/srv/demo" }], { cut: true, choices: [deny] })]);
  await scrolling(page).waitFor();
  assert.ok(await cardFits(page), "the strip does not scroll");
  const line = await page.locator("#approvals .approval-detail").last().boundingBox();
  const foot = await page.locator("#approvals .approval-foot").boundingBox();
  assert.ok(line.y + line.height <= foot.y + 1, "the last line ends above the buttons");
  await page.close();
});

test("the keyboard stops at the box only while the size of the window makes it scroll", async () => {
  const { page, emit } = await open("claude", { width: 390, height: 844 });
  await emit([request([command(script.split("\n").slice(0, 18).join("\n"))])]);
  await scrolling(page).waitFor();
  await page.setViewportSize({ width: 2560, height: 1440 });
  await scrolling(page).waitFor({ state: "detached" });
  assert.equal(await box(page).getAttribute("role"), null);
  await page.setViewportSize({ width: 390, height: 500 });
  await scrolling(page).waitFor();
  await page.close();
});

test("a card leaves the end of the chat in sight, and moves nobody who reads further up", async () => {
  const { page, emit } = await open("claude", { width: 390, height: 844 });
  const long = Array.from({ length: 30 }, (_, index) => ({ id: `m${index}`, kind: "message", role: "assistant",
    text: `message ${index}`, timestamp: 100 + index }));
  const history = page.locator("#history");
  const left = () => history.evaluate(node => node.scrollHeight - node.scrollTop - node.clientHeight);
  await emit([], { events: long });
  await emit([request([command(script)])], { events: long });
  await scrolling(page).waitFor();
  assert.ok(await left() < 4, "the last message is over the card");
  await emit([], { events: long });
  await history.evaluate(node => { node.scrollTop = 40; });
  await emit([request([command(script)])], { events: long });
  assert.equal(await history.evaluate(node => node.scrollTop), 40);
  await page.close();
});

test("a request that is not all there can only be denied", async () => {
  const { page, emit, cards, buttons, notice } = await open("claude", { width: 390, height: 844 });
  await emit([request([command(script)], { cut: true, choices: [deny] })]);
  assert.deepEqual(await buttons.allTextContents(), ["Deny"]);
  assert.equal(await cards.locator(".approval-cut").textContent(),
    "Not all of it can be shown here, so it cannot be allowed here. Read it in the terminal.");
  assert.equal(await notice.isVisible(), false);
  // The last line of the text says how much there was, and the sentence at the top takes its room from the box.
  const shortened = `${script}\n[shortened: 420 lines, 21000 characters in all]`;
  await emit([request([command(shortened)], { cut: true, choices: [deny] })]);
  await scrolling(page).waitFor();
  assert.equal(await box(page).textContent(), shortened);
  assert.ok(await cards.locator(".approval-cut").isVisible() && await cardFits(page));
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
  await scrolling(page).nth(1).waitFor();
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
  assert.deepEqual(await heads(page).allTextContents(), [`Allowed once: ${markup}`, "Denied: git push",
    "Expired: git push", "Not sure it arrived: git push"]);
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
    [true, "", "Nobody answered on the page in time. The terminal still asks."], [true, "", "Look in the terminal."]]);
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
