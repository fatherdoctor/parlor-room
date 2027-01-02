// Run with playwright and Chromium: the checks on GitHub look for the first word. Set CHROMIUM_PATH to use a system browser.
// The menu of a face stays on top while new messages come. The page is in room_menu_page.js.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { quiet, withRoom, planner } = require("./room_menu_page.js");

for (const [width, height] of [[390, 844], [1280, 800]]) {
  test(`at ${width} px the menu of a face at a message stays on top while new messages come`, async () => {
    await withRoom(async ({ page, emit, menu, items }) => {
      const face = page.locator('.message[data-seq="414"] button.name');
      await face.click();
      await menu.waitFor();
      const added = [416, 417].map(seq => ({ id: String(seq).padStart(32, "0"), seq, kind: "message", role: "assistant",
        text: `Line ${seq}`, timestamp: 1797725000 + seq, sender_id: planner.id, mentions: [] }));
      await emit({ ...quiet, messages: [...quiet.messages, ...added] });
      await page.locator('.feed [data-seq="417"]').waitFor({ state: "attached" });
      assert.equal(await menu.evaluate(node => node.matches(":modal")), true, "still modal");
      for (const name of await items()) await menu.getByRole("menuitem", { name, exact: true }).click({ trial: true, timeout: 3000 });
      await page.keyboard.press("Escape");
      await menu.waitFor({ state: "detached" });
      assert.equal(await face.evaluate(node => node === document.activeElement), true);
    }, { viewport: { width, height } });
  });
}
