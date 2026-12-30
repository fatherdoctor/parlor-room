// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The states that come after the first agent, how often the page asks, the page of a site with passkeys and a
// sign-in link: these checks moved whole and unchanged from tests/test_onboard_page.js, so that each of the two
// files stays at most 600 working lines. This file takes its helpers (withPage, the invented agents and until)
// from that file, which starts no test of its own when this file is started, so no check runs twice. Every name is
// invented. The count of tests did not change with the move: 19 test declarations in the two files together, 12
// here (12 tests, no loop of its own around one) and 7 in tests/test_onboard_page.js (9 tests), so 21 run in all.
const assert = require("node:assert/strict");
const { test } = require("node:test");
// The checks look for this name in a test file to know that it needs a browser.
require("playwright");
const { agentOf, allowedOf, until, withPage } = require("./test_onboard_page.js");

function laterTests() {
  test("each state has its places: the list, Add another agent and the details", async () => {
    const agents = [agentOf("Rivet"), agentOf("Moss", { state: "not_now" }), allowedOf("Kite"), agentOf("Scout", { state: "taken_back" })];
    await withPage(async ({ page, server, list, cardIn, openChat, openDetails }) => {
      await cardIn(list, "Rivet").waitFor();
      assert.equal(await list.locator(".join-card").count(), 1);
      assert.deepEqual(await list.locator("[data-session]").evaluateAll(rows => rows.map(row => row.dataset.session)), ["demo", "claude-kite"]);
      // An agent that the answer does not have has no switch.
      for (const [id, count] of [["demo", 0], ["claude-kite", 2]]) {
        await openChat(id);
        const details = await openDetails();
        await until(async () => await details.getByRole("switch").count() === count, id);
        await page.keyboard.press("Escape");
      }
      await page.locator("#session-rail").getByRole("button", { name: "Add another agent" }).click();
      const dialog = page.locator("dialog.rooms-dialog[open]");
      await cardIn(dialog, "Rivet").waitFor();
      assert.deepEqual(await dialog.locator(".put-off > span").allTextContents(), ["Moss · Not now", "Scout · Taken back"]);
      await dialog.getByRole("button", { name: "Allow Scout" }).click();
      const card = cardIn(dialog, "Scout");
      await card.waitFor();
      assert.equal(server.posts.length, 0, "the button only opens the card");
      await card.getByRole("button", { name: "Allow" }).click();
      await dialog.waitFor({ state: "detached" });
      await page.waitForFunction(() => location.hash === "#s=claude-scout");
    }, { agents });
  });

  test("a switch of the details: taken, and refused", async () => {
    for (const refused of [false, true]) {
      await withPage(async ({ server, openChat, openDetails }) => {
        await openChat("claude-kite");
        const details = await openDetails();
        const wake = details.getByRole("switch").nth(1);
        await wake.click();
        await until(() => server.posts.length === 1, "one request");
        assert.deepEqual(server.posts, [["powers", { agent: "claude-kite", wake: false }]]);
        if (refused) await details.getByRole("alert").filter({ hasText: "Not stored." }).waitFor();
        await until(async () => await wake.isChecked() === refused, "the switch shows what counts");
      }, { agents: [allowedOf("Kite")],
        refuse: word => refused && word === "powers" ? { status: 503, json: { error: "agents_off", line: "Not stored." } } : null });
    }
  });

  test("Remove access asks once: Cancel sends nothing, yes takes the agent out of the list", async () => {
    await withPage(async ({ page, server, list, streamOf, openChat, openDetails, hasFocus }) => {
      await openChat("claude-kite");
      const details = await openDetails();
      await details.getByRole("button", { name: "Remove access" }).click();
      const cancel = details.getByRole("button", { name: "Cancel" });
      await until(() => hasFocus(cancel), "the focus is on Cancel");
      await cancel.click();
      await cancel.waitFor({ state: "detached" });
      assert.equal(server.posts.length, 0);
      await details.getByRole("button", { name: "Remove access" }).click();
      await cancel.waitFor();
      await details.getByRole("button", { name: "Remove access" }).click();
      await page.locator("#events").getByText("Choose an agent or a room").waitFor();
      await streamOf("claude-kite"); // No other chat is opened.
      assert.deepEqual(server.posts, [["take-back", { agent: "claude-kite" }]]);
      assert.equal(await list.locator('[data-session="claude-kite"]').count(), 0);
      assert.equal(await page.locator("dialog[open]").count(), 0);
    }, { agents: [allowedOf("Kite")] });
  });

  test("the row of an agent in Settings is short, and its buttons stand in one line", async () => {
    const layouts = [
      { width: 360, twoLines: true },
      { width: 390, twoLines: true },
      { width: 390, twoLines: true, largeText: true },
      { width: 768, twoLines: true },
      { width: 1180, twoLines: false },
      { width: 2560, twoLines: false },
    ];
    for (const { width, twoLines, largeText } of layouts) {
      await withPage(async ({ page, server }) => {
        const phone = width < 700;
        server.hidden = [{ id: "claude-moss", label: "Moss" }];
        await page.locator("#session-list, #mobile-session-list").getByText("Rivet").first().waitFor({ state: "attached" });
        if (!await page.locator("#rail-settings").isVisible()) await page.locator("#open-sessions").click();
        await page.locator("#rail-settings").click();
        const dialog = page.locator("#settings-dialog");
        if (!phone) await dialog.getByRole("button", { name: "Agents", exact: true }).click();
        await dialog.getByRole("button", { name: "Show", exact: true }).waitFor();
        const rows = dialog.locator(".agents-setting-row");
        const rivet = rows.filter({ hasText: "Rivet" });
        await rivet.locator(".agents-setting-actions").getByRole("button").nth(3).waitFor();
        if (largeText) {
          await page.addStyleTag({ content: ".agents-setting-actions > button { font-size: 24px; }" });
        }
        const seen = await rows.evaluateAll(nodes => {
          const box = item => item.getBoundingClientRect().toJSON();
          const words = button => {
            const range = document.createRange();
            range.selectNodeContents(button);
            return box(range);
          };
          return nodes.map(node => {
            const actions = node.querySelector(".agents-setting-actions");
            const buttons = [...actions.querySelectorAll("button")];
            const title = node.parentNode.querySelector("h4");
            return {
              row: box(node), face: box(node.querySelector(".face")), name: box(node.querySelector(".agents-setting-name")),
              arrows: [...node.querySelectorAll(".agent-move")].map(box),
              buttons: buttons.map(box), words: buttons.map(words), cut: actions.scrollWidth - actions.clientWidth,
              gap: box(title.nextElementSibling.querySelector("span")).top - box(title).bottom,
            };
          });
        });
        assert.ok(seen.length >= 2, String(width));
        assert.ok(seen.some(row => row.buttons.length === 4), String(width));
        for (const row of seen) {
          const say = `${width} px${largeText ? " with large text" : ""}: ${JSON.stringify(row)}`;
          const { buttons, words, arrows, face, name } = row;
          assert.ok(buttons.every(({ top }) => Math.abs(top - buttons[0].top) < 1), say);
          assert.ok(words.slice(1).every(({ left }, index) => left - words[index].right >= 8), say);
          if (largeText && buttons.length === 4) assert.ok(row.cut > 0, say);
          if (!largeText && width > 360) assert.ok(row.cut <= 0, say);
          assert.ok(Math.abs(row.gap - 8) <= 1, say);
          assert.equal(arrows.length, 2, say);
          assert.ok(arrows.every(({ left }, index) => Math.abs(left - seen[0].arrows[index].left) < 1), say);
          assert.ok(Math.abs(arrows[1].right - row.row.right) < 1, say);
          assert.ok(arrows.every(({ top, bottom }) => top < face.bottom && bottom > face.top), say);
          if (twoLines) {
            assert.ok(row.row.height <= 104, say);
            if (phone) assert.ok(buttons.every(({ height }) => height >= 44), say);
            assert.ok(buttons[0].top >= name.bottom && buttons[0].left >= name.left - 1, say);
          } else {
            assert.ok(Math.abs(row.row.height - face.height - 8) <= 1, say);
            assert.ok(buttons.at(-1).right <= arrows[0].left, say);
          }
        }
      }, { width, agents: [allowedOf("Rivet")] });
    }
  });

  test("a chat says that its agent does not run, and has the switch while the page may not write", async () => {
    await withPage(async ({ page, server, openChat }) => {
      await openChat("claude-kite");
      const lines = page.locator(".chat-lines");
      for (const words of ["parlor-room start-agent codex", "~/work/kite"]) await lines.getByText(words).waitFor();
      await lines.getByRole("switch").click();
      await lines.getByRole("switch").waitFor({ state: "detached" });
      assert.deepEqual(server.posts, [["powers", { agent: "claude-kite", write: true }]]);
    }, { agents: [allowedOf("Kite", { program: "codex", running: false, write: false })] });
  });

  test("New room: a switch in the row of an agent that is not woken, and no @ with one agent", async () => {
    await withPage(async ({ page, server, streamOf }) => {
      await page.locator("#session-rail").getByRole("button", { name: "New room" }).click();
      const row = page.locator('dialog.rooms-dialog[open] [data-agent="claude-kite"]');
      await row.getByRole("switch").click();
      await until(() => row.getByRole("checkbox").isChecked(), "it is ticked when it can be woken");
      assert.deepEqual(server.posts, [["powers", { agent: "claude-kite", wake: true }]]);
      await page.getByLabel("Name", { exact: true }).fill("Team");
      await page.getByRole("button", { name: "Create" }).click();
      await streamOf("r-00000001");
      assert.equal(await page.locator(".room .composer textarea").inputValue(), "");
    }, { chats: [], agents: [allowedOf("Kite", { wake: false })] });
  });
}

function askingTests() {
  test("how often the page asks: closed, open, hidden and after a change", async () => {
    await withPage(async ({ page, server, openChat, openDetails, hide }) => {
      await openChat("claude-kite");
      await page.waitForTimeout(300);
      const during = async ms => {
        const before = server.asked;
        await page.waitForTimeout(ms);
        return server.asked - before;
      };
      assert.equal(await during(2500), 0, "closed: only with the list, every 10 seconds");
      const before = server.asked;
      const details = await openDetails();
      await details.getByRole("switch").first().click();
      await until(() => server.asked > before, "after its own change");
      await page.keyboard.press("Escape");
      await page.getByRole("button", { name: "Add another agent" }).click();
      const open = await during(5000);
      assert.ok(open >= 2 && open <= 4, `open: ${open} in 5 seconds`);
      await hide(true);
      await page.waitForTimeout(200);
      assert.equal(await during(2500), 0, "hidden");
    }, { agents: [allowedOf("Kite")] });
  });

  test("403 and 404 leave the page as before, and 503 is one quiet line", async () => {
    const line = "The answers cannot be read.";
    for (const [status, json] of [[403, { error: "not_allowed" }], [404, { error: "not_found" }], [503, { error: "agents_off", line }]]) {
      await withPage(async ({ page, server, list, openDetails }) => {
        await until(() => server.asked > 0, "the page asks");
        if (status === 503) await list.getByText(line).waitFor();
        await page.waitForTimeout(200);
        assert.equal(await page.locator(".join-card, .chat-lines > *").count(), 0, String(status));
        assert.equal(await page.getByRole("button", { name: "Add another agent" }).count(), status === 503 ? 1 : 0);
        assert.equal(await (await openDetails()).getByRole("switch").count(), 0);
      }, { agents: [agentOf("Rivet")], refuse: word => word === "GET" ? { status, json } : null });
    }
  });
}

// The page of a site with passkeys. Every touch is cancelled, and its dialog's title is kept.
const usePasskeys = page => page.evaluate(async () => {
  window.titles = [];
  Object.defineProperty(navigator, "credentials", { value: { get: async () => {
    window.titles.push(document.getElementById("touch-title").textContent.replace("Confirm it is you: ", ""));
    throw new DOMException("No", "NotAllowedError");
  } } });
  (await import("/core/me.js")).setMe({ account: "account-rivet", role: "owner", capabilities: ["read", "write", "administer"],
    mail: [], devices: [], mode: "passkey" });
});
const touchNeeded = { status: 401, json: { error: "touch_needed", publicKey: { challenge: "AA" } } };
const CANCELLED = "Cancelled. Nothing was changed.";

function passkeyTests() {
  test("in passkey mode each act names what it gives, and a cancel changes nothing", async () => {
    await withPage(async ({ page, list, cardIn, openChat, openDetails }) => {
      await cardIn(list, "Moss").getByRole("switch").nth(1).click();
      await usePasskeys(page);
      const all = list.locator(".join-all");
      await all.getByRole("button", { name: "Allow all 2" }).click();
      await all.getByText(CANCELLED).waitFor();
      const card = cardIn(list, "Rivet");
      await card.getByRole("button", { name: "Allow", exact: true }).click();
      await card.getByText(CANCELLED).waitFor();
      await openChat("claude-kite");
      const wake = (await openDetails()).getByRole("switch").nth(1);
      await wake.click();
      await page.locator("#details-dialog").getByText(CANCELLED).waitFor();
      assert.equal(await wake.isChecked(), false);
      assert.deepEqual(await page.evaluate(() => window.titles), [
        "allow Rivet and Moss to join: you can write to Rivet and Moss; the room can wake Rivet",
        "allow Rivet to join: you can write to it, the room can wake it",
        "let the room wake Kite",
      ]);
    }, { agents: [agentOf("Rivet"), agentOf("Moss"), allowedOf("Kite", { wake: false })],
      refuse: word => word === "allow" || word === "powers" ? touchNeeded : null });
  });

  test("Allow all sends what the cards show, shows a refusal at its card and guesses no name", async () => {
    let refused = true;
    await withPage(async ({ page, server, list, cardIn }) => {
      const field = cardIn(list, "Moss").getByLabel("@ name");
      await field.fill("");
      assert.equal(await list.locator(".join-all").count(), 0, "not in link mode");
      await usePasskeys(page);
      const press = () => list.getByRole("button", { name: "Allow all 2" }).click();
      await press();
      await cardIn(list, "Moss").getByRole("alert").filter({ hasText: /letters/ }).waitFor();
      assert.equal(server.posts.length, 0);
      await field.fill("@Scout");
      await cardIn(list, "Moss").getByRole("switch").nth(0).click();
      await press();
      await cardIn(list, "Moss").getByRole("alert").filter({ hasText: "Another agent has this @ name" }).waitFor();
      refused = false;
      await press();
      await list.locator(".join-card, .join-all").first().waitFor({ state: "detached" });
      await until(async () => await list.locator(".join-card").count() === 0, "all cards go");
      await page.locator('#session-list [data-session="claude-moss"]').waitFor({ state: "attached", timeout: 3000 });
      assert.deepEqual(server.posts.at(-1), ["allow", { agents: [
        { agent: "claude-rivet", handle: "rivet", write: true, wake: true },
        { agent: "claude-moss", handle: "scout", write: false, wake: true },
      ] }]);
      assert.equal(new URL(page.url()).hash, "#s=demo");
    }, { start: "#s=demo", agents: [agentOf("Rivet"), agentOf("Moss")],
      refuse: word => word === "allow" && refused ? { status: 409, json: { error: "handle_taken", refused: "claude-moss" } } : null });
  });
}

function signInTests() {
  const field = "key";
  const link = `#${new URLSearchParams([[field, "value"]])}`;
  const isUsed = ([word]) => word === "enroll";

  test("a look at a sign-in link uses nothing up, and one press signs in", async () => {
    await withPage(async ({ page, server, streamOf }) => {
      const button = page.getByRole("button", { name: "Sign in" });
      await button.waitFor();
      await page.waitForTimeout(200);
      assert.deepEqual([server.posts.length, new URL(page.url()).hash], [0, ""]);
      await button.evaluate(node => { node.click(); node.click(); });
      await streamOf("demo");
      assert.deepEqual(server.posts.filter(isUsed), [["enroll", { [field]: "value" }]]);
    }, { start: link, signedIn: false });
  });

  test("a used link says to ask the owner for a new one", async () => {
    await withPage(async ({ page }) => {
      await page.getByRole("button", { name: "Sign in" }).click();
      await page.locator("#events").getByText("Ask the owner for a new sign-in link").waitFor();
    }, { start: link, signedIn: false, refuse: word => word === "enroll" ? { status: 401, json: { error: "refused" } } : null });
  });
}

if (require.main === module) {
  laterTests();
  askingTests();
  signInTests();
  passkeyTests();
}
