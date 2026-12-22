// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The queue of an agent from the press on Send to the entry in the conversation, with the real server and page
// (tests/queue_server.py plays the terminal). The person empties the queue, and sends the message again.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { test } = require("node:test");
const { chromium } = require("playwright");

const root = path.join(__dirname, "..");

test("a message that was taken out of the queue and sent again has one row, and its mark is right all the way",
  { skip: process.getuid?.() === 0 && "the gate needs an account that is not root" }, async () => {
    const server = spawn("python3", ["-B", "tests/queue_server.py"], {
      cwd: root, env: { ...process.env, PYTHONPATH: root }, stdio: ["pipe", "pipe", "inherit"],
    });
    const exited = once(server, "exit");
    const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
    let browser = null;
    try {
      const { value: link } = await lines.next();
      assert.ok(link, "the server did not start");
      const terminal = async act => {
        server.stdin.write(`${act}\n`);
        assert.equal((await lines.next()).value, "ok");
      };
      browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
      const page = await browser.newPage({ viewport: { width: 412, height: 892 }, isMobile: true, hasTouch: true });
      const errors = [];
      page.on("pageerror", error => errors.push(error.message));
      await page.goto(link);
      await page.getByRole("button", { name: "Sign in" }).click();
      await page.getByText("Fixture message").waitFor();
      await page.locator("#message:enabled").waitFor();

      const rows = () => page.locator(".message.user").evaluateAll(nodes => nodes.map(node =>
        [node.querySelector(".copy").textContent, node.querySelector(".receipt")?.dataset.word ?? null]));
      // Each look of the stream takes up to a second.
      const becomes = async (wanted, why) => {
        for (const end = Date.now() + 8000; Date.now() < end && JSON.stringify(await rows()) !== JSON.stringify(wanted);) await page.waitForTimeout(100);
        assert.deepEqual(await rows(), wanted, why);
      };
      await page.locator("#message").fill("Ship it");
      await page.locator("#send").tap();
      await becomes([["Ship it", "Received"]], "in the queue");
      await terminal("empty");
      await becomes([["Ship it", "Not sure"]], "nobody read it");
      const again = page.locator(".receipt .again");
      await again.tap();
      await page.locator(".receipt .again", { hasText: "Tap again" }).waitFor();
      await again.tap();
      await becomes([["Ship it", "Received"]], "in the queue again");
      // Longer than two looks: the old message must not take the new one back.
      await page.waitForTimeout(2500);
      assert.deepEqual(await rows(), [["Ship it", "Received"]]);
      await terminal("take");
      await page.waitForFunction(() => !document.querySelector('.message.user[data-message-id^="sent-"]'), null, { timeout: 8000 });
      assert.deepEqual(await rows(), [["Ship it", "Received"]], "the entry took the place of the row");
      assert.deepEqual(errors, []);
    } finally {
      await browser?.close();
      server.stdin.end();
      assert.equal((await exited)[0], 0);
    }
  });
