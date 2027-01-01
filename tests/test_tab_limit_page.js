// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Four windows of one account against the real server: the fourth says why it cannot connect and recovers on its own
// once one of the first three closes, while the three-stream limit stays in place. All names and messages are invented.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { test } = require("node:test");
const { chromium } = require("playwright");

const REPLY = "Fixture reply from Rivet.";
const SERVER = `
import json, sys, tempfile, threading
from pathlib import Path
from parlor_room.server import Server
from parlor_room.sessions import Settings

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    transcript = root / "rivet.jsonl"
    transcript.write_text(json.dumps({
        "type": "assistant",
        "message": {"role": "assistant", "content": sys.argv[1]},
    }) + "\\n", encoding="utf-8")
    settings = Settings({
        "bind": "127.0.0.1",
        "port": 0,
        "hosts": ["127.0.0.1"],
        "clients": ["127.0.0.1/32"],
        "access_file": str(root / "access.json"),
        "sessions": [{"id": "rivet", "provider": "claude", "label": "Rivet", "transcript": str(transcript)}],
    })
    server = Server(settings)
    host = f"127.0.0.1:{server.server_port}"
    settings.hosts = frozenset({host})
    origin = f"http://{host}"
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    worker.start()
    try:
        param = "key"
        value = settings.access.issue()
        print(json.dumps({"origin": origin, "link": f"{origin}/#{param}={value}"}), flush=True)
        sys.stdin.read()
    finally:
        server.shutdown()
        server.server_close()
`;

async function waitConnected(page, timeout = 15000) {
  await page.locator("#events").getByText(REPLY).waitFor({ timeout });
  await page.waitForFunction(() => {
    const dot = document.getElementById("status-dot");
    const row = document.getElementById("session-status");
    return dot?.dataset.state === "ready" && row?.hidden === true;
  }, undefined, { timeout });
}

async function waitLimitNotice(page, timeout = 15000) {
  const handle = await page.waitForFunction(() => {
    const row = document.getElementById("session-status");
    const text = document.getElementById("session-status-text")?.textContent?.trim() ?? "";
    if (!row || row.hidden) return false;
    return /too many windows/i.test(text) && /close/i.test(text) ? text : false;
  }, undefined, { timeout });
  const words = await handle.jsonValue();
  assert.doesNotMatch(words, /connection lost/i);
  assert.equal(await page.locator("#status-dot").getAttribute("data-state"), "offline");
}

test("a fourth window explains the window limit and reconnects on its own when another closes", { timeout: 60000 }, async () => {
  const server = spawn("python3", ["-c", SERVER, REPLY],
    { env: { ...process.env, PYTHONPATH: path.dirname(__dirname) } });
  let log = "";
  server.stderr.on("data", part => { log += part; });
  let browser;
  try {
    const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
    const { value: line } = await lines.next();
    assert.ok(line, log);
    const { origin, link } = JSON.parse(line);
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    const errors = [];

    const openWindow = async (url, cookies = null) => {
      const context = await browser.newContext();
      if (cookies) await context.addCookies(cookies);
      const page = await context.newPage();
      page.on("pageerror", error => errors.push(error.message));
      await page.goto(url);
      return { context, page };
    };

    const first = await openWindow(link);
    await first.page.getByRole("button", { name: "Sign in", exact: true }).click();
    await waitConnected(first.page);
    const cookies = await first.context.cookies();
    assert.ok(cookies.length > 0);

    const chatUrl = `${origin}/#s=rivet`;
    const second = await openWindow(chatUrl, cookies);
    await waitConnected(second.page);
    const third = await openWindow(chatUrl, cookies);
    await waitConnected(third.page);

    const fourth = await openWindow(chatUrl, cookies);
    await waitLimitNotice(fourth.page);
    assert.equal(await fourth.page.locator("#events").getByText(REPLY).count(), 0);
    // Stay past one retry cycle: the message must not revert to "Connection lost".
    await new Promise(resolve => setTimeout(resolve, 2500));
    await waitLimitNotice(fourth.page);
    for (const open of [first, second, third]) {
      assert.equal(await open.page.locator("#status-dot").getAttribute("data-state"), "ready");
    }

    // Closing one of the three open windows frees a slot, and the fourth connects by itself.
    await first.context.close();
    await waitConnected(fourth.page);

    // Three windows are open again, so a new fourth window still hits the limit.
    const fifth = await openWindow(chatUrl, cookies);
    await waitLimitNotice(fifth.page);
    assert.equal(await fifth.page.locator("#events").getByText(REPLY).count(), 0);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    server.stdin.end();
    await new Promise(resolve => {
      if (server.exitCode !== null) return resolve();
      const timer = setTimeout(() => { server.kill(); resolve(); }, 5000);
      server.once("exit", () => { clearTimeout(timer); resolve(); });
    });
  }
});
