// Run with Playwright and Chromium. No real provider or live transcript is used.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const timestamp = 1700000000;
const inertTag = "<script>Example text only</script>";
const toolText = `${"Output line <sample>\\\n".repeat(1500)}${inertTag}\nFinal tool line.`;
const peerText = `**A peer update.**\n\n${inertTag}\n\nThe final peer paragraph.`;
const items = [
  { id: "prompt", role: "user", kind: "message", text: "Explain the result.", timestamp },
  { id: "tool-one", role: "system", kind: "tool", text: toolText, timestamp },
  { id: "tool-two", role: "system", kind: "tool", text: "Second tool output." },
  { id: "peer", role: "system", kind: "peer", direction: "received", text: peerText, timestamp },
  { id: "reply", role: "assistant", kind: "message", text: "**Done.**", timestamp, duration_seconds: 61 },
];

async function openTranscript(browser, options) {
  const page = await browser.newPage(options);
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
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/sessions") {
      return route.fulfill({ json: { sessions: [{ id: "example", label: "Example", provider: "claude" }] } });
    }
    return serveApp(route, path);
  });
  await page.goto(origin);
  // The look brings its own spaces, so a place that is measured before it moves.
  await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
  return page;
}

async function emit(page, events) {
  await page.evaluate(events => window.testStream.dispatchEvent(
    new MessageEvent("snapshot", { data: JSON.stringify({
      status: "Ready", generation: "fixture", send: false, events, pending: [],
    }) })), events);
}

test("desktop actions align with the first line, and one click reveals every tool body", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openTranscript(browser, { viewport: { width: 1280, height: 800 }, colorScheme: "dark" });
    await emit(page, items);
    const tool = page.locator("details.activity").first();
    const reply = page.locator(".message.assistant").first();
    await reply.waitFor();
    assert.match(await reply.locator(".stamp").textContent(), /^Worked for 1m 01s · \d{1,2}:\d{2}(\s[AP]M)?$/);
    assert.match(await tool.locator("summary").textContent(), /Ran 2 tools · got 1 message/);
    assert.equal(await tool.locator(".activity-body").isVisible(), false);
    assert.equal(await page.locator("details.activity").count(), 1);
    assert.equal(await page.locator(".activity script").count(), 0);
    assert.equal(await reply.locator(".message-actions").count(), 0);
    assert.equal(await page.locator(".events").evaluate(node => getComputedStyle(node).rowGap), "22px", "the distance of a room");
    await tool.locator("summary").click();
    const samples = tool.locator(".activity-item code");
    assert.equal(await samples.count(), 2);
    assert.equal(await samples.first().textContent(), toolText);
    assert.equal(await tool.locator("script").count(), 0);
    assert.equal(await samples.nth(1).textContent(), "Second tool output.");
    await emit(page, [...items, { id: "follow-up", role: "assistant", text: "A follow-up." }]);
    await page.getByText("A follow-up.").waitFor();
    assert.equal(await tool.locator(".activity-body").isVisible(), true);
    await tool.locator("summary").click();
    assert.equal(await tool.locator(".activity-body").isVisible(), false);
  } finally {
    await browser.close();
  }
});

test("phone touches open and close a line with the full text of a peer message", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openTranscript(browser, { viewport: { width: 390, height: 844 }, hasTouch: true, colorScheme: "light" });
    await emit(page, items);
    const peer = page.locator("details.activity");
    await peer.locator("summary").tap();
    await peer.getByText("The final peer paragraph.").waitFor();
    assert.equal(await peer.locator("strong").textContent(), "A peer update.");
    assert.equal(await peer.locator("script").count(), 0);
    assert.match(await peer.locator(".activity-body").textContent(), /<script>Example text only<\/script>/);
    await peer.locator("summary").tap();
    assert.equal(await peer.locator(".activity-body").isVisible(), false);
  } finally {
    await browser.close();
  }
});

test("a late sent peer result joins its open row and keeps focus", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openTranscript(browser, { viewport: { width: 1280, height: 800 } });
    const sent = { id: "sent", role: "system", kind: "peer", direction: "sent", call_id: "peer-call",
      text: "Sent message.", timestamp };
    const result = { id: "late-result", role: "system", kind: "tool", tool_result: true, call_id: "peer-call",
      text: `Result: ${inertTag}\nFinal result line.`, summary: "Send failed", failed: true };
    const other = { ...result, id: "other", call_id: "other-call", text: "Unmatched result." };
    await emit(page, [sent, items.at(-1)]);
    const peer = page.locator("details.activity").first();
    const summary = peer.locator("summary");
    await summary.click();
    await summary.focus();
    await emit(page, [sent, items.at(-1), result, other]);
    await peer.getByText("Final result line.", { exact: false }).waitFor();
    assert.match(await summary.textContent(), /1 failed · sent 1 message/);
    assert.equal(await summary.evaluate(node => node === document.activeElement), true);
    assert.equal(await peer.locator("script").count(), 0);
    const tool = page.locator("details.activity").nth(1);
    assert.match(await tool.locator("summary").textContent(), /1 failed · ran 1 tool/);
    await tool.locator("summary").click();
    assert.equal(await tool.getByText("Unmatched result.", { exact: true }).isVisible(), true);
  } finally {
    await browser.close();
  }
});

test("a long transcript preserves the open tool row when another message arrives", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openTranscript(browser, { viewport: { width: 1280, height: 800 } });
    const many = Array.from({ length: 1000 }, (_, index) => [
      { id: `answer-${index}`, role: "assistant", kind: "message", text: "Synthetic reply.", timestamp },
      { id: `tool-${index}`, role: "system", kind: "tool", text: "Synthetic tool output.", timestamp },
      { id: `peer-${index}`, role: "system", kind: "peer", text: "Synthetic peer message.", timestamp },
    ]).flat();
    await emit(page, many);
    const disclosure = page.locator("details.activity").first();
    await disclosure.locator("summary").click();
    assert.equal(await disclosure.locator(".activity-body").isVisible(), true);
    await emit(page, [...many, { id: "arrival", role: "assistant", text: "New reply arrived." }]);
    await page.getByText("New reply arrived.").waitFor();
    assert.equal(await page.locator("#events > :not(.date-line)").count(), 2001);
    assert.equal(await disclosure.locator(".activity-body").isVisible(), true);
    await disclosure.locator("summary").click();
    assert.equal(await disclosure.locator(".activity-body").isVisible(), false);
  } finally {
    await browser.close();
  }
});

test("sent messages appear immediately marked sent, reconcile cleanly, and keep failure, typing, focus and Stop intact", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          window.testStream = this;
        }
        close() {}
      };
    });
    const pendingSends = [];
    const sendWaiters = [];
    function nextSend() {
      return pendingSends.length ? Promise.resolve(pendingSends.shift())
        : new Promise(resolve => sendWaiters.push(resolve));
    }
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/sessions") {
        return route.fulfill({ json: { sessions: [{ id: "example", label: "Example", provider: "claude", send: true }] } });
      }
      if (url.pathname === "/api/send") {
        const item = { route };
        if (sendWaiters.length) sendWaiters.shift()(item);
        else pendingSends.push(item);
        return;
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(origin);
    await page.waitForFunction(() => window.testStream);
    const emitLive = events => page.evaluate(events => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify({
        status: "Working", generation: "gen-1", send: true, controls: { active: true, stop: "stop-1" }, events, pending: [],
      }) })), events);
    const history = [{ id: "u0", role: "user", kind: "message", text: "Hello", timestamp }];
    await emitLive(history);
    await page.locator(".message.user").first().waitFor();

    // Send an identical message to earlier history; type a newer draft while in flight.
    await page.locator("#message").fill("Hello");
    await page.locator("#send").click();
    const firstSend = await nextSend();
    await page.waitForFunction(() => document.activeElement === document.getElementById("message"));
    assert.equal(await page.locator("#stop-turn").isVisible(), true);
    assert.equal(await page.locator("#stop-turn").isDisabled(), false);
    assert.equal(await page.locator(".message.user.sent").count(), 1, "the row does not wait for the server");
    await page.locator("#message").fill("Newer typing");
    await firstSend.route.fulfill({ status: 204 });
    const sentRow = page.locator(".message.user.sent");
    await sentRow.waitFor();
    assert.equal(await sentRow.locator(".receipt").textContent(), "Sent");
    assert.equal(await sentRow.locator(".copy").textContent(), "Hello");
    assert.equal(await page.locator("#message").inputValue(), "Newer typing");
    assert.equal(await page.evaluate(() => document.activeElement === document.getElementById("message")), true);
    assert.equal(await page.locator("#stop-turn").isVisible(), false, "with a text the arrow has the place of Stop");

    // Replacing when a new user transcript entry arrives removes the sent copy.
    await emitLive([...history, { id: "u1", role: "user", kind: "message", text: "Hello", timestamp: timestamp + 5 }]);
    await page.waitForFunction(() => document.querySelectorAll(".message.user.sent").length === 0);
    assert.equal(await page.locator(".message.user").count(), 2);

    // Multiple sent copies clear together when one entry contains their exact texts joined by newlines.
    for (const [index, text] of ["Alpha", "Beta"].entries()) {
      await page.locator("#message").fill(text);
      await page.locator("#send").click();
      await (await nextSend()).route.fulfill({ status: 204 });
      await page.waitForFunction(count => document.querySelectorAll(".message.user.sent").length === count, index + 1);
    }
    await emitLive([
      ...history,
      { id: "u1", role: "user", kind: "message", text: "Hello", timestamp: timestamp + 5 },
      { id: "u2", role: "user", kind: "message", text: "Alpha\nBeta", timestamp: timestamp + 10 },
    ]);
    await page.waitForFunction(() => document.querySelectorAll(".message.user.sent").length === 0);
    assert.equal(await page.locator(".message.user").last().locator(".copy").textContent(), "Alpha\nBeta");

    // A send that nobody can confirm keeps its text in its row, with one line below it and no second message about it.
    await page.locator("#message").fill("Will fail");
    await page.locator("#send").click();
    await (await nextSend()).route.fulfill({ status: 503 });
    await page.locator('.receipt[data-word="Not sure"] .again').waitFor();
    assert.equal(await page.locator("#message").inputValue(), "");
    assert.equal(await page.locator("#notice").isVisible(), false);
    assert.equal(await page.locator(".message.user.sent").count(), 0);
  } finally {
    await browser.close();
  }
});

test("phone drag reveals times temporarily and taps expose reply and code actions without reflow", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openTranscript(browser, { viewport: { width: 390, height: 844 }, hasTouch: true,
      isMobile: true, permissions: ["clipboard-read", "clipboard-write"] });
    const text = "Result\n\n```js\nexample()\n```";
    const replies = Array.from({ length: 30 }, (_, id) => ({
      id: String(id), role: "assistant", text, timestamp, time_source: "turn_start",
    }));
    await emit(page, replies);
    const row = page.locator(".message").last();
    await row.waitFor();
    const time = row.locator("time");
    const scroll = () => page.locator("#history").evaluate(node => node.scrollTop);
    const initial = await scroll();
    assert.ok(initial > 0);
    assert.equal(await time.isVisible(), false);
    const box = await row.boundingBox();
    const cdp = await page.context().newCDPSession(page);
    const touch = (type, x) => cdp.send("Input.dispatchTouchEvent", {
      type, touchPoints: x ? [{ x, y: box.y + 10 }] : [],
    });
    await touch("touchStart", 280);
    await touch("touchMove", 205);
    await time.waitFor();
    assert.match(await time.textContent(), /^\d{1,2}:\d{2}(\s[AP]M)?$/);
    await touch("touchEnd");
    await time.waitFor({ state: "hidden" });
    // One icon in the code box, in sight without a tap, and no button beside the message.
    assert.equal(await row.locator(".code-copy").isVisible(), true);
    assert.equal(await row.locator(".message-actions").count(), 0);
    await row.tap({ position: { x: 24, y: 10 } });
    assert.ok(Math.abs(await scroll() - initial) <= 1, "the text does not move"); // a pixel of rounding
    await row.locator(".code-copy").tap();
    assert.equal((await page.evaluate(() => navigator.clipboard.readText())).trim(), "example()");
    const still = await scroll();
    await row.locator("code").evaluate(code => {
      const node = code.firstChild;
      window.getSelection().setBaseAndExtent(node, 0, node, node.length);
    });
    await emit(page, [...replies, { id: "new", role: "assistant", text: "Later" }]);
    await page.getByText("Later", { exact: true }).waitFor();
    await emit(page, [...replies, { id: "new", role: "assistant", text: "Updated" }]);
    await page.getByText("Updated", { exact: true }).waitFor();
    assert.ok(Math.abs(await scroll() - still) <= 1, "the text does not move"); // a pixel of rounding
    assert.equal(await page.evaluate(() => window.getSelection().toString().trim()), "example()");
  } finally {
    await browser.close();
  }
});

test("the code button works outside the session's list, in light and dark, and a redraw keeps the text", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openTranscript(browser, { viewport: { width: 1280, height: 800 },
      permissions: ["clipboard-read", "clipboard-write"] });
    const text = "The plan is ready.\n\n```js\nexample()\n```";
    const item = { id: "ab".repeat(16), seq: 7, kind: "message", role: "assistant", text, timestamp,
      sender_id: "planner-b", mentions: [] };
    await page.evaluate(async item => {
      const { MessageRow } = await import("/messages/row.js");
      const { html, render } = await import("/vendor/preact-htm.js");
      const host = document.createElement("div");
      host.id = "row-fixture";
      // The space that a list has above its first row: the buttons lie on the upper edge of a bubble.
      host.style.paddingTop = "2rem";
      document.getElementById("history").prepend(host);
      window.drawRow = () => render(html`<${MessageRow} item=${{ ...item }} />`, host);
      window.drawRow();
    }, item);
    const row = page.locator("#row-fixture .message");
    await row.locator(".code-copy").click();
    await row.locator(".code-copy[data-done]").waitFor();
    assert.equal((await page.evaluate(() => navigator.clipboard.readText())).trim(), "example()");

    for (const colorScheme of ["light", "dark"]) {
      await page.emulateMedia({ colorScheme });
      assert.equal(await row.locator(".code-copy").isVisible(), true, colorScheme);
    }
    // A redraw keeps the drawn text.
    await page.evaluate(() => {
      window.drawnCode = document.querySelector("#row-fixture code");
      window.drawRow();
    });
    assert.equal(await page.evaluate(() => document.querySelector("#row-fixture code") === window.drawnCode), true);
    assert.equal(await row.locator(".code-bar").count(), 1);
  } finally {
    await browser.close();
  }
});
