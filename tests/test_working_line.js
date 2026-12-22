// The working line: its words for each kind of step, and its button in a browser. The browser part needs Playwright and
// Chromium (CHROMIUM_PATH for a system browser) and is skipped without them. All events are invented.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { serveApp, web } = require("./web_source.js");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch (error) {
  if (error.code !== "MODULE_NOT_FOUND") throw error;
}

let nextId = 0;
const event = fields => ({ id: `event-${nextId++}`, kind: "tool", role: "system", ...fields });
const step = (summary, input = {}) => event({ summary, text: typeof input === "string" ? input : JSON.stringify(input, null, 2) });
const bare = text => event({ text });
const result = () => event({ summary: "Tool result", text: "Done", tool_result: true });
const says = (role, text) => event({ kind: "message", role, text });
const sent = () => event({ kind: "peer", direction: "sent", summary: "Peer message", text: "Hello" });
const read = file => step("Read", { file_path: file });

test("the words name the newest step and count the same ones before it", async () => {
  const { activityWords } = await import(pathToFileURL(path.join(web, "messages/activity.js")).href);
  const cases = [
    ["Reads a file", [read("a")], [step("NotebookRead")]],
    ["Reads 3 files", [read("a"), result(), read("b"), result(), read("c"), result()]],
    ["Reads 2 files", [read("a"), read("b"), read("a")], [step("Read", "{cut"), step("Read", "{cut")]],
    ["Reads a file", [step("Bash", "ls"), read("a")]],
    ["Changes a file", ...["Edit", "Write", "MultiEdit", "NotebookEdit"].map(name => [step(name, { file_path: "a" })]),
      [step("File change", "a\n+line")], [bare("File change")], [step("Tool failed: File change", "a\n+line")]],
    ["Changes 3 files", ["a", "b", "c"].map(file => step("Edit", { file_path: file })),
      ["a", "b", "c"].map(file => step("File change", file))],
    ["Runs a command", [step("Bash", "ls")], [step("PowerShell", "ls")], [step("Command", "ls")],
      [step("Tool declined: Command", "ls")]],
    ["Runs 3 commands", [step("Bash", "ls"), result(), step("Bash", "ls"), result(), step("Bash", "ls")],
      [step("Command", "ls"), step("Tool failed: Command", "ls"), step("Command", "ls")]],
    ["Searches the files", ...["Grep", "Glob", "LS"].map(name => [step(name)])],
    ["Looks on the web", ...["WebSearch", "WebFetch", "Web search"].map(name => [step(name)])],
    ["Works with a helper", [step("Task")], [step("Agent")]],
    ["Plans the work", [step("TodoWrite")]],
    ["Writes to another session", [read("a"), sent(), result()]],
    ["Uses a tool", [step("mcp__desk__open")], [step("constructor")], [step("Tool call", "open")],
      [bare("Tool step in progress")], [event({ kind: "notice", text: "Tool step failed" })]],
    ["Working", [], [says("user", "Go")], [read("a"), says("user", "Go")], [read("a"), result(), says("assistant", "Found it")]],
  ];
  for (const [words, ...turns] of cases) {
    for (const events of turns) assert.equal(activityWords(events), words, JSON.stringify(events));
  }

  const value = crypto.randomBytes(20).toString("hex");
  for (const events of [[step("Bash", `login ${value}`)], [read(`notes/${value}`)], [step("WebSearch", { query: value })],
    [step("Web search", value)], [step(value)], [bare(value)], [step(`Tool failed: ${value}`)]]) {
    assert.ok(!activityWords(events).includes(value), "the words hold nothing of a step");
  }
});

const origin = "http://localhost";

async function openPage(browser, options) {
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
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") {
      return route.fulfill({ json: { sessions: [{ id: "example", label: "Example", provider: "claude", approvals: true }] } });
    }
    return serveApp(route, file);
  });
  await page.goto(origin);
  await page.waitForFunction(() => window.testStream);
  return page;
}

const views = [
  ["a phone", { viewport: { width: 360, height: 740 }, isMobile: true, hasTouch: true }],
  ["a desktop", { viewport: { width: 1280, height: 800 } }],
];
for (const [view, options] of views) {
  test(`on ${view} the line opens and closes the newest steps`, { skip: !chromium && "Playwright is not installed" }, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const page = await openPage(browser, options);
      const started = Math.floor(Date.now() / 1000) - 3700;
      const emit = (events, more = {}) => page.evaluate(data => window.testStream.dispatchEvent(
        new MessageEvent("snapshot", { data: JSON.stringify(data) })), {
        status: "Working", generation: "fixture", send: false, controls: { active: true }, turn_started_at: started,
        events, pending: [], ...more,
      });
      const row = page.locator("#session-status");
      const button = page.locator("#working-activity");
      const groups = page.locator("details.activity");
      const expanded = value => page.waitForFunction(value =>
        document.getElementById("working-activity").getAttribute("aria-expanded") === value, String(value));
      const isOpen = index => groups.nth(index).evaluate(node => node.open);

      const talk = Array.from({ length: 20 }, (_, index) => says("assistant", `An older reply ${index}`));
      const events = [...talk, says("user", "Go")];
      await emit(events);
      await row.waitFor();
      assert.equal(await button.isVisible(), false, "no step, nothing to press");
      const plainHeight = (await row.boundingBox()).height;

      events.push(step("Bash", "ls"), result());
      await emit(events);
      await button.waitFor();
      assert.equal(await isOpen(0), false);
      assert.equal(await page.locator("#session-status-text").textContent(), "Working");
      if (options.isMobile) assert.ok((await button.boundingBox()).height >= 44, "a finger has 44 px");
      else assert.ok(Math.abs((await row.boundingBox()).height - plainHeight) < 1, "the row is as high as before");

      await button.click();
      await expanded(true);
      assert.equal(await isOpen(0), true);
      const [group, history] = [await groups.first().boundingBox(), await page.locator("#history").boundingBox()];
      assert.ok(group.y >= history.y - 1 && group.y < history.y + history.height, "the group is in view");

      const before = await page.locator("#working-words").textContent();
      events.push(read("notes.txt"));
      await emit(events);
      await page.waitForFunction(text => document.getElementById("working-words").textContent !== text, before);
      assert.equal(await isOpen(0), true, "a new step leaves the group open");
      await expanded(true);
      await button.click();
      await expanded(false);
      assert.equal(await isOpen(0), false);

      await groups.first().locator("summary").click();
      await expanded(true);
      events.push(says("assistant", "Next part"), step("Bash", "pwd"));
      await emit(events);
      await groups.nth(1).waitFor();
      await expanded(false);
      assert.deepEqual([await isOpen(0), await isOpen(1)], [true, false], "a new group does not open by itself");

      // The longest words with a long time.
      events.push(...Array.from({ length: 12 }, () => step("Bash", "ls")), sent());
      await emit(events);
      await groups.nth(2).waitFor();
      const [line, words, time] = await Promise.all([row, page.locator("#working-words"), page.locator("#working-time")]
        .map(node => node.boundingBox()));
      assert.ok(Math.abs(words.y + words.height / 2 - time.y - time.height / 2) < 3, "one line");
      assert.ok(time.x + time.width <= line.x + line.width, "the time is whole");
      assert.equal(await page.locator("#working-words").evaluate(node => node.scrollWidth > node.clientWidth),
        Boolean(options.isMobile), "only a narrow row cuts the words");

      await emit(events, { pending: [{ id: "one", summary: "Run it?" }] });
      await button.waitFor({ state: "hidden" });
      assert.ok((await page.locator("#session-status-text").boundingBox()).width > 40, "another state has its own words");
    } finally {
      await browser.close();
    }
  });
}
