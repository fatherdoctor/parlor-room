// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// A press on an approval card counts only when the cards stood still for a second before it began. The snapshots and the
// answers of the server are mocked. All commands and names are invented.
const assert = require("node:assert/strict");
const { after, before, test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const sessions = [["claude", "Rivet"], ["codex", "Moss"]].map(([provider, label]) => ({
  id: provider, label, provider, kind: "session", send: true, approvals: true,
}));
const legacy = (id, word) => ({ id, summary: `Command: echo ${word}` });
const terminal = (id, word) => ({ id, summary: "Claude Code asks to run a command.",
  parts: [{ name: "Command", text: `echo ${word}` }],
  choices: [{ id: "allow", label: "Allow once" }, { id: "deny", label: "Deny" }] });

let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH }); });
after(() => browser?.close());

const pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

async function open(id) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.testStream = this;
      }

      close() {}
    };
  });
  const decisions = [];
  await page.route(`${origin}/**`, route => {
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") return route.fulfill({ json: { sessions } });
    if (file === "/api/decision") {
      decisions.push(route.request().postDataJSON().id);
      return route.fulfill({ json: { ok: true } });
    }
    return serveApp(route, file);
  });
  await page.goto(`${origin}/#s=${id}`);
  await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
  // The line "Decision sent." takes no room here, so the next card comes to exactly the place of the one that went.
  await page.addStyleTag({ content: "#notice { position: fixed; top: 0; }" });
  const emit = pending => page.evaluate(data => window.testStream.dispatchEvent(
    new MessageEvent("snapshot", { data: JSON.stringify(data) })),
  { status: "Connected", send: true, generation: "demo", events: [], pending });
  return { page, decisions, emit };
}

for (const [name, provider, first, next, target] of [
  // No `next`: the first press answers the lower card, and the upper one comes to its place.
  ["a card went after its answer", "codex", [legacy("one", "one"), legacy("two", "two")], null, "one"],
  ["a card arrived", "codex", [legacy("one", "one")], [legacy("one", "one"), legacy("two", "two")], "two"],
  ["the text of a card changed", "codex", [legacy("one", "one")], [legacy("one", "two")], "one"],
  ["the question of a terminal changed", "claude", [terminal("one", "one")], [terminal("one", "two")], "one"],
]) {
  test(`${name}: a press at the same point counts only after a second`, async () => {
    const { page, decisions, emit } = await open(provider);
    await emit(first);
    await pause(1100);
    const box = await page.locator("#approvals .approval").last().locator("button").first().boundingBox();
    const point = [box.x + box.width / 2, box.y + box.height / 2];
    if (next) {
      await emit(next);
    } else {
      await page.mouse.click(...point);
      await page.locator('#approvals .approval[data-id="two"]').waitFor({ state: "detached" });
    }
    const sent = next ? [] : ["two"];
    await page.mouse.click(...point);
    // This press begins too early as well, and ends late.
    await page.mouse.down();
    assert.equal(await page.evaluate(([x, y]) => document.elementFromPoint(x, y).closest("#approvals button:enabled")
      ?.closest(".approval").dataset.id, point), target, "another button is at that point");
    await pause(1100);
    await page.mouse.up();
    await pause(100);
    assert.deepEqual(decisions, sent, "no press that began within the second counts");

    await page.mouse.click(...point);
    for (const end = Date.now() + 5000; decisions.length === sent.length && Date.now() < end;) await pause(20);
    assert.deepEqual(decisions, [...sent, target], "a later press counts");
    await page.close();
  });
}
