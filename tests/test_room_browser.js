// The tests of the page below run with Playwright and Chromium (set CHROMIUM_PATH for a system browser) and are
// skipped without them, as in tests/test_chat_files.js; the last test reads the module of the menu and runs in any case.
// The page of the room against the whole room of tests/test_room_whole.py: the real server, stream, database, wake
// controller and runner. Two windows are two signed-in devices. All names and messages are invented.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const path = require("node:path");
const vm = require("node:vm");
const { createInterface } = require("node:readline");
const { test: runTest } = require("node:test");
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // The last test reads the module of the menu and needs no browser.
}
// The tests of the page need Chromium; without Playwright they are skipped, so this file runs anywhere.
const test = (name, fn) => runTest(name, chromium ? {} : { skip: "Playwright is not installed" }, fn);
const { web, moduleScript } = require("./web_source.js");

const root = path.join(__dirname, "..");
const NOTES = 60; // the messages that the room holds at the start

async function withRoom(run) {
  const server = spawn("python3", ["-B", "tests/test_room_whole.py", "--serve"], {
    cwd: root, env: { ...process.env, PYTHONPATH: root }, stdio: ["pipe", "pipe", "inherit"],
  });
  const exited = once(server, "exit");
  const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
  let browser = null;
  try {
    const { value } = await lines.next();
    assert.ok(value, "the room did not start");
    const { origin, cookie, tokens } = JSON.parse(value);
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    const errors = [];
    const windows = [];
    for (const token of tokens) {
      const context = await browser.newContext({ viewport: { width: 1280, height: 720 } });
      await context.addCookies([{ name: cookie, value: token, domain: "127.0.0.1", path: "/api", httpOnly: true, sameSite: "Strict" }]);
      const page = await context.newPage();
      page.on("pageerror", error => errors.push(error.message));
      await page.goto(`${origin}/#s=desk`);
      await page.waitForFunction(() => document.documentElement.dataset.look);
      await message(page, NOTES).waitFor();
      windows.push(page);
    }
    // Moves the clock of the room, and tells how often each live agent took a wake.
    async function later(seconds) {
      server.stdin.write(`${seconds}\n`);
      return JSON.parse((await lines.next()).value);
    }
    await run({ first: windows[0], second: windows[1], later });
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    server.stdin.end();
    assert.equal((await exited)[0], 0);
  }
}

// The real programs: `parlor-room serve`, the wake endpoint, the runner and the member command, with invented agents.
test("a person asks everyone in the page of the real server, and both agents answer", async () => {
  const house = spawn("python3", ["-B", "tests/test_room_live.py", "--serve"], {
    cwd: root, env: { ...process.env, PYTHONPATH: root }, stdio: ["pipe", "pipe", "inherit"],
  });
  const exited = once(house, "exit");
  let browser = null;
  try {
    const { value } = await createInterface({ input: house.stdout })[Symbol.asyncIterator]().next();
    assert.ok(value, "the house did not open");
    const { origin, cookie, token } = JSON.parse(value);
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    await context.addCookies([{ name: cookie, value: token, domain: "127.0.0.1", path: "/api", httpOnly: true, sameSite: "Strict" }]);
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(origin);
    // The chat list names the room, and is the whole page on the first visit of a person.
    await page.locator("#session-list button.session-button[data-session=desk]").click();
    await send(page, "@everyone who is here?");
    for (const words of ["Read and done.", "Planned."]) await page.locator(".feed .message", { hasText: words }).waitFor();
    assert.equal(await page.locator(".feed .message").count(), 3);
    // The name in a message is bold on every screen, "@everyone" included (look-clubhouse/look.css).
    const weight = () => page.locator(".feed .mention").first().evaluate(node => getComputedStyle(node).fontWeight);
    for (const [width, wanted] of [[390, "700"], [1180, "700"]]) {
      await page.setViewportSize({ width, height: 844 });
      assert.equal(await weight(), wanted, `the mention at ${width} px`);
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    house.stdin.end();
    assert.equal((await exited)[0], 0);
  }
});

const message = (page, seq) => page.locator(`.feed [data-seq="${seq}"]`);
const field = page => page.locator(".room .composer textarea");
const face = (page, words) => page.locator(".room-side").getByRole("button", { name: new RegExp(`^${words.replace(", ", " ?, ")}$`) });
const portrait = (page, words) => page.locator(".room-side .member", { has: page.getByRole("button", { name: new RegExp(`^${words.replace(", ", " ?, ")}$`) }) }).locator(".face");

async function send(page, text) {
  await field(page).fill(text);
  await page.locator(".room .send-button").click();
  await page.waitForFunction(() => document.querySelector(".room .composer textarea").value === "");
}

const view = page => page.evaluate(() => ({
  messages: [...document.querySelectorAll(".feed .message")].map(row => [row.dataset.seq, row.querySelector(".copy").textContent]),
  faces: [...document.querySelectorAll('.room-side .member[data-color]:not([data-role]) button.name')].map(button => button.textContent),
}));

// Each window has a stream of its own, so one can be a second behind the other.
async function same(first, second) {
  let views;
  for (const end = Date.now() + 5000; Date.now() < end; await first.waitForTimeout(100)) {
    views = [await view(first), await view(second)];
    if (JSON.stringify(views[0]) === JSON.stringify(views[1])) return views[0];
  }
  assert.deepEqual(views[0], views[1]);
}

test("two windows show the same state, and the busy sign comes and goes", async () => {
  await withRoom(async ({ first, second }) => {
    await send(first, "@planner please plan the day");
    await Promise.all([first, second].map(page => portrait(page, "Planner, busy").and(page.locator('[data-busy="true"]')).waitFor()));
    await Promise.all([first, second].map(page => page.locator(".feed .message", { hasText: "Planned for" }).waitFor()));
    await Promise.all([first, second].map(page => face(page, "Planner").waitFor()));
    const { messages, faces } = await same(first, second);
    assert.deepEqual(faces, ["Reviewer", "Checker", "Planner"]);
    assert.deepEqual(messages.map(([seq]) => Number(seq)), Array.from({ length: NOTES + 2 }, (_, index) => index + 1));
  });
});

test("a reconnect loses no draft and no message, and the feed does not jump", async () => {
  await withRoom(async ({ first, second }) => {
    const middle = message(first, 30);
    const top = () => middle.evaluate(row => row.getBoundingClientRect().top);
    await field(first).fill("Half a thought");
    await middle.evaluate(row => row.scrollIntoView({ block: "center", behavior: "instant" }));
    const before = await top();

    await first.context().setOffline(true);
    await first.locator(".room .send-line", { hasText: "Connection lost" }).waitFor();
    await send(second, "Written while the other window was away.");
    await message(second, NOTES + 1).waitFor();
    await first.context().setOffline(false);
    await message(first, NOTES + 1).waitFor({ state: "attached" });

    assert.equal(await field(first).inputValue(), "Half a thought");
    const after = await top();
    assert.ok(Math.abs(after - before) <= 1, `the feed moved from ${before} to ${after}`);
    await same(first, second);
  });
});

test("the menu of a face does each of its five things", async () => {
  await withRoom(async ({ first, second, later }) => {
    const menu = first.locator("dialog.member-menu[open]");
    const choose = name => menu.getByRole("menuitem", { name, exact: true }).click();
    const says = words => menu.locator(".menu-note", { hasText: words }).waitFor();

    // Nudge: the agent took a wake and did not read, so it gets one more.
    await send(first, "@reviewer please review the plan");
    assert.equal((await later(0)).reviewer, 1);
    await later(61);
    await face(first, "Reviewer").click();
    await choose("Nudge");
    await says("Asked to look.");
    assert.equal((await later(0)).reviewer, 2);

    // Mute, and back. The other window shows it.
    await choose("Mute");
    await face(second, "Reviewer, muted").waitFor();
    await choose("Unmute");
    await face(second, "Reviewer").waitFor();

    // Remove, after the question.
    await choose("Remove from room");
    await menu.getByRole("button", { name: "Remove", exact: true }).click();
    await menu.waitFor({ state: "detached" });
    await face(second, "Reviewer").waitFor({ state: "detached" });

    // Agents, in the menu of the head, brings it back on both pages, because the agent has no face now.
    await face(first, "Reviewer").waitFor({ state: "detached" });
    await first.getByRole("button", { name: "More", exact: true }).click();
    await first.getByRole("menuitem", { name: "Agents", exact: true }).click();
    const agents = first.locator("dialog.room-dialog[open]");
    await agents.getByRole("checkbox", { name: /^Reviewer/ }).click();
    await agents.getByText(/^Reviewer joined\./).waitFor();
    await Promise.all([first, second].map(page => face(page, "Reviewer").waitFor()));
    await first.keyboard.press("Escape");

    // Open chat goes to the agent's own chat.
    await face(first, "Reviewer").click();
    await choose("Open chat");
    await first.waitForFunction(() => location.hash === "#s=claude-a" && !document.querySelector(".room"));
  });
});

// The words of the entries of the menu of a face, from its own module and with no browser: the real MemberMenu draws
// its own tree with the real html of the page, read as a module the way tests/test_vendor_hash.js reads it. The hooks
// need a render, and the face and the name need the page, so they stand in; the entries are the real ones. It stands
// here and not in tests/test_room_menu.js, which holds the menu on a page and is near the 600 counted lines that
// tests/test_line_ceilings.py allows.
runTest("the member menu says Open chat for the agent that has a chat in the list, and has no such entry without one", async () => {
  const bytes = fs.readFileSync(path.join(web, "vendor/preact-htm.js"));
  const { html } = await import(`data:text/javascript;base64,${bytes.toString("base64")}`);
  const env = vm.createContext({
    html, matchMedia: () => ({ matches: false }),
    useRef: value => ({ current: value }), useState: value => [value, () => {}], useLayoutEffect: () => {},
    Face: () => null, SiteName: () => null, formalName: member => member.label ?? null,
    memberName: member => member.label ?? member.handle, providerWords: () => "Agent", stateWords: () => "",
  });
  vm.runInContext(moduleScript("room-feed/member-menu.js"), env);
  const draw = open => vm.runInContext(`MemberMenu({ roomId: "desk", member: { id: "claude-a", handle: "claude-a",
    label: "Reviewer", color: "amber", provider: "claude", muted: false }, offers: ["nudge", "mute", "remove"],
    listName: null, rename: null, onClose: () => {}, openChat: ${open ? "(() => {})" : "null"} })`, env);
  // The words one node holds, in the order of the tree.
  const words = value => {
    if (typeof value === "string") return value;
    if (Array.isArray(value)) return value.map(words).join("");
    return value && typeof value === "object" ? words(value.props?.children) : "";
  };
  const entries = (node, found = []) => {
    if (Array.isArray(node)) node.forEach(one => entries(one, found));
    else if (node && typeof node === "object") {
      if (node.props?.role === "menuitem") found.push(words(node));
      entries(node.props?.children, found);
    }
    return found;
  };
  const table = [[true, ["Open chat", "Nudge", "Mute", "Remove from room"], "the agent has a chat in the list"],
    [false, ["Nudge", "Mute", "Remove from room"], "the agent has no chat in the list"]];
  for (const [open, expected, why] of table) assert.deepEqual(entries(draw(open)), expected, why);
});
