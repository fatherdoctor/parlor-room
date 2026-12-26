// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The question for a chat name in the own chat of a new agent, on the real page and the real server of
// tests/test_first_name_server.py, from an empty state. Every name is invented, and the server is on loopback.
// tests/test_settings_api.py has the rules of the server itself.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { until } = require("./test_onboard_page.js");

async function withServer(viewport, run) {
  const server = spawn("python3", [path.join(__dirname, "test_first_name_server.py")],
    { env: { ...process.env, PYTHONPATH: path.dirname(__dirname) } });
  let log = "";
  server.stderr.on("data", part => { log += part; });
  let browser;
  try {
    const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
    const tell = async words => {
      server.stdin.write(`${words}\n`);
      const { value } = await lines.next();
      assert.ok(value, log);
      return value;
    };
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    const errors = [];
    // A new device has its own cookies.
    const device = async () => {
      const page = await (await browser.newContext({ viewport })).newPage();
      page.on("pageerror", error => errors.push(error.message));
      await page.goto(await tell("device"));
      await page.getByRole("button", { name: "Sign in", exact: true }).click();
      await page.waitForFunction(() => document.documentElement.dataset.look
        && [...document.styleSheets].some(({ href }) => href?.endsWith("/pitch.css")));
      return page;
    };
    await run({ tell, device });
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    server.stdin.end();
  }
}

const question = (page, label) => page.getByRole("group", { name: `Give ${label} a chat name?` });
const press = (place, name) => place.getByRole("button", { name, exact: true }).click();
const openChat = async (page, id) => {
  await page.evaluate(word => { location.hash = `s=${word}`; }, id);
  await page.locator(`#session-list [data-session="${id}"][aria-current="true"]`).waitFor({ state: "attached" });
};
// Reads the list now and not at its next turn.
const refresh = page => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
const goes = (page, card, words) => until(async () => {
  await refresh(page);
  return await card.count() === 0;
}, words);
const hasFocus = page => page.evaluate(() => document.activeElement !== document.body);

// The card of an agent stands in the page of an empty site, and then in the list, which a phone has behind a button.
async function allow(page, id) {
  const card = page.locator(`.join-card[data-agent="${id}"]:visible`).first();
  const drawer = page.locator("#open-sessions");
  await page.locator(`.join-card[data-agent="${id}"]`).first().waitFor({ state: "attached", timeout: 15000 });
  if (!await card.count() && await drawer.isVisible()) await drawer.click();
  await press(card, "Allow");
  await page.waitForFunction(word => location.hash === `#s=${word}`, id);
}

async function fits(page, card) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "nothing scrolls sideways");
  const { x, width } = await card.boundingBox();
  assert.ok(x >= 0 && x + width <= page.viewportSize().width, `the card is inside the page: ${x} + ${width}`);
  for (const button of await card.getByRole("button").all()) {
    const box = await button.boundingBox();
    assert.ok(box.width >= 44 && box.height >= 44, `${box.width} x ${box.height}`);
  }
}

for (const viewport of [{ width: 1280, height: 800 }, { width: 360, height: 740 }]) {
  test(`at ${viewport.width} px: allow, pitch, name, Skip on two devices, a new room and a restart`, { timeout: 120000 }, async () => {
    await withServer(viewport, async ({ tell, device }) => {
      await tell("agent rivet");
      const page = await device();
      await allow(page, "rivet");
      const card = question(page, "Rivet");
      await card.waitFor();
      assert.deepEqual(await card.getByRole("button").allTextContents(), ["Ask for a pitch", "Name it yourself", "Skip"]);
      await fits(page, card);
      const second = await device();
      await openChat(second, "rivet");
      await question(second, "Rivet").waitFor();

      // This button is there when the stream is.
      await page.getByRole("button", { name: "Say hello" }).waitFor();
      // The request goes into the box once, below the words of the person, and waits there.
      const box = page.locator("#message");
      await box.fill("My own words");
      await press(card, "Ask for a pitch");
      await press(card, "Ask for a pitch");
      const draft = await box.inputValue();
      assert.match(draft, /^My own words\n\n[^@]*\n\[pitch\]\nname: .+\nlook: .+\nvoice: .+/);
      assert.equal(draft.split("[pitch]").length, 2, "one request");
      assert.doesNotMatch(draft, /@everyone/);
      assert.equal(await box.evaluate(node => node === document.activeElement), true);
      const pitch = page.locator(".first-name .pitch");
      assert.equal(await page.locator("#events .message").count(), 0, "nothing is sent by itself");

      await page.locator("#send").click();
      await pitch.waitFor();
      await fits(page, pitch);
      await press(pitch, "Use Pebble");
      await pitch.getByText("Pebble is now used.").waitFor();
      await card.waitFor({ state: "detached" });
      await goes(second, question(second, "Rivet"), "the name is an answer on the second device");

      await tell("agent moss");
      await refresh(page);
      await allow(page, "moss");
      await question(page, "Moss").waitFor();
      await openChat(second, "moss");
      await until(async () => {
        await refresh(second);
        return await question(second, "Moss").count() === 1;
      }, "the second device asks too");
      await press(question(page, "Moss"), "Skip");
      await question(page, "Moss").waitFor({ state: "detached" });
      assert.equal(await hasFocus(page), true, "the focus is not lost");
      await goes(second, question(second, "Moss"), "Skip counts on the second device");

      // Two new rooms: the name is there, and Moss without one is no reason to ask.
      for (const label of ["Garden", "Orchard"]) {
        const { id } = await page.evaluate(async body => (await fetch("/api/rooms", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
        })).json(), { label, agents: ["rivet", "moss"] });
        await until(async () => {
          await refresh(page);
          return await page.locator(`#session-list [data-session="${id}"]`).count() === 1;
        }, label);
        await openChat(page, id);
        const empty = page.locator(".empty-room");
        await empty.getByRole("button", { name: "Write to Pebble" }).waitFor();
        assert.equal(await empty.getByRole("button", { name: /Skip|pitch|Name/ }).count(), 0, label);
      }

      const address = await tell("restart");
      for (const other of [page, second]) {
        await other.goto(`${address}/#s=moss`);
        await other.locator('#session-list [data-session="moss"][aria-current="true"]').waitFor({ state: "attached" });
        const { sessions } = await other.evaluate(async () => (await fetch("/api/sessions")).json());
        assert.deepEqual(sessions.filter(row => row.given?.ask_name).map(row => row.id), []);
        await other.waitForTimeout(300);
        assert.equal(await other.locator(".name-question").count(), 0, "after a restart");
      }
    });
  });
}

test("an agent that the page may not write to has no request, and its name can be given in the dialog", { timeout: 60000 }, async () => {
  await withServer({ width: 1280, height: 800 }, async ({ tell, device }) => {
    await tell("reader kite");
    const page = await device();
    await allow(page, "kite");
    const card = question(page, "Kite");
    await card.waitFor();
    assert.deepEqual(await card.getByRole("button").allTextContents(), ["Name it yourself", "Skip"]);
    await press(card, "Name it yourself");
    const dialog = page.locator("dialog.rename[open]");
    await dialog.locator("#rename-name").fill("Juniper");
    await press(dialog, "Save");
    await dialog.waitFor({ state: "detached" });
    await card.waitFor({ state: "detached" });
    assert.equal(await hasFocus(page), true, "the focus is not lost");
  });
});
