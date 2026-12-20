// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = "http://localhost";
const session = { id: "test-session", label: "Test session", send: true };
const ready = { status: "Ready", send: true, generation: "test-generation", events: [] };

const { serveApp } = require("./web_source.js");

// The page gets an event stream that the test drives: no snapshot arrives until the test sends one.
async function openPage(browser, width = 390) {
  const page = await browser.newPage({ viewport: { width, height: 844 }, isMobile: width < 700, hasTouch: width < 700,
    permissions: ["clipboard-read", "clipboard-write"] });
  await page.addInitScript(() => {
    window.SpeechRecognition = class {
      processLocally = false;
      start() { window.recognizer = this; }
      abort() { this.aborted = true; }
    };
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
    if (file === "/api/sessions") return route.fulfill({ json: { sessions: [session, { ...session, id: "second", label: "Second" }] } });
    if (["/api/send", "/api/control"].includes(file)) return sends.push({ file, body: route.request().postDataJSON(), route });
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

test("a draft stranded by a new generation shows why on a 360 px phone and sends after one press, with no reload", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page, sends, input } = await openPage(browser, 360);
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), ready);
    await input.tap();
    await page.keyboard.type("Typed before the blip");
    // The terminal drops out for a moment and comes back: the live view gets a new generation.
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot),
      { status: "Terminal unavailable.", send: false, generation: "other-generation", events: [] });
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), { ...ready, generation: "new-generation" });
    // The notice or the activity line carries it, whichever does not already show the same text.
    const reason = page.locator("#notice:visible, #activity-status:visible");
    assert.equal(await reason.count(), 1);
    assert.match(await reason.textContent(), /The session changed after you typed this/);
    const box = await reason.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= 360, "the reason fits the phone width");

    // Playwright will not tap a button marked aria-disabled; a person can, so the tap is forced.
    await page.locator("#send").tap({ force: true });
    assert.equal(sends.length, 0);
    assert.match(await page.locator("#notice").textContent(), /Press Send again/);
    assert.equal(await page.locator("#send").getAttribute("aria-disabled"), null);
    await page.locator("#send").tap();
    await waitForSends(sends, 1);
    assert.deepEqual(sends[0].body, { session: session.id, text: "Typed before the blip", generation: "new-generation" });
    await sends[0].route.fulfill({ status: 204 });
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

for (const width of [390, 1280]) {
  test(`session drafts, voice, paste and turn controls at ${width}px`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const { page, sends, input } = await openPage(browser, width);
      const emit = extra => page.evaluate(snapshot => window.testEmit("snapshot", snapshot), { ...ready, ...extra });
      const press = selector => width === 390 ? page.locator(selector).tap() : page.locator(selector).click();
      const switchTo = async id => {
        if (width === 390) await press("#open-sessions");
        await press(`${width === 390 ? "#mobile-session-list" : "#session-list"} [data-session="${id}"]`);
        await emit({});
      };
      const submit = async (selector, file, status, text) => {
        const index = sends.length;
        if (selector === "Enter") await input.press("Enter");
        else await press(selector);
        await waitForSends(sends, index + 1);
        assert.equal(sends[index].file, file);
        assert.deepEqual(sends[index].body, { session: session.id, text, generation: ready.generation });
        await sends[index].route.fulfill({ status });
        await page.waitForFunction(() => document.querySelector("#message").placeholder !== "Sending…");
        const after = await field(page);
        assert.equal(after.focused, status !== 204 || width === 1280);
        assert.equal(after.value, status === 204 ? "" : text);
        assert.equal(await page.locator("#voice").isVisible(), status === 204);
        if (width === 390 && status === 204) {
          const box = await page.locator("#composer").boundingBox();
          assert.ok(box.y + box.height > 790 && box.y + box.height <= 844);
        }
      };
      await emit({});
      await page.locator("#voice").waitFor();
      await input.focus();
      await page.keyboard.type("Keyboard");
      assert.equal(await page.locator("#voice").isVisible(), false);
      assert.equal(await page.locator("#send").getAttribute("aria-label"), "Send");
      await switchTo("second");
      await press("#voice");
      await switchTo(session.id);
      await page.evaluate(() => window.recognizer.onresult({ resultIndex: 0, results: [[{ transcript: "Late" }]] }));
      assert.equal(await input.inputValue(), "Keyboard");
      await submit("Enter", "/api/send", 204, "Keyboard");
      await emit({ status: "Working", controls: { active: true, stop: "fixture-stop" } });
      await press("#voice");
      assert.equal(await page.evaluate(() => window.recognizer.processLocally), true);
      await page.evaluate(() => window.recognizer.onresult({ resultIndex: 0, results: [[{ transcript: "Voice draft" }]] }));
      assert.equal(await input.inputValue(), "Voice draft");
      assert.equal(await page.locator("#send").getAttribute("aria-label"), "Send");
      assert.equal(await page.locator("#stop-turn").isVisible(), true);
      assert.equal(await page.locator("#queue").count(), 0);
      await submit("#send", "/api/send", 503, "Voice draft");
      await submit("#send", "/api/send", 204, "Voice draft");
      assert.equal(await page.locator(".message.sent").filter({ hasText: "Voice draft" }).count(), 1);
      await page.evaluate(() => navigator.clipboard.writeText("Pasted"));
      await input.press("Control+V");
      assert.equal(await input.inputValue(), "Pasted");
      await submit("#send", "/api/send", 503, "Pasted");
      await submit("#send", "/api/send", 204, "Pasted");
      await press("#stop-turn");
      await waitForSends(sends, 6);
      assert.equal(sends[5].file, "/api/control");
      assert.equal(sends[5].body.action, "stop");
      await sends[5].route.fulfill({ status: 204 });
    } finally {
      await browser.close();
    }
  });
}
