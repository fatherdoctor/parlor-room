// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Rooms made on the page: the button, the foot of the side menu, New room, and Agents. Answers in order and Room
// limits moved whole and unchanged to tests/test_rooms_page_split.js so each file stays under 600 working lines;
// Rename and Delete, and the one menu of the head, are in tests/test_rooms_page_more.js. A fake plays the routes of
// sections 7 and 8 of docs/designs/rooms-from-the-page.md, so no request leaves the test. Every name is invented.
// The fake, the invented agents and the page come from tests/rooms_page_rig.js.
const assert = require("node:assert/strict");
const { test } = require("node:test");
// CI reads this word in a test file to know that it needs a browser (checks.yml); the rig starts the browser.
require("playwright");
const { agent, chat, fixture, garden, moss, rivet, snapshotOf, until, withPage, WIDTHS } = require("./rooms_page_rig.js");
const vm = require("node:vm");
const { declarations, moduleScript } = require("./web_source.js");

// --- The button ---

for (const width of WIDTHS) {
  test(`at ${width} px the heading and the button stand with no room, each at its place`, async () => {
    await withPage(async ({ page, list, button, showList }) => {
      await showList();
      await button.waitFor();
      assert.equal(await button.count(), 1);
      assert.equal(await list.getByRole("heading", { name: /^Rooms/ }).count(), 1);
      const [box, around] = [await button.boundingBox(), await list.boundingBox()];
      if (width === 360) {
        assert.ok(box.width >= 44 && box.height >= 44, JSON.stringify(box));
        assert.ok(Math.abs(box.x + box.width - around.x - around.width) <= 1, "at the right end");
        assert.equal((await button.textContent()).trim(), "+", "a phone has only the plus");
      } else {
        const name = await page.locator(".wordmark").boundingBox();
        assert.equal(Math.round(box.height), 32, "2rem");
        assert.ok(name.y + name.height <= box.y && box.y + box.height <= around.y, "between the name of the site and the chats");
        assert.ok(Math.abs(box.x - around.x) <= 1 && Math.abs(box.width - around.width) <= 1, "as wide as the rows");
      }
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }, { width });
  });
}

for (const width of WIDTHS) {
  test(`at ${width} px the button of a site without any session stays when the list is drawn`, async () => {
    await withPage(async ({ server, button, refresh, list, showList, hasFocus }) => {
      await showList();
      await button.focus();
      const first = await button.elementHandle();
      await refresh();
      assert.equal(await hasFocus(button), true);
      server.chats = [chat];
      await refresh();
      await list.locator('[data-session="demo"]').waitFor({ state: "attached" });
      assert.equal(await first.evaluate(node => node.isConnected), true);
      // On a phone the first chat opens and closes the list, and the focus goes with it.
      if (width !== 360) assert.equal(await hasFocus(button), true);
    }, { width, chats: [] });
  });

  test(`at ${width} px a chat and a room that come leave the button its focus, and the order is right`, async () => {
    await withPage(async ({ page, server, list, button, refresh, showList, hasFocus }) => {
      await showList();
      await button.focus();
      server.chats = [chat, { ...chat, id: "late", label: "Late chat" }];
      server.rooms = [garden];
      await refresh();
      // The note of the order says nothing here, so a person sees and hears nothing of it.
      await until(() => list.evaluate(node => [...node.children]
        .filter(item => item.getAttribute("role") !== "status" || item.textContent)
        .map(item => item.dataset.session ?? item.dataset.group).join() === "agents,demo,late,rooms,r-1a2b3c4d"), "the order");
      assert.equal(await hasFocus(button), true);
    }, { width });
  });
}

// --- The foot of the side menu ---

test("on a wide page the foot has the person and the gear, and a long list scrolls above it", async () => {
  const chats = [chat, ...Array.from({ length: 40 }, (_, index) => ({ ...chat, id: `demo-${index}`, label: `Demo chat ${index}` }))];
  // The name that the person chose, and how high the foot is at each text size.
  for (const [site, name, size, height] of [[{}, "You", "standard", 44], [{ person: { name: "Juniper", look: null, face: "owl" } }, "Juniper", "large", 55]]) {
    await withPage(async ({ page, list, hasFocus }) => {
      await page.evaluate(word => { document.documentElement.dataset.textSize = word; }, size);
      const foot = page.locator(".rail-foot"), gear = foot.getByRole("button", { name: "Settings" });
      await foot.getByText(name, { exact: true }).waitFor();
      if (site.person) assert.equal(await foot.locator(".face").getAttribute("data-face"), "owl");
      const last = list.locator("[data-session]").last();
      await last.scrollIntoViewIfNeeded();
      const [box, row, face, person, wheel] = await Promise.all([foot, last, foot.locator(".face"), foot.getByText(name, { exact: true }), gear]
        .map(node => node.boundingBox()));
      assert.deepEqual([Math.round(box.x), Math.round(box.y + box.height), Math.round(box.height)], [0, 740, height], "at the lower left");
      assert.ok(row.y + row.height <= box.y, `the last chat is above the foot: ${JSON.stringify([row, box])}`);
      assert.ok(face.x + face.width <= person.x && person.x + person.width <= wheel.x, "the face, the name, the gear");
      assert.equal(await page.locator(".rail-foot .usage-ring").count(), 0, "no number, no ring");

      await gear.click();
      const dialog = page.locator("#settings-dialog[open]");
      await dialog.waitFor();
      await page.keyboard.press("Escape");
      await dialog.waitFor({ state: "detached" });
      assert.equal(await hasFocus(gear), true);
      await page.locator("#open-menu").click();
      assert.equal(await page.getByRole("menuitem", { name: "Settings", exact: true }).count(), 0);
    }, { chats, site });
  }
});

test("a phone shows the foot and no row above the list where the list is the page", async () => {
  await withPage(async ({ page, button }) => {
    await page.evaluate(() => { location.hash = ""; });
    await page.locator(".workspace[data-fresh]").waitFor();
    await page.locator("#session-rail .new-room").waitFor();
    assert.equal(await button.count(), 0, "the drawer is closed");
    assert.equal(await page.locator(".rail-foot").isVisible(), true);
    assert.equal(await page.locator(".new-room-row").isVisible(), false);
  }, { width: 360, chats: [chat, { ...chat, id: "late", label: "Late chat" }] });
});

test("what the answer of GET /api/rooms does to the button", async () => {
  const line = "Set agent_socket in the configuration once.";
  const cases = [
    [{ status: 404, json: { error: "not_found" } }, null],
    [{ status: 503, json: { error: "rooms_off", line } }, line],
    [{ status: 503, json: { error: line } }, line],
  ];
  for (const [answer, words] of cases) {
    await withPage(async ({ page, list, button }) => {
      await list.locator('[data-session="demo"]').waitFor();
      if (words) {
        await list.getByText(words).waitFor();
        assert.equal(await button.isDisabled(), true);
      } else {
        await page.waitForTimeout(200);
        assert.deepEqual(await list.locator("h2, .new-room").allTextContents(), ["Agents"]);
        assert.equal(await button.count(), 0);
      }
    }, { refuse: what => what === "GET" ? answer : null });
  }
});

// --- New room ---

for (const width of WIDTHS) {
  test(`at ${width} px a name and one tick make a room, and the page opens it`, async () => {
    const agents = [rivet, agent("kite", "Kite", "no_wake", "Reads only when its owner asks."),
      agent("scout", "Scout", "not_running", "Its session is not running."),
      agent("juniper", "Juniper", "not_linked", "Room access is off for this agent."),
      { ...agent("pebble", "Pebble"), kind: "runner" }];
    await withPage(async ({ page, server, dialog, button, showList }) => {
      await showList();
      await button.click();
      const create = dialog.getByRole("button", { name: "Create" });
      const row = id => dialog.locator(`[data-agent="${id}"]`);
      assert.deepEqual(await dialog.locator("[data-agent]").evaluateAll(rows => rows.map(node =>
        [node.dataset.agent, node.querySelectorAll("input").length])), [["rivet", 1], ["kite", 1], ["scout", 1], ["juniper", 0]]);
      for (const { id, line } of agents.slice(1, 4)) assert.ok((await row(id).textContent()).includes(line), id);
      // The row of an agent without room access links its sentence to the guide; the rows of the eligible agents do not.
      assert.match(await row("juniper").getByRole("link").getAttribute("href"), /^https:\/\/.+\/docs\/linking-agents\.md$/);
      for (const id of ["rivet", "kite", "scout"]) assert.equal(await row(id).getByRole("link").count(), 0, id);
      const color = id => row(id).locator(".agent-line").evaluate(node => getComputedStyle(node).color);
      assert.equal(await color("kite"), await color("scout"));
      assert.notEqual(await color("kite"), await color("juniper"));

      const box = await dialog.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= 740, JSON.stringify(box));
      if (width === 360) assert.ok(box.y + box.height >= 739 && box.width === 360, "a sheet from below");
      else assert.equal(Math.round(box.width), 544, "a compact desktop window");

      assert.equal(await create.isDisabled(), true);
      await dialog.getByLabel("Name", { exact: true }).fill(" Garden ");
      assert.equal(await create.isDisabled(), true, "a name alone");
      await row("kite").getByRole("checkbox").click();
      await create.click();
      await page.waitForFunction(() => window.testStream.url === "/api/room/events?room=r-00000001");
      assert.deepEqual(server.posts, [["/api/rooms", { label: "Garden", agents: ["kite"] }]]);
      assert.equal(new URL(page.url()).hash, "#s=r-00000001");
      assert.equal(await page.locator("dialog[open]").count(), 0);
    }, { width, agents });
  });
}

for (const [name, delayedList] of [
  ["on-time list", null],
  ["room missing until retry", route => route.fulfill({ json: { sessions: [chat] } })],
  ["stalled refresh until retry", () => {}],
]) {
  test(`opening a saved room with the ${name}`, async () => {
    await withPage(async ({ page, server, dialog, button }) => {
      let releaseCreate;
      const createResponse = new Promise(resolve => { releaseCreate = resolve; });
      await page.route("**/api/rooms", async route => {
        if (route.request().method() === "POST") await createResponse;
        return route.fallback();
      });
      let releaseList;
      const firstList = new Promise(resolve => { releaseList = resolve; });
      let listRequested = false;
      let recovering = false;
      await page.route("**/api/sessions?*", async route => {
        if (server.rooms.length && !recovering) {
          listRequested = true;
          await firstList;
          if (delayedList) return delayedList(route);
        }
        return route.fallback();
      });

      await button.click();
      await dialog.getByLabel("Name", { exact: true }).fill("Garden");
      await dialog.getByRole("checkbox", { name: /Rivet/ }).check();
      const create = dialog.getByRole("button", { name: "Create" });
      await create.click();
      assert.equal(await create.isDisabled(), true);
      releaseCreate();
      await until(() => listRequested, "a list request while opening the saved room");
      assert.equal(await create.isDisabled(), true);
      const [room] = server.rooms;
      releaseList();

      if (delayedList) {
        const retry = dialog.getByRole("button", { name: /refresh.*open/i });
        await retry.waitFor({ timeout: 6500 });
        await dialog.getByRole("status").filter({ hasText: /created/i }).waitFor();
        // A list that only comes late does not call an agent unreachable.
        assert.equal(await page.getByText("Unreachable").count(), 0);
        assert.notEqual(new URL(page.url()).hash, `#s=${room.id}`);
        recovering = true;
        await retry.click();
      }

      await page.waitForFunction(id => window.testStream.url === `/api/room/events?room=${id}`, room.id,
        { timeout: 6500 });
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(server.posts, [["/api/rooms", { label: "Garden", agents: ["rivet"] }]]);
    }, { chats: [chat, { ...chat, id: "other", label: "Other chat" }] });
  });
}

test("with no agent that can join the list is one line with a link to the docs", async () => {
  for (const agents of [[], [agent("juniper", "Juniper", "not_linked", "Room access is off for this agent.")]]) {
    await withPage(async ({ dialog, button }) => {
      await button.click();
      // The whole line, word for word: the line stands once, and its words are the new ones.
      const line = dialog.locator("p").filter({ hasText: "No agents can join rooms yet" });
      await line.waitFor();
      assert.equal(await line.count(), 1, "the line stands once");
      assert.equal(await line.textContent(), "No agents can join rooms yet. How to add one");
      const link = dialog.getByRole("link");
      assert.equal(await link.textContent(), "How to add one", "the words of the link");
      assert.match(await link.getAttribute("href"), /^https:\/\/.+\/docs\/linking-agents\.md$/, "the guide stays");
      assert.equal(await dialog.getByRole("checkbox").count(), 0);
    }, { agents });
  }
  // An eligible agent keeps the list of agents, and the line stands nowhere.
  await withPage(async ({ dialog, button }) => {
    await button.click();
    await dialog.locator('[data-agent="rivet"]').waitFor();
    assert.equal(await dialog.locator("p").filter({ hasText: "No agents can join rooms yet" }).count(), 0);
  });
});

// The same line without a browser: the module's own AgentList, run on its own, makes the line with the new words and
// the guide, so the words stand even where no browser runs the page.
test("the line about no agents, from the source of the module, names the new words", () => {
  const made = [];
  const html = (strings, ...values) => { const piece = { strings, values }; made.push(piece); return piece; };
  const code = declarations(["DOCS", "isLinked", "AgentList"], moduleScript("rooms/new-room.js"));
  vm.runInNewContext(`${code}\nAgentList({ rows: [], ticked: new Set() });`, { html });
  assert.equal(made.length, 1, "one piece, the line");
  const [line] = made;
  assert.match(line.strings.join(""), /No agents can join rooms yet\./);
  assert.match(line.strings.join(""), /How to add one/);
  assert.equal(line.values.length, 1, "the link takes the guide");
  assert.match(line.values[0], /\/docs\/linking-agents\.md$/);
});

test("the agent list shows the formal name, and the chat name beside the @ name when they differ", async () => {
  await withPage(async ({ dialog, button }) => {
    await button.click();
    const row = id => dialog.locator(`[data-agent="${id}"]`);
    assert.equal(await row("rivet").locator(".name").textContent(), "Review desk", "the formal name");
    assert.equal(await row("rivet").locator("small").first().textContent(), "Rivet · @rivet", "the chat name and the @ name");
    assert.equal(await row("moss").locator(".name").textContent(), "Moss", "the one name when they agree");
    assert.equal(await row("moss").locator("small").first().textContent(), "@moss");
  }, { agents: [{ ...rivet, list_name: "Review desk", profile: { name: "Rivet", look: null, face: null } }, moss] });
});

test("a refusal is one sentence, and the dialog keeps the name and the ticks", async () => {
  // The numbers are not the usual 8, so a sentence that does not read the answer fails. The first answer names no limit.
  const answers = [[{ error: "limit" }, /limit/], [{ error: "not_linked", agent: "rivet" }, /^Rivet is not linked/],
    [{ error: "limit", limit: "rooms", most: 5 }, /site.* 5 rooms/], [{ error: "limit", limit: "agents", most: 6 }, /room.* 6 agents/],
    [{ error: "limit", limit: "rooms_of_agent", most: 7, agent: "rivet" }, /^Rivet .* 7 rooms/]];
  for (const [json, words] of answers) {
    await withPage(async ({ dialog, button, server }) => {
      await button.click();
      await dialog.getByLabel("Name", { exact: true }).fill("Garden");
      await dialog.getByRole("checkbox", { name: /Rivet/ }).click();
      await dialog.getByRole("button", { name: "Create" }).click();
      await dialog.getByRole("alert").filter({ hasText: words }).waitFor();
      assert.equal(await dialog.getByLabel("Name", { exact: true }).inputValue(), "Garden");
      assert.equal(await dialog.getByRole("checkbox", { name: /Rivet/ }).isChecked(), true);
      assert.equal(server.posts.length, 1);
    }, { refuse: what => what === "/api/rooms" ? { status: 409, json } : null });
  }
});

test("by keyboard only: open, tick, create, close", async () => {
  await withPage(async ({ page, dialog, button, server, hasFocus }) => {
    await button.focus();
    await page.keyboard.press("Enter");
    await dialog.waitFor();
    await page.keyboard.press("Escape");
    // The dialog is closed a moment before its close is told, and a key in between would open the one that is going.
    await page.locator(".rooms-dialog").waitFor({ state: "detached" });
    assert.equal(await hasFocus(button), true);
    await page.keyboard.press("Enter");
    await dialog.waitFor();
    await page.keyboard.type("Garden");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Space");
    // The box of Moss, Cancel, Create.
    for (let step = 0; step < 3; step++) await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts, [["/api/rooms", { label: "Garden", agents: ["rivet"] }]]);
    assert.equal(await hasFocus(button), true);
  });
});

test("a label with markup is text", async () => {
  const label = "<img src=x onerror=alert(1)>";
  await withPage(async ({ page, dialog, choose }) => {
    await choose("Agents");
    await dialog.getByText(label).waitFor();
    await dialog.getByRole("button", { name: "Close" }).click();
    await choose("Delete room");
    await dialog.getByRole("heading", { name: label }).waitFor();
    assert.equal(await page.locator("img").count(), 0);
  }, { rooms: [{ ...garden, label }], agents: [rivet, { ...moss, label }] });
});

// --- Agents ---

for (const width of WIDTHS) {
  test(`at ${width} px a second agent comes in and goes: the sentences, and the "@" button`, async () => {
    await withPage(async ({ page, server, dialog, emit, dots, choose, hasFocus }) => {
      const at = page.getByRole("button", { name: "Mention a member" });
      const show = () => emit(snapshotOf(server.rooms[0]));
      await page.getByText("Every message is for Rivet: no @ is needed.").waitFor();
      assert.equal(await at.count(), 0);
      await page.locator(".room .composer textarea").fill("@");
      assert.equal(await page.locator(".picker").count(), 0);

      await choose("Agents");
      const box = dialog.getByRole("checkbox", { name: /Moss/ });
      assert.deepEqual([await dialog.getByRole("checkbox", { name: /Rivet/ }).isChecked(), await box.isChecked()], [true, false]);
      await box.click();
      const note = dialog.locator('[data-agent="moss"] [role=status]');
      await note.filter({ hasText: /^Moss joined\..* the 2 asks that are open\..*Two agents are here now\. Write @name or @everyone to ask\.$/ }).waitFor();
      await show();
      await at.waitFor({ state: "attached" });
      assert.match(await note.textContent(), /^Moss joined/, "it stands until the dialog closes");
      await box.click();
      await until(() => server.posts.length === 2, "the second request");
      await show();
      await at.waitFor({ state: "detached" });
      assert.deepEqual(server.posts.map(([route, body]) => [route, body]), [["/api/room/add", { room: garden.id, member: "moss" }],
        ["/api/room/remove", { room: garden.id, member: "moss" }]]);
      await page.keyboard.press("Escape");
      await until(() => hasFocus(dots), "the dots have the focus again");

      // From another device.
      await emit(snapshotOf({ ...garden, agents: ["rivet", "moss"] }));
      await at.waitFor();
      const { needs_mention: _, ...older } = snapshotOf(garden).room;
      await emit({ ...snapshotOf(garden), room: older });
      await page.getByText("Name a member with @").waitFor();
      assert.equal(await at.count(), 1, "a server that says nothing needs the @");
    }, { width, rooms: [garden], added: () => ({ open_asks: 2, needs_mention: true }) });
  });
}

test("a third agent joins without the words about two, and one with a taken @ name does not", async () => {
  const kite = agent("kite", "Kite"), pebble = agent("pebble", "Pebble");
  await withPage(async ({ emit, server, dialog, choose }) => {
    await emit(snapshotOf(server.rooms[0]));
    await choose("Agents");
    const note = id => dialog.locator(`[data-agent="${id}"] [role=status]`);
    await dialog.getByRole("checkbox", { name: /Kite/ }).click();
    await note("kite").filter({ hasText: "Kite joined. It starts at the newest message." }).waitFor();
    assert.doesNotMatch(await note("kite").textContent(), /Two agents/);
    await dialog.getByRole("checkbox", { name: /Pebble/ }).click();
    await note("pebble").filter({ hasText: "Pebble has the same @ name as another agent here." }).waitFor();
  }, { rooms: [{ ...garden, agents: ["rivet", "moss"] }], agents: [rivet, moss, kite, pebble], added: () => ({ needs_mention: true }),
    refuse: (what, body) => what === "/api/room/add" && body.member === "pebble"
      ? { status: 409, json: { error: "handle_taken", agent: "pebble" } } : null });
});

test("a tick that is refused goes back, with the limit that was hit", async () => {
  const answers = [[{}, /limit/], [{ limit: "agents", most: 6 }, /room.* 6 agents/],
    [{ limit: "rooms_of_agent", most: 7, agent: "moss" }, /^Moss .* 7 rooms/]];
  for (const [more, words] of answers) {
    await withPage(async ({ dialog, choose }) => {
      await choose("Agents");
      const box = dialog.getByRole("checkbox", { name: /Moss/ });
      await box.click();
      await dialog.locator('[data-agent="moss"] [role=status]').filter({ hasText: words }).waitFor();
      assert.equal(await box.isChecked(), false);
    }, { rooms: [garden], refuse: what => what === "/api/room/add" ? { status: 409, json: { error: "limit", ...more } } : null });
  }
});

test("an agent with a numbered @ name shows it in the sentence and in its row, also after it was taken out", async () => {
  await withPage(async ({ page, dialog, emit, choose }) => {
    const row = dialog.locator('[data-agent="moss"]'), handle = row.locator("small").first();
    const shows = word => until(async () => (await handle.textContent()).split(" · ").includes(word), `the row shows ${word}`);
    await choose("Agents");
    await shows("@moss");
    await dialog.getByRole("checkbox", { name: /Moss/ }).click();
    await row.getByRole("status").filter({ hasText: /^Moss joined\..*@moss2\b/ }).waitFor();
    await shows("@moss2");

    // From the room alone: a window that opens again knows nothing of the answer.
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    const both = snapshotOf({ ...garden, agents: ["rivet", "moss"] });
    both.members[1].handle = "moss2";
    await emit(both);
    await choose("Agents");
    await shows("@moss2");
    await emit(snapshotOf(garden, { removed: [{ id: "moss", handle: "moss2", label: "Moss", provider: "claude" }] }));
    await until(async () => !await dialog.getByRole("checkbox", { name: /Moss/ }).isChecked(), "Moss is out");
    await shows("@moss2");
  }, { rooms: [garden], added: () => ({ handle: "moss2" }) });
});

test("the Agents window says that the list could not be read, and not on an older server", async () => {
  const line = "Set agent_socket in the configuration once.";
  for (const [answer, words] of [[{ status: 503, json: { error: "rooms_off", line } }, line],
    [{ status: 500, json: { error: "internal" } }, "could not be read"], [{ status: 404, json: { error: "not_found" } }, null]]) {
    await withPage(async ({ page, server, dialog, emit, choose }) => {
      const alert = dialog.getByRole("alert");
      const before = server.asked;
      await choose("Agents");
      await dialog.locator('[data-agent="rivet"]').waitFor();
      await until(() => server.asked > before, "the window reads the list");
      if (!words) {
        await page.waitForTimeout(200);
        assert.equal(await alert.count(), 0);
        return;
      }
      await alert.filter({ hasText: "could not be read" }).filter({ hasText: words }).waitFor();
      // With nobody in the room either, the window must not say that no agent can join.
      await emit(snapshotOf({ ...garden, agents: [] }));
      await dialog.locator("[data-agent]").waitFor({ state: "detached" });
      assert.equal(await alert.count(), 1);
      assert.equal(await dialog.getByText("No agents can join rooms yet").count(), 0);
    }, { rooms: [garden], refuse: what => what === "GET" ? answer : null });
  }
});

test("a runner stands with its tick and cannot be changed", async () => {
  await withPage(async ({ dialog, emit, choose }) => {
    const snapshot = snapshotOf({ ...garden, agents: ["rivet", "pebble"] });
    snapshot.members[1].kind = "runner";
    await emit(snapshot);
    await choose("Agents");
    const box = dialog.getByRole("checkbox", { name: /Pebble/ });
    assert.deepEqual([await box.isChecked(), await box.isDisabled()], [true, true]);
  }, { rooms: [garden] });
});

test("a room with no agent offers Agents, with and without messages", async () => {
  await withPage(async ({ page, emit, dialog, dots, hasFocus }) => {
    for (const messages of [[], fixture.messages]) {
      await emit(snapshotOf({ ...garden, agents: [] }, { messages }));
      await page.getByText("No agent is in this room").waitFor();
      await until(async () => await page.locator(".feed .message").count() > 0 === messages.length > 0, "the messages stay");
    }
    await page.locator(".no-agents").getByRole("button", { name: "Agents" }).click();
    await dialog.waitFor();
    await emit(snapshotOf(garden));
    await page.locator(".no-agents").waitFor({ state: "detached" });
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    await until(() => hasFocus(dots), "the button is gone, so the dots have the focus");
  }, { rooms: [garden] });
});
