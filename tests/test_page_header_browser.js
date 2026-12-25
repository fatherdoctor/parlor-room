// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Loads the vendored htm/preact module in the real index page, under the real server's headers (including the
// Content-Security-Policy), renders one template, and checks that nothing was blocked. No test-only page ships.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { test } = require("node:test");
const { chromium } = require("playwright");

test("an htm template renders under the real page header with no CSP violation", async t => {
  const server = spawn("python3", ["-B", "tests/phone_server.py"], {
    env: { ...process.env, PYTHONPATH: "." }, stdio: ["pipe", "pipe", "inherit"],
  });
  const exited = once(server, "exit");
  t.after(async () => {
    server.stdin.end();
    assert.equal((await exited)[0], 0);
  });
  const lines = createInterface({ input: server.stdout });
  const { value: link } = await lines[Symbol.asyncIterator]().next();
  assert.ok(link, "fixture server failed");

  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    // Only the isolated loopback fixture uses a self-signed certificate.
    const page = await browser.newPage({ ignoreHTTPSErrors: true });
    const problems = [];
    page.on("pageerror", error => problems.push(`pageerror: ${error.message}`));
    page.on("console", message => {
      if (/content security policy|refused to/i.test(message.text())) problems.push(`console: ${message.text()}`);
    });
    await page.addInitScript(() => {
      window.cspViolations = [];
      document.addEventListener("securitypolicyviolation", event =>
        window.cspViolations.push(`${event.violatedDirective} ${event.blockedURI}`));
    });
    await page.goto(link, { waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "Sign in" }).click();
    await page.locator("#events").getByText("Fixture message").waitFor({ timeout: 10000 });

    const text = await page.evaluate(async () => {
      const { html, render } = await import("/vendor/preact-htm.js");
      const host = document.createElement("div");
      host.id = "htm-probe";
      document.body.append(host);
      render(html`<p class="probe">Hello ${"htm"}</p>`, host);
      return host.querySelector("p.probe")?.textContent;
    });
    assert.equal(text, "Hello htm");
    assert.equal(await page.locator("#htm-probe p.probe").count(), 1);
    assert.deepEqual(await page.evaluate(() => window.cspViolations), []);
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
});
