// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// An agent that sleeps, and a room that agents cannot reach. The test plays the snapshots, and no request leaves it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const [first, second] = fixture.members;
const rivet = { ...first, id: "rivet", handle: "rivet", handles: ["rivet"], session: null, profile: { name: "Rivet", look: "teal", face: null } };
const moss = { ...second, id: "moss", handle: "moss", handles: ["moss"], running: false, muted: false,
  profile: { name: "Moss", look: "rose", face: null } };

// A snapshot with these changes of Rivet and these keys of `automation`; null leaves the whole key out.
const snapshotOf = ({ member = {}, mutes = [], automation = {} } = {}) => {
  const { automation: healthy, ...rest } = fixture;
  return { ...rest, mute: { members: mutes }, removed: [], members: [{ ...rivet, ...member }, moss],
    ...automation && { automation: { ...healthy, ...automation } } };
};

async function withRoom(run, viewport = { width: 1280, height: 720 }) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          this.url = url;
          window.testStream = this;
        }

        close() {}
      };
    });
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk] } });
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=desk`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    // The page has drawn the snapshot after two frames.
    const emit = data => page.evaluate(async value => {
      window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) }));
      await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
    }, data);
    await emit(snapshotOf());
    await page.locator('.feed [data-seq="415"]').waitFor({ state: "attached" });
    await run({ page, emit });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

test("a face that sleeps has its word in the head, in the list and in its menu, until a snapshot without it", async () => {
  const sleeps = { asleep: ["rivet"] };
  // The states for a screen reader, whether the face is drawn as away, and whether the visible line says what helps.
  const cases = [
    ["asleep", { automation: sleeps }, ["asleep"], true, true],
    ["awake with the next snapshot", {}, [], false, false],
    ["asleep and muted", { automation: sleeps, mutes: ["rivet"] }, ["muted"], true, false],
    ["asleep and offline", { automation: sleeps, member: { state: "offline" } }, ["offline"], true, false],
    ["offline", { member: { state: "offline" } }, ["offline"], true, false],
    ["asleep again", { automation: sleeps }, ["asleep"], true, true],
    ["no keys", { automation: { asleep: undefined, reachable: undefined } }, [], false, false],
    ["no automation at all", { automation: null }, [], false, false],
  ];
  await withRoom(async ({ page, emit }) => {
    const face = page.locator('.face-row button[title="Rivet"]');
    const row = page.locator(".room-side .member", { hasText: "Rivet" });
    const menu = page.locator("dialog.member-menu[open]");
    for (const [name, change, states, away, line] of cases) {
      await emit(snapshotOf(change));
      const found = async (words, place) => ({
        states: words.split(",").slice(1).map(word => word.trim()),
        away: await place.locator(".face").getAttribute("data-away") === "true",
      });
      assert.deepEqual(await found(await face.getAttribute("aria-label"), face), { states, away }, `${name}: the head`);
      await face.click();
      await menu.waitFor();
      for (const [where, place] of [["the list", row], ["the menu", menu.locator(".member")]]) {
        assert.deepEqual(await found(await place.locator(".visually-hidden").textContent(), place), { states, away }, `${name}: ${where}`);
        assert.equal(/asleep: .*owner/.test(await place.locator("small").last().innerText()), line, `${name}: ${where}`);
      }
      await page.keyboard.press("Escape");
      await menu.waitFor({ state: "detached" });
      const other = page.locator('.face-row button[title="Moss"]');
      assert.equal(await other.getAttribute("aria-label"), "Moss", `${name}: the other agent`);
      assert.doesNotMatch(await page.locator(".feed").innerText(), /asleep/i, `${name}: no word in the feed`);
    }
  });
});

for (const [width, height] of [[360, 640], [1280, 720]]) {
  test(`at ${width} px one line says that agents cannot reach the room, and the draft and the focus stay`, async () => {
    await withRoom(async ({ page, emit }) => {
      const line = page.locator('.room [role="status"]', { hasText: "cannot reach" });
      const box = page.locator(".room .composer textarea");
      await box.fill("A draft");
      await box.evaluate(node => {
        window.testBox = node;
        node.setSelectionRange(2, 2);
      });
      const kept = () => page.evaluate(() => document.activeElement === window.testBox
        && window.testBox.isConnected && !window.testBox.disabled && window.testBox.selectionStart === 2 && window.testBox.value);
      const steps = [[{ reachable: false }, 1], [{ reachable: true }, 0], [{ reachable: false }, 1], [{ reachable: undefined }, 0],
        [null, 0]];
      for (const [automation, count] of steps) {
        await emit(snapshotOf({ automation }));
        const name = JSON.stringify(automation);
        assert.equal(await line.count(), count, name);
        assert.equal(await kept(), "A draft", name);
        assert.equal(await page.locator('.room .composer button[type="submit"]').getAttribute("aria-disabled"), null, `${name}: the person can send`);
        assert.equal(await page.locator("dialog[open]").count(), 0, name);
        const bar = await page.locator(".room .composer").boundingBox();
        assert.ok(bar.y >= 0 && bar.y + bar.height <= height, `${name}: the bar is on the page: ${JSON.stringify(bar)}`);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${name}: nothing scrolls sideways`);
        if (count) {
          const words = await line.boundingBox();
          assert.ok(words.x >= 0 && words.x + words.width <= width && words.y + words.height <= bar.y, "the line is above the bar");
        }
      }
    }, { width, height });
  });
}
