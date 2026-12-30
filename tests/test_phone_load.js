const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { chromium, devices } = require("playwright");

async function withPhone(t, args, run) {
  const server = spawn("python3", ["-B", "tests/phone_server.py", ...args], {
    env: { ...process.env, PYTHONPATH: "." }, stdio: ["pipe", "pipe", "inherit"]
  });
  const exited = once(server, "exit");
  t.after(async () => {
    server.stdin.end();
    assert.equal((await exited)[0], 0);
  });
  const lines = createInterface({ input: server.stdout });
  const { value: link } = await lines[Symbol.asyncIterator]().next();
  assert.ok(link, "fixture server failed");
  const browser = await chromium.launch();
  try {
    // Only the isolated loopback fixture uses a self-signed certificate.
    const page = await browser.newPage({ ...devices["Pixel 5"], ignoreHTTPSErrors: true });
    await run(page, link);
  } finally {
    await browser.close();
  }
}

async function openAndSignIn(page, link) {
  await page.goto(link, { waitUntil: "domcontentloaded" });
  await page.getByRole("button", { name: "Sign in" }).click();
}

test("phone loads a real session and reconnects with its cookie", async t => {
  await withPhone(t, [], async (page, link) => {
    const errors = [];
    page.on("pageerror", error => errors.push(error.name));
    for (const first of [true, false]) {
      const responses = new Map();
      const record = response => responses.set(new URL(response.url()).pathname, response.status());
      page.on("response", record);
      if (first) {
        await page.goto(link, { waitUntil: "domcontentloaded" }).catch(() => {
          throw new Error("Could not open the fixture page");
        });
        const button = page.getByRole("button", { name: "Sign in" });
        await button.waitFor();
        assert.equal(await page.locator("#events").getByText("Fixture message").count(), 0);
        await button.click();
      } else {
        await page.reload({ waitUntil: "domcontentloaded" });
      }
      await page.locator("#events").getByText("Fixture message").waitFor({ timeout: 10000 });
      page.off("response", record);
      assert.equal(new URL(page.url()).hash.includes("key="), false);
      assert.equal(responses.get("/api/enroll"), first ? 200 : undefined);
      // On the second visit a page file may be answered with 304, "not changed". An answer of the API is always a new one.
      for (const path of ["/", "/app.js", "/messages/ui-messages.js", "/core/stream.js"]) {
        assert.ok((first ? [200] : [200, 304]).includes(responses.get(path)), `${path}: ${responses.get(path)}`);
      }
      for (const path of ["/api/sessions", "/api/events"]) assert.equal(responses.get(path), 200, path);
      assert.deepEqual(errors, []);
    }
  });
});

test("a used link says so in plain words", async t => {
  await withPhone(t, [], async (page, link) => {
    await openAndSignIn(page, link);
    await page.locator("#events").getByText("Fixture message").waitFor({ timeout: 10000 });
    await page.goto("about:blank");
    await openAndSignIn(page, link);
    const words = page.locator("#events .empty");
    await words.waitFor({ timeout: 10000 });
    assert.ok((await words.textContent()).includes("This link no longer works.\nAsk the owner for a new one."), "the plain sentence");
    assert.equal(await words.locator("a").getAttribute("href"),
      "https://github.com/fatherdoctor/parlor-room/blob/main/docs/sign-in.md");
    assert(!/parlor-room|enroll-device/.test(await words.textContent()), "no command of the terminal");
  });
});

test("a refused address and a missing answer have words of their own", async t => {
  await withPhone(t, [], async (page, link) => {
    let status = 403;
    await page.route("**/api/enroll", route => route.fulfill({ status, json: { error: "refused" } }));
    for (const words of ["does not accept this address", "did not answer"]) {
      await page.goto("about:blank");
      await openAndSignIn(page, link);
      await page.locator("#events").getByText(words).waitFor({ timeout: 10000 });
      status = 503;
    }
  });
});

test("a silent retry after a stream error recovers without a reload", async t => {
  await withPhone(t, ["--interrupt"], async (page, link) => {
    let streams = 0;
    page.on("request", req => {
      if (new URL(req.url()).pathname === "/api/events") streams++;
    });
    await openAndSignIn(page, link).catch(() => {
      throw new Error("Could not open the fixture page");
    });
    await page.locator("#events").getByText("Fixture message").waitFor({ timeout: 15000 });
    assert.equal(streams, 3);
  });
});
