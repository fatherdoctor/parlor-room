// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The page of a site without an agent: "Add your first agent". The fake server is the one of tests/test_onboard_page.js.
const assert = require("node:assert/strict");
const { test } = require("node:test");
// The checks look for this name in a test file to know that it needs a browser.
require("playwright");
const { agentOf, until, withPage } = require("./test_onboard_page.js");

for (const width of [1280, 360]) {
  test(`at ${width} px the three steps: the name of each program, its command, Copy, and the card in the third`, async () => {
    await withPage(async ({ page, server, cardIn }) => {
      const view = page.locator("#events .first-agent");
      await view.getByRole("heading", { name: "Add your first agent" }).waitFor();
      assert.equal(await view.locator(".steps > li").count(), 3);
      // One table of like cases: the name on the button and the word in the command. The page starts no agent, so the
      // person needs the command there and it stays with its Copy button; the command keeps the word of the program.
      for (const [name, word] of [["Claude Code", "claude"], ["Codex", "codex"], ["Antigravity", "agy"]]) {
        assert.equal(await view.getByRole("button", { name, exact: true }).count(), 1, name);
        await view.getByRole("button", { name, exact: true }).click();
        await view.getByText(`parlor-room start-agent ${word}`).waitFor();
        await view.getByRole("button", { name: "Copy" }).click();
        await page.waitForFunction(text => window.copied === text, `parlor-room start-agent ${word}`);
        await view.getByRole("button", { name: "Copy", exact: true }).waitFor();
      }
      assert.equal(await view.locator(".programs").getByRole("button").count(), 3, "three choices");
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      server.agents.push(agentOf("Rivet"));
      await cardIn(view, "Rivet").waitFor({ timeout: 4000 });
      assert.equal(await view.locator(".pulse").count(), 0, "the card has the place of the pulse");
    }, { width, chats: [] });
  });
}

test("the pulse stops in a hidden page", async () => {
  await withPage(async ({ page, hide }) => {
    const pulse = page.locator("#events .pulse");
    const moves = () => pulse.evaluate(node => getComputedStyle(node).animationName !== "none");
    await pulse.waitFor();
    assert.equal(await moves(), true);
    await hide(true);
    await until(async () => !await moves(), "it stands still");
    await hide(false);
    await until(moves, "it goes on");
  }, { chats: [] });
});

test("a refresh of the empty list keeps the typed word and the focus", async () => {
  await withPage(async ({ page, cardIn, refresh, hasFocus }) => {
    const field = cardIn(page.locator("#events"), "Moss").getByLabel("@ name");
    await field.fill("pebble");
    await refresh();
    await refresh();
    await page.waitForTimeout(100);
    assert.deepEqual([await field.inputValue(), await hasFocus(field)], ["pebble", true]);
  }, { chats: [], agents: [agentOf("Moss")] });
});

test("with every agent put off the page still offers each one", async () => {
  await withPage(async ({ page, cardIn }) => {
    const view = page.locator("#events .first-agent");
    await view.getByRole("button", { name: "Allow Moss" }).click();
    await cardIn(view, "Moss").waitFor();
  }, { chats: [], agents: [agentOf("Moss", { state: "not_now" })] });
});

test("the card of an agent that asks: the program by name, the name of its folder, and what the two switches do", async () => {
  await withPage(async ({ page, cardIn }) => {
    const card = cardIn(page.locator("#events"), "Moss");
    await card.waitFor();
    // Beside the @ name stand the name of the program and the name of the folder. The raw path of the folder, the word
    // of the command and the command itself do not stand on the card.
    const where = (await card.locator(".join-where").textContent()).replace(/\s+/g, " ");
    assert.deepEqual([where.includes("Claude Code"), where.includes("moss"), where.includes("~/work"),
      await card.locator("code").count()], [true, true, false, 0]);
    // The two switches say what they do, in the words of the page and not of the terminal.
    assert.deepEqual(await card.locator(".power span").evaluateAll(nodes => nodes.map(node => node.textContent)),
      ["You can write to it", "Let rooms wake this agent"]);
  }, { chats: [], agents: [agentOf("Moss")] });
});

test("without the routes the page names the site and says how to link an agent, and 503 is a line", async () => {
  const line = "The answers cannot be read.";
  for (const [status, json] of [[404, { error: "not_found" }], [403, { error: "not_allowed" }], [503, { error: "agents_off", line }]]) {
    await withPage(async ({ page }) => {
      const view = page.locator("#events .first-agent");
      if (status === 503) return view.getByText(line).waitFor();
      await view.getByRole("heading", { name: "Example site" }).waitFor();
      // No agent on the site: the page holds no command, and the one link goes to the page of the guide.
      assert.equal(await view.locator(".command").count(), 0);
      assert.ok((await view.locator("p").first().textContent())
        .includes("Add an existing agent to start a conversation"), "the words of the empty list");
      const link = view.getByRole("link");
      assert.match(await link.getAttribute("href"), /\/docs\/linking-agents\.md$/);
      assert.equal(await link.textContent(), "How to link an agent");
      assert.equal(await view.locator(".steps").count(), 0);
    }, { chats: [], refuse: word => word === "GET" ? { status, json } : null });
  }
});
