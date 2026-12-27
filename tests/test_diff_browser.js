// The chip below a reply and the number of helpers in the working line, on a phone and on a desktop. Every event is
// invented, and no request leaves the test. Run with Playwright and Chromium; set CHROMIUM_PATH to use a system
// browser. Set SHOTS to a folder to save the views below. Without Playwright the test is skipped.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { serveApp } = require("./web_source.js");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch (error) {
  if (error.code !== "MODULE_NOT_FOUND") throw error;
}

const origin = "http://localhost";
// The session of the fixture: Claude, which marks the prompts that start a turn.
const sessions = [{ id: "example", label: "Example", provider: "claude", approvals: true }];
// The earlier page that Load earlier brings: the boundary of the first turn and the first half of its diff.
const earlierPage = {
  earlier: null,
  events: [
    { id: "u0", kind: "message", role: "user", text: "Go", turn_boundary: true, timestamp: 1700000000 },
    { id: "c0", kind: "tool", role: "system", text: "Edit", summary: "Edit", call_id: "c0", timestamp: 1700000001 },
    { id: "c0r", kind: "tool", role: "system", tool_result: true, call_id: "c0", text: "Done", timestamp: 1700000002,
      changes: [{ path: "src/notes/alpha.js", added: 80, removed: 8 }] },
  ],
};

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const views = [
    ["a phone", { viewport: { width: 360, height: 740 }, isMobile: true, hasTouch: true }],
    ["a desktop", { viewport: { width: 1280, height: 800 } }],
  ];
  try {
    for (const [view, options] of views) {
      const context = await browser.newContext({ colorScheme: "dark", ...options });
      const page = await context.newPage();
      page.errors = [];
      page.on("pageerror", error => page.errors.push(error.message));
      await page.addInitScript(() => {
        window.EventSource = class extends EventTarget {
          constructor() {
            super();
            window.testStream = this;
          }

          close() {}
        };
      });
      let historyPage = earlierPage;
      await page.route(`${origin}/**`, route => {
        const file = new URL(route.request().url()).pathname;
        if (file === "/api/sessions") return route.fulfill({ json: { sessions } });
        if (file === "/api/history") return route.fulfill({ json: historyPage });
        return serveApp(route, file);
      });
      await page.goto(origin);
      await page.waitForFunction(() => window.testStream);

      let generation = "fixture";
      const emit = (events, more = {}) => page.evaluate(data => window.testStream.dispatchEvent(
        new MessageEvent("snapshot", { data: JSON.stringify(data) })), {
        status: "Connected", generation, send: false, controls: null,
        events, pending: [], ...more,
      });
      const chip = page.locator(".turn-diff");
      const chipWords = chip.locator("> summary .row-meta");
      const live = page.locator(".activity[data-live] > summary");
      const nowWords = page.locator(".activity[data-live] .activity-now");
      const statusRow = page.locator("#session-status");
      const statusText = page.locator("#session-status-text");
      const atEnd = () => page.evaluate(() => {
        const history = document.querySelector("#history");
        history.scrollTop = history.scrollHeight;
      });

      // The chip appears below the last reply of a proven finished turn, and opens to its files.
      const finished = [
        { id: "u1", kind: "message", role: "user", text: "Go", turn_boundary: true, timestamp: 1700000100 },
        { id: "c1", kind: "tool", role: "system", text: "Edit", summary: "Edit", call_id: "c1", timestamp: 1700000101 },
        { id: "c1r", kind: "tool", role: "system", tool_result: true, call_id: "c1", text: "Done", timestamp: 1700000102,
          changes: [{ path: "src/notes/alpha.js", added: 140, removed: 12 }] },
        { id: "r1", kind: "message", role: "assistant", text: "Done.", timestamp: 1700000103, duration_seconds: 42 },
      ];
      await emit(finished);
      await chip.waitFor();
      assert.equal(await chip.getAttribute("data-reply-id"), "r1", "the chip stands below the last reply");
      assert.equal(await chipWords.textContent(), "Diff +140 −12");
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/diff-chip-closed-${view.replaceAll(" ", "-")}.png` });
      await chip.locator("> summary").click();
      await chip.locator(".diff-file").waitFor();
      assert.equal(await chip.locator(".diff-file").textContent(), "notes/alpha.js +140 −12", "the last two parts, with its numbers");
      assert.equal(await chip.locator(".diff-file").getAttribute("title"), "src/notes/alpha.js", "the whole path is its title");
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/diff-chip-${view.replaceAll(" ", "-")}.png` });
      await chip.locator("> summary").click();

      // A view-only turn has no partial chip.
      await emit([{ id: "u2", kind: "message", role: "user", text: "Look", turn_boundary: true, timestamp: 1700000200 },
        { id: "r2", kind: "message", role: "assistant", text: "Nothing to change.", timestamp: 1700000201, duration_seconds: 3 }]);
      await page.getByText("Nothing to change.").waitFor();
      assert.equal(await chip.count(), 0, "a view-only turn shows no chip");

      // A turn clipped at the start shows no chip until Load earlier supplies the boundary and the first half.
      await emit([
        { id: "c3", kind: "tool", role: "system", text: "Edit", summary: "Edit", call_id: "c3", timestamp: 1700000301 },
        { id: "c3r", kind: "tool", role: "system", tool_result: true, call_id: "c3", text: "Done", timestamp: 1700000302,
          changes: [{ path: "src/notes/alpha.js", added: 60, removed: 4 }] },
        { id: "r3", kind: "message", role: "assistant", text: "Done.", timestamp: 1700000303, duration_seconds: 9 },
      ], { earlier: "page-1" });
      await page.locator(".load-earlier").waitFor();
      assert.equal(await chip.count(), 0, "a clipped start shows no chip");
      await page.locator(".load-earlier").click();
      await chip.waitFor();
      assert.equal(await chipWords.textContent(), "Diff +140 −12", "Load earlier restores the full total");
      assert.equal(await page.locator(".load-earlier").count(), 0, "the whole history is loaded");

      // An append moves the chip to the final reply of its group, and a reader at the end sees the new rows.
      generation = "append-fixture";
      await emit([
        { id: "u4", kind: "message", role: "user", text: "More", turn_boundary: true, timestamp: 1700000400 },
        { id: "c4", kind: "tool", role: "system", text: "Edit", summary: "Edit", call_id: "c4", timestamp: 1700000401 },
        { id: "c4r", kind: "tool", role: "system", tool_result: true, call_id: "c4", text: "Done", timestamp: 1700000402,
          changes: [{ path: "src/notes/beta.js", added: 7, removed: 1 }] },
        { id: "r4", kind: "message", role: "assistant", text: "Done.", timestamp: 1700000403 },
      ]);
      await chip.waitFor();
      assert.equal(await chip.getAttribute("data-reply-id"), "r4");
      await atEnd();
      await emit([
        { id: "u4", kind: "message", role: "user", text: "More", turn_boundary: true, timestamp: 1700000400 },
        { id: "c4", kind: "tool", role: "system", text: "Edit", summary: "Edit", call_id: "c4", timestamp: 1700000401 },
        { id: "c4r", kind: "tool", role: "system", tool_result: true, call_id: "c4", text: "Done", timestamp: 1700000402,
          changes: [{ path: "src/notes/beta.js", added: 7, removed: 1 }] },
        { id: "r4", kind: "message", role: "assistant", text: "Done.", timestamp: 1700000403 },
        { id: "r5", kind: "message", role: "assistant", text: "And one more thing.", timestamp: 1700000404 },
      ]);
      await page.waitForFunction(() => document.querySelector(".turn-diff")?.dataset.replyId === "r5");
      assert.equal(await chip.count(), 1, "one chip only");
      const [mark, history] = await Promise.all([chip.boundingBox(), page.locator("#history").boundingBox()]);
      assert.ok(mark.y >= history.y - 1 && mark.y < history.y + history.height, "a reader at the end sees the new rows");

      // The status alone brings the chip when the turn ends, and an approval takes it away.
      const ending = [
        { id: "u7", kind: "message", role: "user", text: "Last", turn_boundary: true, timestamp: 1700000450 },
        { id: "c7", kind: "tool", role: "system", text: "Edit", summary: "Edit", call_id: "c7", timestamp: 1700000451 },
        { id: "c7r", kind: "tool", role: "system", tool_result: true, call_id: "c7", text: "Done", timestamp: 1700000452,
          changes: [{ path: "src/notes/gamma.js", added: 3, removed: 0 }] },
        { id: "r7", kind: "message", role: "assistant", text: "The last change.", timestamp: 1700000453 },
      ];
      await emit(ending, { status: "Working", controls: { active: true } });
      await page.getByText("The last change.").waitFor();
      assert.equal(await chip.count(), 0, "no chip while the turn runs");
      await emit(ending, { status: "View only. Send from the terminal." });
      const viewOnlyStatus = page.getByText("View only. Send from the terminal.", { exact: true });
      await viewOnlyStatus.waitFor({ state: "attached" });
      assert.equal(await chip.count(), 0, "a positive diff in a live view-only turn needs proof of completion");
      await emit(ending);
      await chip.waitFor();
      assert.equal(await chipWords.textContent(), "Diff +3");
      await emit(ending, { pending: [{ id: "one", summary: "Run it?" }] });
      await page.waitForFunction(() => !document.querySelector(".turn-diff"));

      // After a stall on a finished turn, the chip disappears and a heartbeat alone brings it back.
      await emit(ending);
      await chip.waitFor();
      await page.waitForTimeout(8300);
      await page.waitForFunction(() => !document.querySelector(".turn-diff"));
      await page.evaluate(() => window.testStream.dispatchEvent(new MessageEvent("heartbeat")));
      await chip.waitFor();
      assert.equal(await chipWords.textContent(), "Diff +3", "the heartbeat alone brings the chip back");

      // The number of helpers on the live line of steps, and the steps still open.
      const helpers = (id, name) => ({ id, kind: "tool", role: "system", text: name, summary: name, call_id: id, timestamp: 1700000500 });
      await emit([
        { id: "u5", kind: "message", role: "user", text: "Use helpers", turn_boundary: true, timestamp: 1700000499 },
        helpers("t1", "Task"),
        { id: "p1", kind: "notice", role: "system", text: "A helper is working", timestamp: 1700000501 },
        helpers("t2", "Agent"),
      ], { status: "Working", controls: { active: true }, turn_started_at: 1700000499 });
      await nowWords.waitFor();
      assert.ok((await nowWords.textContent()).endsWith("2 helper calls running"), await nowWords.textContent());
      await live.click();
      assert.equal(await page.locator(".activity[data-live]").evaluate(node => node.open), true, "the steps still open");
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/helpers-line-${view.replaceAll(" ", "-")}.png` });
      await live.click();

      // The same number on the working fallback when the last row is a reply.
      const fallback = [
        { id: "u6", kind: "message", role: "user", text: "One helper", turn_boundary: true, timestamp: 1700000600 },
        helpers("t3", "Task"),
        { id: "r6", kind: "message", role: "assistant", text: "I am waiting for it.", timestamp: 1700000601 },
      ];
      await emit(fallback, { status: "Working", controls: { active: true }, turn_started_at: 1700000600 });
      await page.waitForFunction(() => /helper call/.test(document.querySelector("#session-status-text").textContent));
      assert.equal(await statusText.textContent(), "Working · 1 helper call running");
      assert.equal(await statusRow.evaluate(node => node.classList.contains("visually-hidden")), false,
        "the row below the last bubble says so itself");

      // A finished state has no number.
      await emit(fallback, { status: "Connected", controls: null });
      await page.waitForFunction(() => !/helper/.test(document.querySelector("#session-status-text").textContent));

      // After a stall, a heartbeat alone brings the number back.
      await emit(fallback, { status: "Working", controls: { active: true }, turn_started_at: 1700000600 });
      await page.waitForFunction(() => /helper call/.test(document.querySelector("#session-status-text").textContent));
      await page.waitForTimeout(8300);
      await page.waitForFunction(() => document.querySelector("#session-status").dataset.state === "offline");
      assert.match(await statusText.textContent(), /No recent updates/);
      await page.evaluate(() => window.testStream.dispatchEvent(new MessageEvent("heartbeat")));
      await page.waitForFunction(() => /helper call/.test(document.querySelector("#session-status-text").textContent));
      assert.equal(await statusText.textContent(), "Working · 1 helper call running", "the heartbeat alone is enough");

      // Loading the missing start updates the already-visible working fallback.
      generation = "helper-history-fixture";
      historyPage = { earlier: null, events: fallback.slice(0, 1) };
      await emit(fallback.slice(1), { earlier: "helper-start", status: "Working", controls: { active: true } });
      const earlier = page.locator(".load-earlier");
      await earlier.waitFor();
      assert.doesNotMatch(await statusText.textContent(), /helper/);
      await earlier.click();
      await earlier.waitFor({ state: "detached" });
      assert.match(await statusText.textContent(), /\b1\b/);
      assert.equal(await statusRow.isVisible(), true);

      assert.deepEqual(page.errors, [], view);
      await context.close();
    }
  } finally {
    await browser.close();
  }
  console.log("The chip shows the lines a turn changed, and the working line counts the helpers that run.");
}

test("the chip below a reply and the helper count, on a phone and a desktop",
  { skip: !chromium && "Playwright is not installed" }, main);
