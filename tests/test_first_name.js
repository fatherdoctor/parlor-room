// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The question for a chat name, in the chat of an agent that the person has just allowed. The last test runs the real server
// on loopback (tests/test_settings_api.py --serve); the others use the fake of tests/test_onboard_page.js. All names and
// messages are invented.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const path = require("node:path");
const { createInterface } = require("node:readline");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { PLAIN, agentOf, allowedOf, until, withPage } = require("./test_onboard_page.js");

const ID = "claude-rivet";
const ASK = "Ask for a pitch";
const NAME = "Name it yourself";
const SKIP = "Skip";
const REPLY = [{ id: "1", role: "user", text: "Please pitch.", timestamp: 1766412100 },
  { id: "2", role: "assistant", text: "Here is one.\n\n[pitch]\nname: Gruff\nlook: rose\nvoice: Dry.", timestamp: 1766412101 }];

const questionOf = page => page.locator(".name-question");
const buttonOf = (page, name) => page.getByRole("button", { name, exact: true });
const draftOf = page => page.locator("#message").inputValue();

// The fake with what the server says about the names: `given` has it for each agent, and a new one is asked for. `refuse`
// gives the answer of a save that is refused, or null.
async function withNames(run, { given = {}, refuse = () => null, ...options } = {}) {
  await withPage(async tools => {
    const { page, server } = tools;
    const saves = [];
    await page.route(url => url.pathname === "/api/sessions", route => {
      server.reads += 1;
      const allowed = server.agents.filter(({ state }) => state === "allowed");
      return route.fulfill({ json: { site: { name: "Example site" }, sessions: allowed.map(({ id, label, can_write, write }) =>
        ({ id, label, provider: "claude", kind: "session", send: can_write && write, given: given[id] ?? { ask_name: true } })) } });
    });
    await page.route(url => url.pathname === "/api/settings/chat", route => {
      const body = route.request().postDataJSON();
      saves.push(body);
      const refused = refuse(saves.length);
      if (refused) return route.fulfill(refused);
      const { chat, ask_name: _, ...values } = body;
      given[chat] = values;
      return route.fulfill({ json: { chat, agent: chat, given: values } });
    });
    await tools.refresh();
    await run({ ...tools, given, saves });
  }, { chats: [], ...options });
}

for (const width of [1280, 360]) {
  test(`at ${width} px: allow, ask for a pitch, and use the name`, async () => {
    await withNames(async ({ page, server, saves, cardIn, streamOf, talk, hasFocus }) => {
      const fits = async () => assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth
        && document.querySelector(".name-cards").scrollWidth <= document.querySelector(".name-cards").clientWidth), "nothing scrolls sideways");
      await cardIn(page.locator("#events"), "Rivet").getByRole("button", { name: "Allow" }).click();
      await streamOf(ID);
      await talk();
      await questionOf(page).getByText("Give Rivet a chat name?").waitFor();
      await fits();
      if (width === 360) {
        for (const name of [ASK, NAME, SKIP]) {
          const box = await buttonOf(page, name).boundingBox();
          assert.ok(box.width >= 44 && box.height >= 44, `${name}: ${box.width} x ${box.height}`);
        }
      }

      // The request joins a text that the person began, once, and only the person sends it.
      await page.locator("#message").fill("My own words");
      await buttonOf(page, ASK).click();
      await buttonOf(page, ASK).click();
      const draft = await draftOf(page);
      assert.match(draft, /^My own words\n[^]*\n\[pitch\]\nname: .+\nlook: .+/);
      assert.equal(draft.split("[pitch]").length, 2, "one request");
      assert.ok(!draft.includes("@everyone"));
      assert.equal(await hasFocus(page.locator("#message")), true);
      assert.deepEqual([server.posts.map(([word]) => word), saves], [["allow"], []]);

      await talk(REPLY);
      await buttonOf(page, "Use Gruff").click();
      await questionOf(page).waitFor({ state: "detached" });
      await page.locator(".name-cards").getByText("Gruff is now used.").waitFor();
      assert.deepEqual(saves, [{ chat: ID, room_name: "Gruff", look: "rose" }]);
      await fits();
    }, { width, agents: [agentOf("Rivet")] });
  });
}

test("Skip stays after a refusal, and then ends the question", async () => {
  await withNames(async ({ page, saves, openChat, talk, refresh }) => {
    await openChat(ID);
    await talk();
    await buttonOf(page, SKIP).click();
    await questionOf(page).getByRole("status").filter({ hasText: /\S/ }).waitFor();
    await buttonOf(page, SKIP).click();
    await questionOf(page).waitFor({ state: "detached" });
    assert.equal(await page.evaluate(() => document.activeElement !== document.body), true, "the focus is not lost");
    await refresh();
    assert.equal(await questionOf(page).count(), 0);
    assert.deepEqual(saves, Array(2).fill({ chat: ID, ask_name: false }));
  }, { agents: [allowedOf("Rivet")],
    refuse: count => count === 1 ? { status: 503, json: { error: "room_unavailable" } } : null });
});

test("Name it yourself opens the dialog, and its name ends the question", async () => {
  await withNames(async ({ page, saves, openChat, talk }) => {
    await openChat(ID);
    await talk();
    await buttonOf(page, NAME).click();
    const dialog = page.locator("dialog.rename[open]");
    await dialog.getByRole("heading", { name: "Name and icon of Rivet" }).waitFor();
    await dialog.locator("#rename-name").fill("Gruff");
    await dialog.getByRole("button", { name: "Save" }).click();
    await dialog.waitFor({ state: "detached" });
    await questionOf(page).waitFor({ state: "detached" });
    assert.deepEqual(saves, [{ chat: ID, room_name: "Gruff" }]);
  }, { agents: [allowedOf("Rivet")] });
});

test("who is asked for, and with which choices", async () => {
  const cases = [
    ["a new agent", {}, { ask_name: true }, [ASK, NAME, SKIP]],
    ["the page may not write", { write: false }, { ask_name: true }, [NAME, SKIP]],
    ["a plain terminal", { ...PLAIN, write: false, wake: false }, { ask_name: true }, [NAME, SKIP]],
    ["an answer, or an agent from before", {}, {}, []],
  ];
  for (const [what, extra, row, expected] of cases) {
    await withNames(async ({ page, given, openChat, talk, refresh }) => {
      await openChat(ID);
      // The pitch shows that the end of the chat is drawn, also where nothing is asked.
      await talk(REPLY);
      await buttonOf(page, "Use Gruff").waitFor();
      assert.deepEqual(await page.locator(".name-question button").allTextContents(), expected, what);
      // The answer of another device.
      given[ID] = {};
      await refresh();
      await until(async () => await questionOf(page).count() === 0, what);
    }, { agents: [allowedOf("Rivet", extra)], given: { [ID]: row } });
  }
});

test("on the real server: the first agent, allow, a pitch, its name on two devices, and a new room", { timeout: 90000 }, async () => {
  const root = path.join(__dirname, "..");
  const server = spawn("python3", ["-B", "tests/test_settings_api.py", "--serve"], {
    cwd: root, env: { ...process.env, PYTHONPATH: root }, stdio: ["pipe", "pipe", "inherit"],
  });
  const exited = once(server, "exit");
  const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
  let browser = null;
  try {
    const { value } = await lines.next();
    assert.ok(value, "the server did not start");
    const { origin, cookie, devices } = JSON.parse(value);
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    const errors = [];
    const open = async (device, hash = "") => {
      const context = await browser.newContext({ viewport: { width: 1280, height: 740 } });
      await context.addCookies([{ name: cookie, value: device, domain: "127.0.0.1", path: "/api", httpOnly: true, sameSite: "Strict" }]);
      const page = await context.newPage();
      page.on("pageerror", error => errors.push(error.message));
      await page.goto(`${origin}/${hash}`);
      await page.waitForFunction(() => document.documentElement.dataset.look);
      return page;
    };
    // The page asks for its list again when it is looked at.
    const look = (page, check, words) => until(async () => {
      await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
      return check();
    }, words);

    const first = await open(devices[0]);
    await first.locator("#events").getByText("Add your first agent").waitFor();
    server.stdin.write("rivet\n");
    assert.equal((await lines.next()).value, "rivet");
    const card = first.locator('#events .join-card[data-agent="rivet"]');
    await look(first, () => card.isVisible(), "the agent asks to join");
    await card.getByRole("button", { name: "Allow" }).click();
    await first.waitForURL(/#s=rivet$/);
    await questionOf(first).waitFor();
    const second = await open(devices[1], "#s=rivet");
    await questionOf(second).waitFor();

    await buttonOf(first, ASK).click();
    await first.waitForFunction(() => {
      const send = document.getElementById("send");
      return !send.hidden && !send.disabled && send.getAttribute("aria-disabled") !== "true";
    });
    await first.locator("#send").click();
    await buttonOf(first, "Use Gruff").click();
    await questionOf(first).waitFor({ state: "detached" });
    await look(second, async () => await questionOf(second).count() === 0, "the other device asks no more");

    await first.locator("#session-rail").getByRole("button", { name: "New room" }).click();
    const dialog = first.locator("dialog.rooms-dialog[open]");
    await dialog.getByLabel("Name", { exact: true }).fill("Garden");
    await dialog.locator('[data-agent="rivet"] .agent-row input').setChecked(true);
    await dialog.getByRole("button", { name: "Create" }).click();
    await first.waitForURL(/#s=r-[0-9a-f]{8}$/);
    await first.locator(".empty-room").getByRole("button", { name: "Write to Gruff" }).waitFor();
    for (const name of [ASK, NAME, SKIP]) assert.equal(await buttonOf(first, name).count(), 0, name);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    server.stdin.end();
    assert.equal((await exited)[0], 0);
  }
});
