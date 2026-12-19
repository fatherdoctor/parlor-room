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
  await page.waitForFunction(() => window.testStream);
  return page;
}

async function emit(page, events) {
  await page.evaluate(events => window.testStream.dispatchEvent(
    new MessageEvent("snapshot", { data: JSON.stringify({
      status: "Ready", generation: "fixture", send: false, events, pending: [],
    }) })), events);
}

test("transcript aligns its headers, and one click reveals every tool body", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openTranscript(browser, { viewport: { width: 1280, height: 800 }, colorScheme: "dark" });
    await emit(page, items);
    const tool = page.locator("details.activity").first();
    const peer = page.locator("details.activity").nth(1);
    const reply = page.locator(".message.assistant").first();
    await reply.waitFor();
    assert.match(await reply.locator(".row-meta").textContent(), /\d{2}:\d{2}:\d{2} · Worked for 1m 01s/);
    assert.match(await tool.locator("summary").textContent(), /Ran 2 tool calls/);
    assert.equal(await tool.locator(".activity-body").isVisible(), false);
    assert.equal(await peer.locator(".activity-body").isVisible(), false);
    assert.equal(await page.locator(".activity script").count(), 0);
    const positions = await Promise.all([
      tool.locator("summary .row-meta").boundingBox(), peer.locator("summary .row-meta").boundingBox(),
      reply.locator(".row-meta").boundingBox(), reply.locator(".copy").boundingBox(),
    ]);
    for (const pos of positions) assert.ok(Math.abs(pos.x - positions[0].x) <= 1);
    assert.ok(Math.abs(positions[3].y - positions[2].y - positions[2].height - 2) <= 1);
    assert.equal(await page.locator(".events").evaluate(node => getComputedStyle(node).rowGap), "16px");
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

test("phone touches open and close a peer row with its full text", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await openTranscript(browser, { viewport: { width: 390, height: 844 }, hasTouch: true, colorScheme: "light" });
    await emit(page, items);
    const peer = page.locator("details.activity").nth(1);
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
    assert.match(await summary.textContent(), /Sent a message to another session · failed/);
    assert.equal(await summary.evaluate(node => node === document.activeElement), true);
    assert.equal(await peer.locator("script").count(), 0);
    const tool = page.locator("details.activity").nth(1);
    assert.match(await tool.locator("summary").textContent(), /Ran 1 tool call/);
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
    assert.equal(await page.locator("#events > *").count(), 3001);
    assert.equal(await disclosure.locator(".activity-body").isVisible(), true);
    await disclosure.locator("summary").click();
    assert.equal(await disclosure.locator(".activity-body").isVisible(), false);
  } finally {
    await browser.close();
  }
});
