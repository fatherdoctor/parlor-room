// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = "http://localhost";
const sessions = ["claude", "codex", "gemini"].map(provider => ({
  id: `${provider}-session`, label: `${provider} chat`, provider, send: true, approvals: false,
}));
const context = {
  project: "demo-project", branch: "feature/example", model: "example-model-1", effort: "high",
  permission_mode: "ask every time",
};

const { serveApp } = require("./web_source.js");

// The page gets event streams that the test drives: no snapshot arrives until the test sends one.
async function openPage(browser, viewport) {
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
  await page.route(`${origin}/**`, route => {
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") return route.fulfill({ json: { sessions } });
    if (file === "/api/sessions/summary") return route.fulfill({ json: { sessions: {} } });
    return serveApp(route, file);
  });
  await page.goto(`${origin}/#s=${sessions[0].id}`); // Of several chats none opens by itself.
  await page.waitForFunction(() => window.testStream);
  return page;
}

async function emit(page, extra) {
  await page.evaluate(snapshot => window.testEmit("snapshot", snapshot),
    { status: "Ready", send: true, generation: "test-generation", events: [], pending: [], ...extra });
}

async function open(page, index) {
  if (index > 0) {
    await page.evaluate(() => { window.testStream = null; });
    await page.locator("#session-list button").nth(index).click();
    await page.waitForFunction(() => window.testStream);
  }
}

const box = locator => locator.boundingBox();
const center = rect => rect.y + rect.height / 2;

async function layout(page) {
  return {
    events: await page.locator("#events").evaluate(node => {
      const { left, right } = node.getBoundingClientRect(), style = getComputedStyle(node);
      return { left: left + parseFloat(style.paddingLeft), right: right - parseFloat(style.paddingRight) };
    }),
    footer: await box(page.locator(".conversation-footer")),
    composer: await box(page.locator("#composer")),
    chips: await box(page.locator("#composer-context")),
    keys: await page.locator("#composer-context li").evaluateAll(items => items.map(item => item.dataset.key)),
  };
}

test("desktop: one column, the chips under the composer, the same layout for every provider", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openPage(browser, { width: 1280, height: 800 });
    const layouts = [];
    for (const [index] of sessions.entries()) {
      await open(page, index);
      await emit(page, { context });
      await page.waitForFunction(() => document.querySelectorAll("#composer-context li").length === 5);
      layouts.push(await layout(page));
    }
    for (const result of layouts) {
      assert.deepEqual(result.keys, ["project", "branch", "model", "effort", "permission_mode"]);
      // The transcript and the footer share one column; the chips sit inside it, under the box.
      assert.deepEqual([result.events.left, result.events.right], [result.composer.x, result.composer.x + result.composer.width]);
      assert.ok(result.chips.y >= result.composer.y + result.composer.height, "the chips are under the box");
      assert.ok(result.chips.x >= result.composer.x
        && result.chips.x + result.chips.width <= result.composer.x + result.composer.width + 0.5);
    }
    assert.deepEqual(layouts[1], layouts[0]);
    assert.deepEqual(layouts[2], layouts[0]);

    // A provider that gives fewer details shows fewer chips in the same place: one row instead of two, with the
    // same start and the same bottom edge.
    await emit(page, { context: { model: "example-model-2" } });
    await page.waitForFunction(() => document.querySelectorAll("#composer-context li").length === 1);
    const fewer = await layout(page);
    assert.deepEqual(fewer.keys, ["model"]);
    const bottom = rect => rect.y + rect.height;
    assert.deepEqual([fewer.chips.x, bottom(fewer.chips)], [layouts[0].chips.x, bottom(layouts[0].chips)]);
    assert.equal(await page.locator('#composer-context li[data-key="model"] .chip-value').textContent(),
      "example-model-2");

    // The rail heading sits on the line of the chat title.
    const title = await box(page.locator("#session-title"));
    const mark = await box(page.locator(".wordmark"));
    assert.ok(Math.abs(center(title) - center(mark)) <= 1, `title ${center(title)}, rail ${center(mark)}`);
  } finally {
    await browser.close();
  }
});

test("desktop: the composer box grows with the text and stops at its cap", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openPage(browser, { width: 1280, height: 800 });
    await emit(page, { context });
    const input = page.locator("#message");
    await input.fill("One line");
    const one = (await box(input)).height;
    await input.fill("Line\n".repeat(4));
    const five = (await box(input)).height;
    assert.ok(five > one * 2, `one line ${one}, five lines ${five}`);
    await input.fill("Line\n".repeat(60));
    const capped = (await box(input)).height;
    assert.ok(capped <= Math.min(800 * 0.4, 18 * 16) + 0.5, `capped at ${capped}`);
    assert.ok(await input.evaluate(el => el.scrollHeight > el.clientHeight), "the rest scrolls inside the box");
    // The chips stay under the grown box.
    const composer = await box(page.locator("#composer"));
    const chips = await box(page.locator("#composer-context"));
    assert.ok(chips.y >= composer.y + composer.height);
  } finally {
    await browser.close();
  }
});

test("phone: the chips stay hidden so the composer keeps its space", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openPage(browser, { width: 390, height: 844 });
    await emit(page, { context });
    await page.waitForFunction(() => document.querySelectorAll("#composer-context li").length === 5);
    assert.equal(await page.locator("#composer-context").isVisible(), false);
  } finally {
    await browser.close();
  }
});
