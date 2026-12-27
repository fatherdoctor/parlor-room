// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The real page on the real server (tests/passkey_page_server.py). Only the authenticator is a fake, in the page.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { existsSync } = require("node:fs");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { test } = require("node:test");
const { chromium } = require("playwright");
const authenticator = require("./passkey_page_fake.js");

test("from the first passkey to a lost device and a new person", { skip: !existsSync("/usr/bin/openssl"), timeout: 90000 }, async () => {
  const server = spawn("python3", [path.join(__dirname, "passkey_page_server.py")],
    { env: { ...process.env, PYTHONPATH: path.dirname(__dirname) } });
  let log = "";
  server.stderr.on("data", part => { log += part; });
  let browser;
  try {
    const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
    const { value: link } = await lines.next();
    assert.ok(link, log);
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    const errors = [];
    // A new device: its own cookies and its own key.
    const device = async address => {
      const page = await (await browser.newContext()).newPage();
      page.on("pageerror", error => errors.push(error.message));
      await page.addInitScript(authenticator);
      await page.goto(address);
      await page.getByRole("button", { name: "Make a passkey" }).click();
      await page.locator(".sign-in").waitFor({ state: "detached" });
      assert.equal(await page.evaluate(() => localStorage.getItem("done")), "Done.");
      return page;
    };
    const settings = async page => {
      await page.evaluate(() => document.getElementById("open-settings").click());
      return page.locator("#settings-dialog");
    };
    const first = await device(link);
    let dialog = await settings(first);
    await dialog.getByRole("button", { name: "Devices", exact: true }).click();
    await dialog.getByRole("button", { name: "Add a device" }).click();
    const second = await device(await dialog.locator(".device-add code").textContent());
    await dialog.evaluate(node => node.close());
    const passkeys = () => dialog.locator("ul[aria-labelledby=passkeys-title] > li");

    // One agent is allowed and its conversation is open. Then one touch allows the two others, and it stays open.
    const cards = first.locator("#session-list");
    await cards.locator('[data-agent="claude-wren"], [data-agent="wren"]').getByRole("button", { name: "Allow", exact: true }).click();
    await first.waitForURL(/#s=wren$/);
    const before = await first.evaluate(() => window.touches ?? 0);
    const stream = first.waitForResponse(response => response.url().includes("/api/events?") && response.status() === 200);
    await cards.getByRole("button", { name: "Allow all 2" }).click();
    await cards.locator(".join-card").first().waitFor({ state: "detached" });
    await cards.locator('[data-session="scout"]').waitFor();
    await stream;
    assert.equal(await first.evaluate(() => window.touches) - before, 1);
    assert.deepEqual([await first.locator(".sign-in").count(), new URL(first.url()).hash], [0, "#s=wren"]);

    // A cancelled touch changes nothing; the same press with a touch ends the second device.
    dialog = await settings(first);
    await dialog.getByRole("button", { name: "Devices", exact: true }).click();
    const lost = passkeys().filter({ has: first.getByRole("button", { name: "This device is lost" }) });
    const report = async () => {
      await lost.getByRole("button", { name: "This device is lost" }).click();
      await dialog.getByRole("button", { name: "Report as lost" }).click();
    };
    await first.evaluate(() => { window.cancel = true; });
    await report();
    await dialog.getByText("Cancelled. Nothing was changed.").waitFor();
    assert.equal(await passkeys().count(), 2);
    assert.equal(await second.evaluate(async () => (await fetch("/api/me")).status), 200);
    // The second device reads a conversation when it is reported as lost.
    const reads = second.waitForResponse(response => response.url().includes("/api/events?") && response.status() === 200);
    await second.goto(new URL("/#s=wren", link).href);
    await second.reload();
    await reads;
    await settings(second);
    await first.evaluate(() => { window.cancel = false; });
    await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
    await report();
    // Signed out at once, with the button of a passkey and no reload.
    await second.getByRole("button", { name: "Sign in with a passkey" }).waitFor({ timeout: 2000 });
    // No dialog stays in front. One that is opened now stays open when the list is refused again.
    assert.equal(await second.locator("dialog[open]").count(), 0);
    await settings(second);
    await second.evaluate(async () => (await import("/sessions/ui-sessions.js")).refreshSessionSummaries());
    assert.equal(await second.locator("dialog[open]").count(), 1);
    await dialog.getByText("is signed out everywhere").waitFor();

    // A new person's link from People.
    await dialog.getByRole("button", { name: "People", exact: true }).click();
    const moss = dialog.locator('[data-account="moss"]');
    await moss.locator("summary").click();
    await moss.getByRole("button", { name: "Make a sign-in link" }).click();
    const third = await device(await moss.locator("code").textContent());
    assert.equal(await third.evaluate(async () => (await (await fetch("/api/me")).json()).account), "moss");
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    server.stdin.end();
  }
});
