// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The place of the delivery mark: half on the lower right edge of the bubble, without any height of its own.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const session = { id: "demo", label: "Demo chat", provider: "claude", kind: "session", send: true };
const texts = ["Yes", `${"A long line for a narrow page. ".repeat(12)}End`];
const saidAt = timestamp => (id, role, text) => ({ id, kind: "message", role, text, timestamp });

async function open(browser, width, colorScheme) {
  const page = await browser.newPage({ viewport: { width, height: 800 }, isMobile: width < 700, hasTouch: width < 700, colorScheme });
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.testStream = this;
      }

      close() {}
    };
  });
  let lost = false;
  await page.route(`${origin}/**`, route => {
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") return route.fulfill({ json: { sessions: [session] } });
    if (file === "/api/send") return lost ? route.abort() : route.fulfill({ json: { ok: true, delivery: "pending" } });
    return serveApp(route, file);
  });
  await page.goto(origin);
  await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
  const emit = events => page.evaluate(data => window.testStream.dispatchEvent(new MessageEvent("snapshot",
    { data: JSON.stringify(data) })), { status: "Connected", send: true, generation: "demo", pending: [], events });
  return { page, emit, fail() { lost = true; } };
}

// The last message of the person with this text.
const measure = (page, text) => page.locator(".message.user").filter({ hasText: text }).last().evaluate(row => {
  const box = node => node && (({ left, right, top, bottom, width, height }) => ({ left, right, top, bottom, width, height }))(node.getBoundingClientRect());
  const copy = row.querySelector(".copy");
  const lines = document.createRange();
  lines.selectNodeContents(copy);
  const sign = row.querySelector(".receipt .sign");
  return { row: box(row), bubble: box(row.querySelector(".body")), sign: box(sign), word: box(row.querySelector(".receipt .again")),
    lines: [...lines.getClientRects()].map(({ right, bottom }) => ({ right, bottom })),
    next: row.nextElementSibling && row.nextElementSibling.getBoundingClientRect().top - row.getBoundingClientRect().bottom,
    page: document.documentElement.scrollWidth };
});

function checkSign({ bubble, sign, lines }, name) {
  assert.ok(sign.width >= 16 && sign.width <= 20 && sign.height === sign.width, `${name}: ${sign.width} px`);
  assert.ok(Math.abs(sign.top + sign.height / 2 - bubble.bottom) <= 1, `${name}: half in and half out`);
  assert.ok(sign.right < bubble.right && sign.right > bubble.right - 24 && sign.left > bubble.left, `${name}: at the right edge`);
  // The text keeps clear of the ring of 2 px too.
  for (const line of lines) assert.ok(line.right <= sign.left - 2 || line.bottom <= sign.top - 2 + 1, `${name}: a line reaches ${line.bottom}, the mark starts at ${sign.top}`);
}

for (const width of [360, 412, 1280]) {
  for (const scheme of ["dark", "light"]) {
    test(`at ${width} px, ${scheme}, the mark lies on the edge of the bubble and adds no height`, async () => {
      const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
      try {
        const { page, emit, fail } = await open(browser, width, scheme);
        // A sent message has no time yet. On a wide page a time has a column of its own, which changes the lines of the text.
        const said = saidAt(width < 700 ? 1797724800 : null);
        const events = [];
        for (const [index, text] of texts.entries()) {
          events.push(said(`old-${index}`, "user", text), said(`answer-${index}`, "assistant", "Good."));
        }
        await emit(events);
        const plain = [];
        for (const text of texts) plain.push(await measure(page, text));
        for (const [index, text] of texts.entries()) {
          await page.locator("#message").fill(text);
          const answered = page.waitForResponse(`${origin}/api/send`);
          await page.locator("#send").click();
          await answered;
          await page.locator('.receipt[data-word="Sent"]').waitFor({ state: "attached" });
          const sent = await measure(page, text);
          checkSign(sent, `sent, ${index}`);
          assert.ok(Math.abs(sent.row.height - plain[index].row.height) <= .5, `sent: ${sent.row.height} px, without a mark ${plain[index].row.height} px`);

          events.push(said(`new-${index}`, "user", text), said(`next-${index}`, "assistant", "Good."));
          await emit(events);
          await page.waitForFunction(count => document.querySelectorAll('.receipt[data-word="Received"]').length === count, index + 1);
          const received = await measure(page, text);
          checkSign(received, `received, ${index}`);
          assert.ok(Math.abs(received.row.height - plain[index].row.height) <= .5, `received: ${received.row.height} px`);
          assert.ok(Math.abs(received.next - plain[index].next) <= .5, "the space to the next message is the same");
        }
        fail();
        await page.locator("#message").fill("Lost");
        await page.locator("#send").click();
        await page.locator('.receipt[data-word="Not sure"]').waitFor();
        const lost = await measure(page, "Lost");
        checkSign(lost, "not sure");
        assert.ok(lost.word.top >= lost.bubble.bottom - 1 && lost.word.height > 0, "the words stand below the bubble");
        assert.ok(lost.page <= width, "the page does not scroll sideways");
      } finally {
        await browser.close();
      }
    });
  }
}
