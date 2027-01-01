// Run with Playwright and Chromium. SHOTS optionally saves the review views.
const assert = require("node:assert/strict");
const { before, after, test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");
const fixtures = require("./fixtures/questions.json");

const origin = "http://localhost";
const sessions = ["demo", "other"].map((id, index) => ({
  id, label: ["Rivet", "Moss"][index], provider: "claude", kind: "session", send: true, approvals: true,
}));
const openStatus = "A question is open in the terminal.";
const textFixture = fixtures["form-each-type"].entry;
let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH }); });
after(() => browser?.close());

async function open(t, options) {
  const context = await browser.newContext(options);
  t.after(() => context.close());
  const page = await context.newPage();
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor(address) {
        super();
        window.testStream = this;
        this.address = address;
      }

      close() {}
    };
  });

  const decisions = [];
  await context.route("https://notes.example.test/**", route => route.fulfill({ body: "A note" }));
  await page.route(`${origin}/**`, route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/sessions") return route.fulfill({ json: { sessions } });
    if (path === "/api/decision") return decisions.push({ body: route.request().postDataJSON(), route });
    return serveApp(route, path);
  });
  await page.goto(`${origin}/#s=demo`);
  await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);

  const emit = (entry, extra) => page.evaluate(snapshot => window.testStream.dispatchEvent(
    new MessageEvent("snapshot", { data: JSON.stringify(snapshot) })),
  { status: entry ? openStatus : "Connected", send: true, generation: "demo",
    events: [], pending: entry ? [entry] : [], ...extra });
  const card = page.locator("#approvals article");
  const pick = decision => card.locator(`[data-decision="${decision}"]`);
  async function reply(index, status, json) {
    await decisions[index].route.fulfill({ status, json });
  }
  async function sent(count) {
    const end = Date.now() + 5000;
    while (decisions.length < count && Date.now() < end) await page.waitForTimeout(20);
    assert.equal(decisions.length, count);
    return decisions[count - 1].body;
  }
  return { page, context, emit, card, pick, sent, reply, decisions };
}

const settled = page => page.waitForTimeout(1050);

async function fill(card, entry, values) {
  const groups = card.locator("fieldset");
  assert.equal(await groups.count(), entry.fields?.length ?? 0);
  for (const [index, field] of (entry.fields ?? []).entries()) {
    const group = groups.nth(index);
    const value = values[field.name];
    assert.ok((await group.locator("legend").textContent()).includes(field.label));
    if (field.type === "choice" || field.type === "choices") {
      const inputs = group.locator(field.type === "choice" ? '[type="radio"]' : '[type="checkbox"]');
      assert.equal(await inputs.count(), field.options.length + Number(Boolean(field.other)));
      assert.equal(await group.locator(":checked").count(), 0);
      for (const [index, option] of field.options.entries()) {
        if ([value].flat().includes(option.value)) await inputs.nth(index).check();
      }
    } else if (field.type === "boolean") {
      assert.equal(await group.getByRole("checkbox").isChecked(), false);
      await group.getByRole("checkbox").setChecked(value);
    } else {
      const input = group.locator("input");
      assert.equal(await input.inputValue(), String(field.default ?? ""));
      await input.fill(String(value));
    }
  }
}

for (const [name, { entry, values }] of Object.entries(fixtures)) {
  test(name, async t => {
    const { page, context, emit, card, pick, sent, reply, decisions } = await open(t);
    await emit(entry);
    assert.equal(await card.locator("strong").textContent(), entry.kind === "plan" ? "Plan" : "Question");
    assert.deepEqual(await card.locator("[data-decision]").evaluateAll(nodes => nodes.map(node => node.dataset.decision)),
      entry.choices.map(choice => choice.id));
    if (entry.parts) assert.equal(await card.locator("pre").first().textContent(), entry.parts[0].text);
    const decision = entry.choices[0].id;
    const action = pick(decision);
    if (entry.link) {
      assert.ok((await card.textContent()).includes(entry.link.address));
      assert.ok((await card.textContent()).includes(entry.link.host));
      assert.equal(await action.getAttribute("href"), entry.link.address);
      await action.evaluate(node => node.click());
      assert.equal(context.pages().length, 1);
      assert.equal(decisions.length, 0);
    }
    await fill(card, entry, values);
    await settled(page);
    if (entry.link) {
      const opened = context.waitForEvent("page");
      await action.click();
      const tab = await opened;
      await tab.waitForLoadState();
      assert.equal(tab.url(), entry.link.address);
      assert.equal(await tab.evaluate(() => window.opener), null);
      await action.evaluate(node => node.click());
      assert.equal(context.pages().length, 2);
    } else {
      await action.click({ button: "middle" });
      await page.waitForTimeout(50);
      assert.equal(decisions.length, 0, "the middle button of the mouse answers nothing");
      await action.evaluate(node => { node.click(); node.click(); });
    }
    assert.deepEqual(await sent(1), { session: "demo", id: entry.id, decision, ...(values && { values }) });
    assert.equal(await card.locator("input:enabled, button:enabled, a[aria-disabled=false]").count(), 0);
    await reply(0, 200, { ok: true });
    await card.waitFor({ state: "detached" });
  });
}

for (const [name, { entry, values }, kept] of [
  ["fields without a refusal", fixtures["question-two-choice"], "answer"],
  ["a link that is only shown", fixtures.link, "deny"],
]) {
  test(`one choice: ${name}`, async t => {
    const { page, context, emit, card, pick, sent, reply } = await open(t);
    const only = id => ({ ...entry, choices: entry.choices.filter(choice => choice.id === id) });
    await emit(only(kept === "answer" ? "deny" : "answer"));
    assert.equal(await card.count(), 0, "the other choice alone is no question of this shape");
    assert.match(await page.locator("#notice").textContent(), /^Rivet waits for an answer/);
    await emit(only(kept));
    assert.equal(await card.locator("[data-decision]").count(), 1);
    assert.equal(await card.locator("a").count(), 0);
    if (entry.link) assert.ok((await card.textContent()).includes(entry.link.address));
    else await fill(card, entry, values);
    await settled(page);
    await pick(kept).click();
    assert.deepEqual(await sent(1), { session: "demo", id: entry.id, decision: kept, ...(values && { values }) });
    assert.equal(context.pages().length, 1);
    await reply(0, 200, { ok: true });
    await card.waitFor({ state: "detached" });
  });
}

test("a draft survives redraw, switching chats, a lost connection and a rejection", async t => {
  const { page, emit, card, pick, sent, reply, decisions } = await open(t);
  const source = fixtures["question-one-choice"].entry;
  const markup = "<img src=x onerror=alert(1)>";
  const entry = { ...source, fields: [{ ...source.fields[0], label: markup }] };
  await emit(entry);
  const input = card.getByRole("textbox");
  assert.equal(await card.locator("img").count(), 0);
  assert.ok((await card.textContent()).includes(markup));
  assert.ok(await input.evaluate(node => parseFloat(getComputedStyle(node).fontSize) >= 16));
  await input.fill("My own note");
  await input.press("Enter");
  assert.equal(decisions.length, 0);
  await emit(entry);
  assert.equal(await input.inputValue(), "My own note");
  assert.equal(await input.evaluate(node => document.activeElement === node), true);
  for (const id of ["other", "demo"]) {
    await page.evaluate(id => { location.hash = `s=${id}`; }, id);
    await page.waitForFunction(id => window.testStream.address.endsWith(`session=${id}`), id);
    await emit(id === "demo" ? entry : null);
  }
  assert.equal(await input.inputValue(), "My own note");
  await page.evaluate(() => window.testStream.dispatchEvent(new Event("error")));
  await card.waitFor({ state: "detached" });
  await emit(entry);
  assert.equal(await input.inputValue(), "My own note");
  await settled(page);
  await pick("answer").click();
  assert.deepEqual((await sent(1)).values, { note: { other: "My own note" } });
  const sentence = "The note needs a title.";
  await reply(0, 422, { error: sentence });
  await card.getByText(sentence).waitFor();
  assert.equal(await input.inputValue(), "My own note");
  await input.fill("My note has a title");
  await pick("answer").click();
  assert.deepEqual((await sent(2)).values, { note: { other: "My note has a title" } });
  await reply(1, 200, { ok: true });
  await card.waitFor({ state: "detached" });
  await emit(null);
  await emit(entry);
  assert.equal(await input.inputValue(), "");
});

for (const [status, disappears] of [[409, true], [503, false]]) {
  test(`a decision refused with ${status}`, async t => {
    const { page, emit, card, pick, sent, reply } = await open(t);
    await emit(textFixture);
    await settled(page);
    await pick("answer").click();
    await sent(1);
    await reply(0, status, { error: "The answer did not arrive" });
    await page.locator("#notice").waitFor();
    if (disappears) await card.waitFor({ state: "detached" });
    else {
      assert.equal(await card.count(), 1);
      assert.equal(await pick("answer").isDisabled(), true);
    }
  });
}

test("field changes start the press guard again and unknown fields leave the line of an open question", async t => {
  const { page, emit, card, pick, sent, reply, decisions } = await open(t);
  await emit(textFixture);
  await settled(page);
  const changed = { ...textFixture, fields: [{ ...textFixture.fields[2], label: "Write a new note" }] };
  await emit(changed);
  await pick("answer").evaluate(node => node.click());
  await settled(page);
  assert.equal(decisions.length, 0);
  await pick("answer").click();
  await sent(1);
  await reply(0, 409, { error: "The question closed" });
  await card.waitFor({ state: "detached" });
  await emit({ ...changed, fields: [{ ...changed.fields[0], type: "unknown" }] });
  assert.equal(await card.count(), 0);
  assert.match(await page.locator("#notice").textContent(), /Rivet waits for an answer/);
});

const answeredLines = [
  ["answered", [{ name: "Which note", text: "The one about the shed" }, { name: "How many", text: "Two" }]],
  ["answered", [{ name: "Host", text: fixtures.link.entry.link.host }]],
  ["approved", fixtures.plan.entry.parts],
  ["declined", fixtures["cut-plan"].entry.parts],
].map(([word, parts], index) => ({
  id: `reply-${index}`, word, parts, summary: "A note for the folder", short: parts[0].name, at: index, by: "Pebble",
}));

test("answered lines retain the author and details", async t => {
  const { page, emit } = await open(t);
  await emit(null, { answered: [...answeredLines, { ...answeredLines[0], id: "unknown", word: "unknown" }] });
  const lines = page.locator(".answered");
  assert.equal(await lines.count(), answeredLines.length);
  for (const [index, { by, parts }] of answeredLines.entries()) {
    const line = lines.nth(index);
    assert.match(await line.locator("summary").textContent(), new RegExp(`on the page.*\\(${by}\\)`));
    await line.locator("summary").click();
    for (const part of parts) assert.ok((await line.textContent()).includes(part.text));
  }
});

if (process.env.SHOTS) {
  for (const [size, viewport] of [["phone", { width: 390, height: 844 }], ["desktop", { width: 1280, height: 900 }]]) {
    for (const colorScheme of ["light", "dark"]) {
      test(`review pictures for ${size}, ${colorScheme}`, async t => {
        const { page, emit, card } = await open(t, { viewport, colorScheme, hasTouch: size === "phone" });
        const shot = name => page.screenshot({ path: `${process.env.SHOTS}/${size}-${colorScheme}-${name}.png` });
        const strip = page.locator("#approvals");
        for (const [name, { entry, values }] of Object.entries(fixtures)) {
          await emit(entry);
          await fill(card, entry, values);
          await strip.evaluate(node => { node.scrollTop = 0; });
          await shot(name);
          if (name === "form-each-type") {
            await strip.evaluate(node => { node.scrollTop = node.scrollHeight; });
            await shot("form-lower-fields");
            await strip.evaluate(node => { node.scrollTop = 0; });
          }
        }
        await emit(null, { answered: answeredLines });
        for (const head of await page.locator(".answered summary").all()) await head.click();
        await shot("answered");
      });
    }
  }
}
