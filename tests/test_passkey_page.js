// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The real page on the real server (tests/passkey_page_server.py), plus the naming step after "Make a passkey".
// Only the authenticator is a fake, in the page.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { existsSync } = require("node:fs");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { test } = require("node:test");
const { chromium } = require("playwright");
const authenticator = require("./passkey_page_fake.js");
const { serveApp } = require("./web_source.js");

test("from the first passkey and naming step to a lost device and a new person", { skip: !existsSync("/usr/bin/openssl"), timeout: 90000 }, async () => {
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
    // A new device: its own cookies and its own key. After "Make a passkey" it handles the naming step.
    const device = async (address, { pick, close = false } = {}) => {
      const page = await (await browser.newContext()).newPage();
      page.on("pageerror", error => errors.push(error.message));
      await page.addInitScript(authenticator);
      await page.goto(address);
      await page.getByRole("button", { name: "Make a passkey" }).click();
      await page.locator(".nameit").waitFor();
      assert.equal(await page.evaluate(() => localStorage.getItem("done")), "Done.");
      if (pick) {
        await page.locator(".chips").getByRole("button", { name: pick, exact: true }).click();
        await page.getByRole("button", { name: "Save", exact: true }).click();
      } else if (close) {
        await page.getByRole("button", { name: "Close", exact: true }).click();
      } else {
        await page.getByRole("button", { name: "Save", exact: true }).click();
      }
      await page.locator(".sign-in").waitFor({ state: "detached" });
      return page;
    };
    const settings = async page => {
      await page.locator("#rail-settings").click();
      return page.locator("#settings-dialog");
    };
    const first = await device(link, { pick: "Laptop" });
    let dialog = await settings(first);
    await dialog.getByRole("button", { name: "Devices", exact: true }).click();
    await dialog.getByText("Laptop").waitFor();
    await dialog.getByText("Or make a one-time link instead").click();
    await dialog.getByRole("button", { name: "Add a device" }).click();
    const second = await device(await dialog.locator(".device-add code").textContent(), { close: true });
    await dialog.evaluate(node => node.close());
    const boxes = () => dialog.locator('ul[aria-labelledby="devices-title"] > li.dv');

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
    const lost = boxes().filter({ has: first.getByRole("button", { name: "Remove", exact: true }) });
    const report = async () => {
      await lost.getByRole("button", { name: "Remove", exact: true }).click();
      await lost.getByRole("button", { name: "I lost it: remove, and show what it did", exact: true }).click();
    };
    await first.evaluate(() => { window.cancel = true; });
    await report();
    await dialog.getByText("Cancelled. Nothing was changed.").waitFor();
    assert.equal(await boxes().count(), 2);
    assert.equal(await second.evaluate(async () => (await fetch("/api/me")).status), 200);
    // The second device reads a conversation when it is reported as lost.
    const reads = second.waitForResponse(response => response.url().includes("/api/events?") && response.status() === 200);
    await second.goto(new URL("/#s=wren", link).href);
    await second.reload();
    await reads;
    await settings(second);
    await first.evaluate(() => { window.cancel = false; });
    await lost.getByRole("button", { name: "Cancel", exact: true }).click();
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

test("naming step offers suggestions by kind, and closing or a rename failure never blocks sign-in", async () => {
  const origin = "http://localhost";
  const encode = text => Buffer.from(text).toString("base64url");
  const cases = [
    ["computer", "Windows PC", ["Office PC", "Home PC", "Laptop"], "save", true],
    ["phone", "iPhone", ["My phone", "Work phone"], "close", false],
    ["tablet", "iPad", ["My tablet"], "fail", true],
    ["phone", "iPhone", ["My phone", "Work phone"], "stall", true],
  ];
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const [kind, serverName, chips, action, shouldSend] of cases) {
      const page = await (await browser.newContext({ viewport: { width: 390, height: 740 } })).newPage();
      const errors = [];
      page.on("pageerror", error => errors.push(error.message));
      await page.addInitScript(() => { window.EventSource = class extends EventTarget { close() {} }; });
      await page.addInitScript(authenticator);
      const renamed = [];
      let stalled;
      if (action === "stall") await page.clock.install();
      await page.route(`${origin}/**`, route => {
        const { pathname } = new URL(route.request().url());
        if (pathname === "/api/passkey/options") {
          return route.fulfill({ json: {
            purpose: "register", canonical_origin: origin,
            publicKey: { challenge: encode("c1"), rp: { id: "localhost", name: "Example site" },
              user: { id: encode("kite"), name: "Kite", displayName: "Kite" }, pubKeyCredParams: [{ type: "public-key", alg: -7 }] },
          } });
        }
        if (pathname === "/api/passkey/register") {
          return route.fulfill({ json: {
            purpose: "prove", canonical_origin: origin,
            publicKey: { challenge: encode("c2"), rpId: "localhost", userVerification: "required", allowCredentials: [] },
          } });
        }
        if (pathname === "/api/passkey/sign-in") return route.fulfill({ json: { ok: true } });
        if (pathname === "/api/me") {
          return route.fulfill({ json: {
            account: "kite", label: "Kite", role: "viewer", revision: 1, capabilities: ["read"], mail: [], mode: "passkey",
            devices: [{ id: "here", issued: 1764763200, last_used_day: "2026-12-27", name: serverName, kind, passkey: "p1", this: true, this_device: true }],
            passkeys: [{ id: "p1", label: serverName, syncs: false, last_used_day: "2026-12-27", kind, this: true }],
          } });
        }
        if (pathname === "/api/passkeys/label") {
          renamed.push(route.request().postDataJSON());
          if (action === "stall") {
            stalled = route;
            return;
          }
          return route.fulfill(action === "fail" ? { status: 500, json: { error: "broken" } } : { json: { ok: true } });
        }
        if (pathname === "/api/sessions") {
          return route.fulfill({ json: { site: { name: "Example site" }, sessions: [{ id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }] } });
        }
        if (pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: { error: "none" } });
        return serveApp(route, pathname);
      });

      const param = "passkey";
      await page.goto(`${origin}/#${param}=value`);
      await page.getByRole("button", { name: "Make a passkey" }).click();
      const box = page.locator(".nameit");
      await box.waitFor();
      assert.equal(await box.locator("input").inputValue(), serverName, kind);
      assert.deepEqual(await box.locator(".chips button").allTextContents(), chips, kind);
      if (action === "close") {
        await box.getByRole("button", { name: "Close", exact: true }).click();
      } else {
        await box.locator(".chips button").first().click();
        assert.equal(await box.locator("input").inputValue(), chips[0], kind);
        const sent = page.waitForRequest(request => request.url().endsWith("/api/passkeys/label"));
        await box.getByRole("button", { name: "Save", exact: true }).click();
        await sent;
        if (action === "stall") {
          assert.ok(await box.getByRole("button", { name: "Close", exact: true }).isEnabled());
          await page.clock.fastForward(30000);
        }
      }
      // Regardless of Save, Close, or rename failure, sign-in proceeds to the chats.
      await page.waitForFunction(() => document.body.textContent.includes("Desk"));
      if (stalled) await stalled.abort();
      assert.deepEqual(renamed, shouldSend ? [{ passkey: "p1", label: chips[0] }] : [], kind);
      assert.deepEqual(errors, [], kind);
    }
  } finally {
    await browser.close();
  }
});
