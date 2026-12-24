// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The page of a site without an agent: "Add your first agent". The fake server is the one of tests/test_onboard_page.js.
const assert = require("node:assert/strict");
const { test } = require("node:test");
// The checks look for this name in a test file to know that it needs a browser.
require("playwright");
const { agentOf, until, withPage } = require("./test_onboard_page.js");

for (const width of [1280, 360]) {
  test(`at ${width} px the three steps: the command for each program, Copy, and the card in the third`, async () => {
    await withPage(async ({ page, server, cardIn }) => {
      const view = page.locator("#events .first-agent");
      await view.getByRole("heading", { name: "Add your first agent" }).waitFor();
      assert.equal(await view.locator(".steps > li").count(), 3);
      for (const program of ["codex", "agy", "claude"]) {
        await view.getByRole("button", { name: program, exact: true }).click();
        await view.getByText(`parlor-room start-agent ${program}`).waitFor();
        assert.doesNotMatch((await view.locator("code").allTextContents()).join("\n"), /\bjoin\b/);
        await view.getByRole("button", { name: "Copy" }).click();
        await page.waitForFunction(word => window.copied?.endsWith(` ${word}`), program);
        await view.getByRole("button", { name: "Copy", exact: true }).waitFor();
      }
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

test("without the routes the page names the site and says how to link an agent, and 503 is a line", async () => {
  const line = "The answers cannot be read.";
  for (const [status, json] of [[404, { error: "not_found" }], [403, { error: "not_allowed" }], [503, { error: "agents_off", line }]]) {
    await withPage(async ({ page }) => {
      const view = page.locator("#events .first-agent");
      if (status === 503) return view.getByText(line).waitFor();
      await view.getByRole("heading", { name: "Example site" }).waitFor();
      assert.match(await view.getByRole("link").getAttribute("href"), /\/docs\/linking-agents\.md$/);
      return assert.equal(await view.locator(".steps").count(), 0);
    }, { chats: [], refuse: word => word === "GET" ? { status, json } : null });
  }
});
