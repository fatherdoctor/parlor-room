// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// These tests cover chat onboarding, request polling, passkeys and sign-in links. They share the browser fixture
// in tests/test_onboard_page.js, which registers its own tests only when run directly.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
// The checks look for this name in a test file to know that it needs a browser.
require("playwright");
const { choose, png, snapshot, text } = require("./test_chat_files.js");
const { PLAIN, agentOf, allowedOf, until, withPage } = require("./test_onboard_page.js");
const { web } = require("./web_source.js");

// One module of the page as a node script, for the check of a read that gives no answer, which needs no browser.
const load = name => import(pathToFileURL(path.join(web, name)).href);

test("Say hello appears when the only snapshot arrives before the watch starts", async () => {
  await withPage(async ({ page, openChat }) => {
    await openChat("claude-kite");
    await page.waitForFunction(async () => {
      const { openAgent } = await import("/onboard/join-card.js");
      const { getState } = await import("/core/store.js");
      return openAgent(getState())?.write === true;
    });
    await page.evaluate(async data => {
      const { SayHello } = await import("/onboard/say-hello.js");
      const { html, render } = await import("/vendor/preact-htm.js");
      const host = document.createElement("div");
      host.id = "greeting-check";
      document.body.append(host);
      // Mount a fresh greeting in the open chat so its first draw sees the chat before the snapshot.
      const observe = MutationObserver.prototype.observe;
      MutationObserver.prototype.observe = function (target, options) {
        if (target.id === "events") {
          MutationObserver.prototype.observe = observe;
          window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(data) }));
        }
        return observe.call(this, target, options);
      };
      render(html`<${SayHello} />`, host);
    }, snapshot({ events: [] }));
    await page.locator("#greeting-check .say-hello").waitFor({ timeout: 3000 });
  }, { agents: [allowedOf("Kite")] });
});

test("Say hello leaves a staged attachment for the draft", async () => {
  const cases = [
    [text("notes.txt"), "Content of the file", "Remove the file"],
    [{ name: "dot.png", mimeType: "image/png", buffer: png }, "Picture 1", "Remove picture 1"],
  ];
  for (const [attachment, previewLabel, removeLabel] of cases) {
    await withPage(async ({ page, server, openChat, emit }) => {
      const uploads = [];
      await page.route(/\/api\/(file|picture)\?/, route => {
        uploads.push(route.request().method());
        return route.fulfill({ json: { id: "1".repeat(32) } });
      });
      await openChat("claude-kite");
      await emit(snapshot({ events: [] }));
      const hello = page.getByRole("button", { name: "Say hello" });
      await hello.waitFor();
      await choose(page, attachment);
      const preview = page.getByLabel(previewLabel, { exact: true });
      await preview.waitFor();
      const draft = "What should I plant?";
      const field = page.locator("#message");
      await field.fill(draft);
      assert.equal(await hello.isVisible(), false, attachment.name);
      assert.deepEqual(uploads, []);
      assert.deepEqual(server.posts, []);
      assert.equal(await field.inputValue(), draft);
      assert.equal(await preview.isVisible(), true);

      await page.getByRole("button", { name: removeLabel }).click();
      await hello.click();
      await until(() => server.posts.some(([word]) => word === "send"), "the greeting is sent");
      await hello.waitFor({ state: "hidden" });
      assert.deepEqual(uploads, []);
      assert.deepEqual(server.posts.map(([word]) => word), ["send"]);
      const [, sent] = server.posts[0];
      assert.ok(sent.text.trim() && sent.text !== draft);
      assert.equal(sent.file, undefined);
      assert.equal(sent.pictures?.length ?? 0, 0);
      assert.equal(await field.inputValue(), draft);
    }, { agents: [allowedOf("Kite")] });
  }
});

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
            // The connection and its switch stand below the line that is measured here.
            const below = node.querySelector(".agents-setting-connection");
            const row = box(node);
            return {
              row: { ...row, height: row.height - (below ? box(below).height : 0) },
              below: below && box(below).top, face: box(node.querySelector(".face")), name: box(node.querySelector(".agents-setting-name")),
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
          if (buttons.length === 4) assert.ok(row.below >= buttons[0].bottom, say);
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
      await lines.locator(":scope > p").waitFor();
      assert.match(await lines.textContent(), /Kite.*does not run/i);
      assert.equal(await lines.locator("code").count(), 0);
      await lines.getByRole("switch").click();
      await lines.getByRole("switch").waitFor({ state: "detached" });
      assert.deepEqual(server.posts, [["powers", { agent: "claude-kite", write: true }]]);
    }, { agents: [allowedOf("Kite", { program: "codex", running: false, write: false })] });
  });

  test("chat prompts offer a usable next step for each detected program", async () => {
    const cases = [
      ["claude", ["parlor-room start-agent claude"]],
      ["codex", ["parlor-room start-agent codex"]],
      ["agy", ["parlor-room start-agent agy"]],
      ["gemini", ["parlor-room join", "parlor-room start-agent claude"]],
    ];
    async function checkPrompt(prompt, program, commands) {
      await prompt.getByText(commands[0], { exact: true }).waitFor();
      assert.deepEqual(await prompt.locator("code").allTextContents(), commands, program);
      if (program === "gemini") {
        for (const meaning of [/Gemini CLI/i, /read/i, /terminal/i, /writ/i, /Codex/i, /Antigravity/i]) {
          assert.match(await prompt.textContent(), meaning);
        }
      }
    }
    for (const [program, commands] of cases) {
      await withPage(async ({ page, server, openChat }) => {
        await openChat("claude-kite");
        const lines = page.locator(".chat-lines");
        await lines.locator(".write-off > p").waitFor();
        assert.match(await lines.locator(":scope > p").textContent(), /does not run/i);
        assert.match(await lines.locator(".write-off > p").textContent(), /read only/i);
        assert.equal(await lines.locator("code").count(), 0);
        assert.deepEqual(server.posts, []);
      }, { agents: [allowedOf("Kite", { program, running: false, write: false, ...PLAIN })] });

      await withPage(async ({ page, talk, openChat }) => {
        await page.evaluate(id => localStorage.setItem("parlor-room:first-hello", id), "claude-kite");
        await page.reload();
        await openChat("claude-kite");
        await talk([{ id: "1", role: "user", text: "Hello from Parlor Room.", timestamp: 1766412100 },
          { id: "2", role: "assistant", text: "I work on the garden plan.", timestamp: 1766412101 }]);
        const after = page.locator(".after-hello");
        await checkPrompt(after.locator("p").filter({ has: page.locator("code") }), program, commands);
        assert.equal(await after.getByRole("button", { name: "New room" }).count(), 0);
      }, { agents: [allowedOf("Kite", { program })] });
    }
  });

  test("the empty page offers the three programs it can start", async () => {
    await withPage(async ({ page }) => {
      const buttons = page.locator("#events .programs button");
      await buttons.first().waitFor();
      assert.deepEqual(await buttons.allTextContents(), ["Claude Code", "Codex", "Antigravity"]);
    }, { chats: [] });
  });

  test("copy confirmation follows the displayed command", async t => {
    for (const timing of ["before completion", "after completion"]) {
      await t.test(timing, async () => {
        await withPage(async ({ page }) => {
          const programs = page.locator("#events .programs").getByRole("button");
          const command = page.locator("#events .command");
          const code = command.locator("code");
          const copy = command.getByRole("button");
          const idle = await copy.textContent();
          const original = await code.textContent();
          const pasted = () => page.evaluate(() => window.copied);
          if (timing === "before completion") {
            await page.evaluate(() => {
              const write = navigator.clipboard.writeText;
              navigator.clipboard.writeText = words => {
                navigator.clipboard.writeText = write;
                return new Promise(resolve => {
                  window.finishCopy = () => resolve(write(words));
                });
              };
            });
          }
          await copy.click();
          if (timing === "after completion") {
            await until(async () => await copy.textContent() !== idle, "the first copy is confirmed");
          }
          await programs.nth(1).click();
          const displayed = await code.textContent();
          assert.notEqual(displayed, original);
          if (timing === "before completion") await page.evaluate(() => window.finishCopy());
          assert.equal(await pasted(), original);
          assert.equal(await copy.textContent(), idle);
          await copy.click();
          await until(async () => await copy.textContent() !== idle, "the second copy is confirmed");
          assert.equal(await pasted(), displayed);
        }, { chats: [] });
      });
    }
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

// The first read of the agents list gives no answer at all: one that takes longer than the page waits for it, and one
// whose connection breaks. The page must not say then that there are no agents — the terminal of the agent tells its
// owner to press Allow — but the line of an answer that cannot be read, with the words that it tries again. What the
// person typed stays, and a later good read brings the request without a reload of the page.
function readTests() {
  const TYPED = "pebble";
  // One table of like cases: the answer that takes too long or the connection that breaks, with no chats and with one.
  const cases = [
    { name: "no answer in time, and no chats", slow: true, empty: true },
    { name: "no answer in time, and chats", slow: true, empty: false },
    { name: "a broken connection, and no chats", slow: false, empty: true },
    { name: "a broken connection, and chats", slow: false, empty: false },
  ];
  test("a read that gives no answer says so, tries again, and keeps what was typed", async () => {
    for (const { name, slow, empty } of cases) {
      await withPage(async ({ page, list, cardIn, refresh }) => {
        // The fake of tests/test_onboard_page.js asks for the agents while its page starts, so the fault goes into the
        // page itself and the page is read once more: then the first read of the page is the one that fails. The fault is
        // "slow" while the answer takes longer than the eight seconds the page waits for it, and "broken" when the
        // connection breaks.
        await page.addInitScript(initial => {
          window.readFault = initial;
          const send = window.fetch.bind(window);
          window.fetch = (url, options) => {
            if (!String(url).endsWith("/api/agents") || !window.readFault) return send(url, options);
            if (window.readFault !== "slow") return Promise.reject(new TypeError("Failed to fetch"));
            return new Promise(done => setTimeout(() => done(send(url, options)), 9000));
          };
        }, slow ? "slow" : "broken");
        const fault = value => page.evaluate(word => { window.readFault = word; }, value);
        await page.reload();
        await page.waitForFunction(() => document.documentElement.dataset.look);
        const place = empty ? page.locator("#events") : list;
        const line = place.locator(".agents-line");
        const card = cardIn(place, "Rivet");
        // The first read fails: the page says that it cannot read the requests, and not that there are none.
        await line.waitFor({ timeout: 20000 });
        assert.match(await line.textContent(), /tries again/, name);
        assert.equal(await page.getByText("No agents yet.").count(), 0, name);
        assert.equal(await card.count(), 0, name);
        // A later good read brings the request, and the line goes with it. Nothing was reloaded.
        await fault(null);
        await refresh();
        await card.waitFor({ timeout: 20000 });
        assert.equal(await page.locator(".agents-line").count(), 0, name);
        // The next read fails again, and what the person typed stays and comes back with the good read after it. This
        // fault is the broken one: the slow one would hold this check for eight seconds again.
        await card.getByLabel("@ name").fill(TYPED);
        await fault("broken");
        await refresh();
        await line.waitFor({ timeout: 20000 });
        assert.equal(await card.count(), 0, name);
        await fault(null);
        await refresh();
        await card.waitFor({ timeout: 20000 });
        assert.equal(await card.getByLabel("@ name").inputValue(), TYPED, name);
        assert.equal(await page.locator(".agents-line").count(), 0, name);
      }, { agents: [agentOf("Rivet")], chats: empty ? [] : undefined });
    }
  });

  // The same promise on objects of its own, with no browser, so the words stand in one place a test can read. One read
  // takes longer than the page waits for it, one gives no answer at all because its connection breaks, and one answers
  // with a plain 500 that says nothing about who asks. The page says then that it cannot read the requests and that it
  // tries again; it keeps what it knew and what the person typed, and the next good read clears the line.
  const NO_ANSWER = "The requests to join cannot be read now. The page tries again.";
  async function noAnswerOnObjects() {
    const { FakeNode, fakeDocument, memoryStorage } = require("./test_device_prefs.js");
    const rivet = agentOf("Rivet");
    // "slow": the read never answers. false: its connection breaks. "refused": an answer that says nothing about the
    // requests. true: it gives its answer.
    let read = true;
    // The timer of node, before the stand-in below cuts the long waits of this check.
    const wait = globalThis.setTimeout;
    // Every stand-in goes back afterwards, whatever the answer, so the check cannot reach another one of the file.
    const kept = { document: globalThis.document, localStorage: globalThis.localStorage, window: globalThis.window,
      fetch: globalThis.fetch, setTimeout: wait, requestAnimationFrame: globalThis.requestAnimationFrame,
      cancelAnimationFrame: globalThis.cancelAnimationFrame, MutationObserver: globalThis.MutationObserver };
    Object.assign(globalThis, {
      document: fakeDocument([]),
      localStorage: memoryStorage(),
      window: Object.assign(new FakeNode("window"), { matchMedia: () => ({ matches: false }) }),
      requestAnimationFrame: callback => setTimeout(callback, 0),
      cancelAnimationFrame: clearTimeout,
      MutationObserver: class { observe() {} disconnect() {} },
      // The eight seconds the page waits for a read are the timer of node here, so a wait of that length is cut to
      // nothing and the check does not spend eight seconds on it. No other wait of this check is that long.
      setTimeout: (callback, ms, ...rest) => wait(callback, ms >= 5000 ? 0 : ms, ...rest),
      fetch: async () => {
        if (read === "slow") return new Promise(() => {});
        if (read === false) throw new TypeError("Failed to fetch");
        if (read === "refused") return { ok: false, status: 500, json: async () => ({ error: "server" }) };
        return { ok: true, status: 200, json: async () => ({ agents: [structuredClone(rivet)] }) };
      },
    });
    try {
      const { agentsState, JoinCard, loadAgents } = await load("onboard/join-card.js");
      const { html, render } = await load("vendor/preact-htm.js");
      await loadAgents();
      assert.equal(agentsState().state, "ready");
      // The card of Rivet, and what the person types in its @ name.
      const host = new FakeNode("div");
      render(html`<${JoinCard} agent=${rivet} />`, host);
      const field = host.all(node => node.localName === "input" && node.id.endsWith("-handle"))[0];
      assert.ok(field, "the card has its @ name field");
      // Preact names the event of a prop like onInput after the node: the stand-in of tests/test_device_prefs.js has no
      // "oninput", so the card holds "Input" (tests/test_onboard_page.js, the check of the late chat).
      field.value = TYPED;
      const typed = { type: "Input", detail: 1, target: field, currentTarget: field, preventDefault() {} };
      for (const callback of field.listeners.Input ?? []) callback.call(field, typed);
      assert.equal(agentsState().drafts["claude-rivet"].handle, TYPED, "the card keeps what the person typed");
      const known = agentsState();
      // A read that takes longer than the page waits for it: it never answers.
      read = "slow";
      await loadAgents();
      assert.equal(agentsState().state, "off", "the page says that the requests cannot be read");
      assert.equal(agentsState().line, NO_ANSWER, "a read that takes too long");
      assert.deepEqual(agentsState().agents, known.agents, "what the page knew stays");
      assert.equal(agentsState().drafts, known.drafts, "what the person typed stays");
      // A read whose connection breaks: no answer, and no status with it.
      read = false;
      await loadAgents();
      assert.equal(agentsState().state, "off");
      assert.equal(agentsState().line, NO_ANSWER, "a read whose connection breaks");
      assert.deepEqual(agentsState().agents, known.agents);
      assert.equal(agentsState().drafts, known.drafts);
      // An answer of its own, a plain 500: it says nothing about who asks, so the page says the same and tries again.
      read = "refused";
      await loadAgents();
      assert.equal(agentsState().state, "off");
      assert.equal(agentsState().line, NO_ANSWER, "an answer that says nothing about the requests");
      assert.deepEqual(agentsState().agents, known.agents);
      assert.equal(agentsState().drafts, known.drafts);
      read = true;
      await loadAgents();
      assert.equal(agentsState().state, "ready");
      assert.equal(agentsState().line, "", "the good read clears the line");
      assert.deepEqual(agentsState().drafts["claude-rivet"], { handle: TYPED }, "the card comes back with its @ name");
      // The card draws again after each write. It must have done so before the stand-ins go back.
      await new Promise(resolve => setTimeout(resolve, 5));
    } finally {
      Object.assign(globalThis, kept);
    }
  }

  test("a read that gives no answer about the requests says so on objects of its own", noAnswerOnObjects);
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
      await page.locator("#events").getByText("Ask the owner for a new one.").waitFor();
    }, { start: link, signedIn: false, refuse: word => word === "enroll" ? { status: 401, json: { error: "refused" } } : null });
  });
}

if (require.main === module) {
  laterTests();
  askingTests();
  readTests();
  signInTests();
  passkeyTests();
}
