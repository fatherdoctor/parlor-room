// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = "http://localhost";
const session = { id: "test-session", label: "Test session", send: true };
const ready = { status: "Ready", send: true, generation: "test-generation", events: [] };

const { serveApp } = require("./web_source.js");

// The page gets an event stream that the test drives: no snapshot arrives until the test sends one.
async function openPage(browser) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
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
    // Record every attribute write on the field once the person starts to type.
    window.fieldWrites = [];
    document.addEventListener("focusin", () => {
      const field = document.querySelector("#message");
      new MutationObserver(records => window.fieldWrites.push(...records.map(record => record.attributeName)))
        .observe(field, { attributes: true });
    }, { once: true });
  });
  const sends = [];
  await page.route(`${origin}/**`, route => {
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") return route.fulfill({ json: { sessions: [session] } });
    if (file === "/api/send") return sends.push({ body: route.request().postDataJSON(), route });
    return serveApp(route, file);
  });
  await page.goto(origin);
  await page.waitForFunction(() => window.testStream);
  return { page, sends, input: page.locator("#message") };
}

async function field(page) {
  return page.evaluate(() => {
    const input = document.querySelector("#message");
    return {
      value: input.value, disabled: input.disabled, focused: document.activeElement === input,
      start: input.selectionStart, end: input.selectionEnd,
    };
  });
}

async function waitForSends(sends, count) {
  while (sends.length < count) await new Promise(resolve => setTimeout(resolve, 10));
}

test("a tap types while connecting, and connection changes and refreshes keep text, focus and selection", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page, input } = await openPage(browser);
    assert.equal((await field(page)).disabled, false);
    assert.equal(await page.locator("#send").isDisabled(), true);
    await input.tap();
    assert.equal((await field(page)).focused, true);
    await page.keyboard.type("Spoken words");
    await input.evaluate(el => el.setSelectionRange(0, 6));
    const typed = { value: "Spoken words", disabled: false, focused: true, start: 0, end: 6 };
    assert.deepEqual(await field(page), typed);

    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), ready);
    assert.deepEqual(await field(page), typed);
    assert.equal(await page.locator("#send").isDisabled(), false);

    await page.evaluate(() => window.testStream.dispatchEvent(new Event("error")));
    await page.waitForFunction(() => document.querySelector("#send").getAttribute("aria-disabled") === "true");
    assert.deepEqual(await field(page), typed);

    const refreshed = { ...ready, events: [{ id: "a1", role: "assistant", text: "Earlier reply", timestamp: 1 }] };
    for (let round = 0; round < 3; round += 1) {
      await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), refreshed);
    }
    assert.deepEqual(await field(page), typed);
    await page.evaluate(() => { window.fieldWrites = []; });
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), refreshed);
    await page.evaluate(() => window.testEmit("heartbeat", {}));
    assert.deepEqual(await page.evaluate(() => window.fieldWrites), []);
  } finally {
    await browser.close();
  }
});

test("text typed during a delayed send survives the reply and a failed delivery", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page, sends, input } = await openPage(browser);
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), ready);
    await input.tap();
    await page.keyboard.type("First message");
    await input.press("Enter");
    await waitForSends(sends, 1);
    assert.deepEqual(sends[0].body, { session: session.id, text: "First message", generation: ready.generation });

    // The request is still open: the field stays usable and the Send button carries the block.
    const sending = await field(page);
    assert.deepEqual(sending, { value: "", disabled: false, focused: true, start: 0, end: 0 });
    assert.equal(await page.locator("#send").isDisabled(), true);
    await page.keyboard.type("Next thought");
    await input.evaluate(el => el.setSelectionRange(5, 12));
    await sends[0].route.fulfill({ status: 204 });
    await page.waitForFunction(() => document.querySelector("#message").placeholder !== "Sending…");
    const next = { value: "Next thought", disabled: false, focused: true, start: 5, end: 12 };
    assert.deepEqual(await field(page), next);

    const reply = { ...ready, events: [
      { id: "u1", role: "user", text: "First message", timestamp: 2 },
      { id: "a1", role: "assistant", text: "A delayed reply", timestamp: 3 },
    ] };
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), reply);
    await page.waitForSelector("text=A delayed reply");
    assert.deepEqual(await field(page), next);

    await input.press("Enter");
    await waitForSends(sends, 2);
    await page.keyboard.type("Third");
    await sends[1].route.fulfill({ status: 503 });
    await page.waitForFunction(() => !document.querySelector("#draft-recovery").hidden);
    assert.equal((await field(page)).value, "Third");
    assert.equal(await page.locator("#recovered-drafts li").textContent(), "Next thought");

    await input.fill("");
    await page.keyboard.type("Fourth");
    await input.press("Enter");
    await waitForSends(sends, 3);
    await sends[2].route.fulfill({ status: 503 });
    await page.waitForFunction(() => document.querySelector("#message").value === "Fourth");
    assert.equal((await field(page)).focused, true);
  } finally {
    await browser.close();
  }
});
