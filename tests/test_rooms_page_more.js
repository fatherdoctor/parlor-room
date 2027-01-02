// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Rename and Delete, and the one menu of the head: these checks moved whole and unchanged from
// tests/test_rooms_page.js, so that each of the two files stays under 1,000 lines. The fake server, the invented
// agents and the page itself come from tests/rooms_page_rig.js, which both files take them from, so no request
// leaves a test. Every name is invented. The count of tests did not change with the move: 45 test declarations in
// the two files together, and the 59 cases their loops make, as before.
const assert = require("node:assert/strict");
const { test } = require("node:test");
// CI reads this word in a test file to know that it needs a browser (checks.yml); the rig starts the browser.
require("playwright");
const { garden, snapshotOf, until, withPage, WIDTHS } = require("./rooms_page_rig.js");

// --- Rename and Delete ---

for (const width of WIDTHS) {
  test(`at ${width} px Rename edits the name in place: Escape leaves it, Enter saves it`, async () => {
    await withPage(async ({ page, server, dots, choose, hasFocus }) => {
      const field = page.getByRole("textbox", { name: "Name of the room" });
      const title = page.locator(".room-title h1");
      await choose("Rename");
      await field.fill("Orchard");
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.keyboard.press("Escape");
      await field.waitFor({ state: "detached" });
      assert.equal(await title.textContent(), "Garden");
      assert.deepEqual([server.posts.length, await hasFocus(dots)], [0, true]);

      await choose("Rename");
      await field.fill("Orchard");
      await page.keyboard.press("Enter");
      await field.waitFor({ state: "detached" });
      assert.deepEqual(server.posts, [["/api/rooms/rename", { room: garden.id, revision: 3, label: "Orchard" }]]);
      assert.equal(await hasFocus(dots), true);
    }, { width, rooms: [garden] });
  });
}

for (const width of [1440, 412]) {
  test(`at ${width} px Rename changes the picture of a room, and Standard brings the first one back`, async () => {
    const orchard = { ...garden, id: "r-00000002", label: "Orchard", given: { face: "plant" } };
    await withPage(async ({ page, server, dots, choose, refresh, emit, hasFocus }) => {
      const pictureOf = id => page.locator(`#session-list [data-session="${id}"] .face`).getAttribute("data-face");
      const pictures = page.getByRole("group", { name: "Picture in the list of chats" });
      const pressed = () => pictures.locator('[aria-pressed="true"]').evaluateAll(nodes => nodes.map(node => node.title));
      const pick = async name => {
        await choose("Rename");
        await pictures.getByRole("button", { name }).click();
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await page.getByRole("button", { name: "Save", exact: true }).click();
        await pictures.waitFor({ state: "detached" });
        assert.equal(await hasFocus(dots), true);
      };
      assert.deepEqual([await pictureOf(garden.id), await pictureOf(orchard.id)], ["house", "plant"]);
      await choose("Rename");
      assert.deepEqual(await pressed(), ["Standard: House"]);
      assert.equal(await pictures.getByRole("button", { name: "Plant, used by Orchard" }).isDisabled(), true);
      await page.keyboard.press("Escape");
      await pictures.waitFor({ state: "detached" });
      assert.equal(server.posts.length, 0);

      await pick("Lamp");
      // The name did not change, so only the picture is sent.
      assert.deepEqual(server.posts, [["/api/settings/chat", { chat: garden.id, name: null, look: null, face: "lamp" }]]);
      assert.equal(await pictureOf(garden.id), "lamp", "at once");

      await page.reload();
      await page.waitForFunction(() => window.testStream);
      await emit(snapshotOf(garden));
      await page.locator(".room-title h1", { hasText: "Garden" }).waitFor();
      await until(async () => await pictureOf(garden.id) === "lamp", "the server keeps it");
      await pick("Standard");
      assert.equal(server.posts.at(-1)[1].face, null);
      assert.equal(await pictureOf(garden.id), "house");

      server.rooms[0].given = { face: "castle" };
      await refresh();
      assert.equal(await pictureOf(garden.id), "house", "a word that no picture has is the standard one");
    }, { width, rooms: [garden, orchard] });
  });
}

test("a rename after one of another device shows the new name and one sentence", async () => {
  await withPage(async ({ page, server, choose }) => {
    const before = server.asked;
    await choose("Rename");
    const field = page.getByRole("textbox", { name: "Name of the room" });
    await field.fill("Orchard");
    await until(() => server.asked > before, "the form reads the revision");
    Object.assign(server.rooms[0], { label: "Meadow", revision: 4 });
    await page.keyboard.press("Enter");
    await page.getByRole("alert").filter({ hasText: "Meadow" }).waitFor();
    assert.equal(await field.inputValue(), "Meadow");
    await field.fill("Orchard");
    await page.keyboard.press("Enter");
    await field.waitFor({ state: "detached" });
    assert.deepEqual(server.posts.map(([, { revision }]) => revision), [3, 4]);
  }, { rooms: [garden], refuse: (what, body, server) => what === "/api/rooms/rename" && body.revision !== server.rooms[0].revision
    ? { status: 409, json: { error: "stale" } } : null });
});

test("Delete room asks once; the box is off each time, and Cancel sends nothing", async () => {
  for (const erase of [false, true]) {
    await withPage(async ({ page, server, dialog, dots, choose, hasFocus }) => {
      const box = dialog.getByRole("checkbox", { name: "Remove the messages too" });
      await choose("Delete room");
      const kept = dialog.getByText("The server keeps the room’s messages."), erased = dialog.getByText("erased for good");
      await kept.waitFor();
      assert.equal(await erased.count(), 0, "a clear box erases nothing");
      const question = await dialog.boundingBox();
      assert.equal(Math.round(question.width), 440);
      assert.ok(Math.abs(question.x + question.width / 2 - 640) < 2);
      assert.deepEqual(await dialog.locator(".actions button").allTextContents(), ["Cancel", "Delete"]);
      assert.equal(await hasFocus(dialog.getByRole("button", { name: "Cancel" })), true);
      await box.click();
      await erased.waitFor();
      assert.equal(await kept.count(), 0, "a ticked box keeps nothing");
      await dialog.getByRole("button", { name: "Cancel" }).click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual([server.posts.length, await hasFocus(dots)], [0, true]);

      await choose("Delete room");
      assert.equal(await box.isChecked(), false);
      if (erase) await box.click();
      await dialog.getByRole("button", { name: "Delete", exact: true }).click();
      await page.locator("#events").getByText("Choose an agent or a room").waitFor();
      assert.deepEqual(server.posts, [["/api/rooms/delete", { room: garden.id, revision: 3, remove_messages: erase }]]);
      assert.equal(await page.locator(".room").count(), 0, "the room is closed");
      assert.equal(await page.evaluate(() => window.testStream.url), `/api/room/events?room=${garden.id}`, "no other chat is opened");
      await page.waitForTimeout(100);
      assert.equal(await page.locator("dialog[open]").count(), 0, "the own deletion is no news");
    }, { rooms: [garden] });
  }
});

test("a room that another device made comes, and one that it deleted goes", async () => {
  await withPage(async ({ page, server, list, refresh }) => {
    server.rooms.push({ ...garden, id: "r-00000002", label: "Orchard" });
    await refresh();
    await list.locator('[data-session="r-00000002"]').waitFor();
    server.rooms = server.rooms.slice(1);
    await refresh();
    await list.locator(`[data-session="${garden.id}"]`).waitFor({ state: "detached" });
    // Two chats are left, so the person chooses.
    await page.locator("#events").getByText("Choose an agent or a room").waitFor();
    assert.equal(await list.locator('[aria-current="true"]').count(), 0);
    assert.equal(await page.evaluate(() => window.testStream.url), `/api/room/events?room=${garden.id}`, "no other chat is opened");
  }, { rooms: [garden] });
});

test("until a new room takes agents nothing offers one, and the rooms that are there keep their menu", async () => {
  await withPage(async ({ list, button, dots, entries }) => {
    await list.getByText("Rooms", { exact: true }).waitFor();
    assert.equal(await button.count(), 0);
    await dots.click();
    assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Answers in order", "Room limits", "Messages without @", "Delete room"]);
  }, { rooms: [garden], takes: false });
  await withPage(async ({ page, list, button }) => {
    await page.waitForTimeout(200);
    assert.deepEqual(await list.locator("h2, .new-room").allTextContents(), ["Agents"]);
    assert.equal(await button.count(), 0);
  }, { takes: false });
});

for (const width of WIDTHS) {
  test(`at ${width} px the open room that another device deletes says so, and the page goes to the list`, async () => {
    await withPage(async ({ page, server, emit, dialog }) => {
      await emit(snapshotOf(garden));
      await page.locator(".room .composer textarea").fill("Half a thought");
      const kept = () => page.evaluate(id => [...Object.keys(localStorage), ...Object.keys(sessionStorage)].filter(key => key.includes(id)), garden.id);
      assert.notDeepEqual(await kept(), []);
      server.rooms = [];
      server.gone.add(garden.id);
      // The server ends the stream, and the page looks at once.
      await page.evaluate(() => window.testStream.dispatchEvent(new Event("error")));
      await dialog.getByText('Another device deleted "Garden". Your text that was not sent went with it.').waitFor();
      assert.deepEqual(await kept(), [], "this browser keeps nothing of the room");
      await dialog.getByRole("button", { name: "Go to the list" }).click();
      await dialog.waitFor({ state: "detached" });
      // No chat is open, so the list is on the page, on a phone too, and needs no drawer.
      await page.locator('#session-list [data-session="demo"]').waitFor();
      assert.equal(await page.locator("#session-drawer[open]").count(), 0);
      assert.equal(await page.locator('#session-list [aria-current="true"]').count(), 0);
    }, { width, rooms: [garden] });
  });
}

test("the only entry says that another device deleted it, and a refused cookie asks nothing about it", async () => {
  const cases = [
    ["deleted elsewhere", true, async ({ page, server }) => {
      server.rooms = [];
      await page.evaluate(() => window.testStream.dispatchEvent(new Event("error")));
    }],
    ["refused", false, ({ page }) => page.evaluate(async () => (await import("/sessions/ui-sessions.js")).accessRequired())],
  ];
  for (const [name, says, end] of cases) {
    await withPage(async tools => {
      const { page, server, dialog } = tools;
      await page.locator(".room .composer textarea").fill("Half a thought");
      const kept = () => page.evaluate(id => [...Object.keys(localStorage), ...Object.keys(sessionStorage)].filter(key => key.includes(id)), garden.id);
      assert.notDeepEqual(await kept(), [], name);
      let asked = 0;
      page.on("request", request => { if (new URL(request.url()).pathname === "/api/room/summary") asked += 1; });
      server.gone.add(garden.id);
      await end(tools);
      if (says) {
        await dialog.getByText('Another device deleted "Garden". Your text that was not sent went with it.').waitFor();
        assert.deepEqual(await kept(), [], "this browser keeps nothing of the room");
        await dialog.getByRole("button", { name: "Go to the list" }).click();
        await dialog.waitFor({ state: "detached" });
      } else {
        await page.waitForTimeout(200);
        assert.equal(await dialog.count(), 0, name);
      }
      assert.equal(asked, says ? 1 : 0, name);
      assert.equal(await page.locator(".room").count(), 0, `${name}: the room is closed`);
    }, { rooms: [garden], chats: [] });
  }
});

test("a deletion with files that wait is a deletion, with one line in the list", async () => {
  const line = "The room is closed, but its files could not be moved.";
  for (const answer of [{ json: { files_pending: true, line } }, { status: 503, json: { error: "files_pending", line } }]) {
    await withPage(async ({ page, list, dialog, choose }) => {
      await choose("Delete room");
      await dialog.getByRole("button", { name: "Delete", exact: true }).click();
      await page.locator("#events").getByText("Choose an agent or a room").waitFor();
      await list.getByText(line).waitFor();
      assert.equal(await page.locator("dialog[open]").count(), 0);
    }, { rooms: [garden], refuse: (what, body, server) => {
      if (what !== "/api/rooms/delete") return null;
      server.rooms = [];
      server.gone.add(garden.id);
      return answer;
    } });
  }
});

test("two taps on Create, on a tick and on Delete are one request each", async () => {
  const twice = locator => locator.evaluate(node => { node.click(); node.click(); });
  await withPage(async ({ page, server, dialog, button, choose, emit }) => {
    await button.click();
    await dialog.getByLabel("Name", { exact: true }).fill("Garden");
    await dialog.getByRole("checkbox", { name: /Rivet/ }).click();
    await twice(dialog.getByRole("button", { name: "Create" }));
    await page.waitForFunction(() => window.testStream.url === "/api/room/events?room=r-00000001");
    await emit(snapshotOf(server.rooms[0]));
    await choose("Agents");
    await twice(dialog.getByRole("checkbox", { name: /Moss/ }));
    await dialog.getByText(/^Moss joined/).waitFor();
    await page.keyboard.press("Escape");
    await page.locator(".rooms-dialog").waitFor({ state: "detached" });
    await choose("Delete room");
    await twice(dialog.getByRole("button", { name: "Delete", exact: true }));
    await page.locator("#events").getByText("Choose an agent or a room").waitFor();
    assert.deepEqual(server.posts.map(([route]) => route), ["/api/rooms", "/api/room/add", "/api/rooms/delete"]);
  });
});

// --- The one menu of the head ---

for (const width of [360, 768, 1440]) {
  test(`at ${width} px the head has one menu: the room's entries, a line, the others; each gives the focus back`, async () => {
    const label = "A garden with a name that is much too long for the head of any page ".repeat(4).trim();
    await withPage(async ({ page, dialog, dots, entries, choose, hasFocus }) => {
      const field = page.getByRole("textbox", { name: "Name of the room" });
      assert.equal(await page.locator(":is(.topbar, .room-head) .menu-dots").count(), 1);
      const box = selector => page.locator(selector).evaluate(node => ({ ...node.getBoundingClientRect().toJSON(),
        cut: node.scrollWidth > node.clientWidth && getComputedStyle(node).textOverflow === "ellipsis" }));
      const [title, faces, more] = [await box("#room-title"), await box(".face-row"), await box("#open-menu")];
      // From 50rem on the column has the members, and the faces take no room.
      assert.ok(title.cut && (width < 800 ? faces.left - title.right <= 9 && faces.right <= more.left
        : faces.width === 0 && title.right <= more.left), JSON.stringify([title, faces, more]));

      // Rename comes with the answer of GET /api/rooms.
      await page.locator("#app-menu button", { hasText: "Rename" }).waitFor({ state: "attached" });
      await dots.focus();
      await page.keyboard.press("Enter");
      await entries.first().waitFor();
      assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Answers in order", "Room limits", "Messages without @", "Delete room"]);
      const line = await page.getByRole("menu").getByRole("separator").boundingBox();
      const last = await entries.last().boundingBox(), next = await page.locator("#open-details").boundingBox();
      assert.ok(last.y + last.height <= line.y && line.height > 0 && line.y + line.height <= next.y, "a line between the two groups");
      // The arrows go through both groups and around.
      assert.equal(await hasFocus(entries.first()), true);
      for (let step = 0; step < 6; step++) await page.keyboard.press("ArrowDown");
      assert.equal(await hasFocus(page.locator("#open-details")), true);
      for (let step = 0; step < 7; step++) await page.keyboard.press("ArrowUp");
      assert.equal(await hasFocus(page.locator("#app-menu button").last()), true);
      await page.keyboard.press("Escape");
      await entries.first().waitFor({ state: "hidden" });
      assert.equal(await hasFocus(dots), true, "Escape in the menu");

      for (const [name, part] of [["Rename", field], ["Agents", dialog], ["Answers in order", dialog], ["Room limits", dialog], ["Messages without @", dialog], ["Delete room", dialog]]) {
        await choose(name);
        await part.waitFor();
        assert.equal(await entries.first().isVisible(), false, name);
        await page.keyboard.press("Escape");
        await part.waitFor({ state: "detached" });
        await until(() => hasFocus(dots), `the focus after ${name}`);
      }
    }, { width, rooms: [{ ...garden, label }] });
  });
}

test("the room's entries go with the right while the menu is open, and a direct room has none", async () => {
  await withPage(async ({ page, emit, dots, entries }) => {
    const become = capabilities => page.evaluate(async value => (await import("/core/me.js")).setMe({ account: "kite", label: "Kite",
      role: "", capabilities: value, mail: [], devices: [] }), capabilities);
    await dots.click();
    await entries.first().waitFor();
    await become(["read"]);
    await entries.first().waitFor({ state: "detached" });
    assert.equal(await page.locator("#open-details").isVisible(), true, "the menu stays open");
    assert.equal(await page.evaluate(() => Boolean(document.activeElement.closest("#app-menu"))), true, "and keeps the focus");
    assert.equal(await page.getByRole("menu").getByRole("separator").count(), 0);
    await become(["read", "write", "administer"]);
    await entries.first().waitFor();
    await emit(snapshotOf(garden, { room: { form: "direct" } }));
    await entries.first().waitFor({ state: "detached" });
  }, { rooms: [garden] });
});

test("on a phone Rename has room beside four agents", async () => {
  await withPage(async ({ page, choose, emit }) => {
    await emit(snapshotOf({ ...garden, agents: ["rivet", "moss", "kite", "scout"] }));
    // On a phone the head holds two faces and the "+2" button beside the name of the room.
    await page.locator(".face-row button").nth(2).waitFor();
    await choose("Rename");
    const [form, cancel, save] = await page.locator(".name-edit, .name-edit button").evaluateAll(nodes => nodes.map(node => {
      const { left, right } = node.getBoundingClientRect();
      return { left, right };
    }));
    assert.ok(form.left <= cancel.left && cancel.right <= save.left && save.right <= form.right, JSON.stringify([form, cancel, save]));
  }, { width: 360, rooms: [garden] });
});

test("room rename keeps one draft through viewport changes and snapshots", async () => {
  await withPage(async ({ page, choose, emit, dots, hasFocus }) => {
    await choose("Rename");
    const dialog = page.locator(".room-rename-window");
    const field = page.getByRole("textbox", { name: "Name of the room" });
    await field.fill("Orchard draft");
    assert.equal(await dialog.evaluate(node => node.matches(":modal")), true);
    await page.setViewportSize({ width: 360, height: 740 });
    await page.waitForFunction(() => !document.querySelector(".room-rename-window").matches(":modal"));
    assert.equal(await page.locator(".name-edit").count(), 1);
    assert.equal(await field.inputValue(), "Orchard draft");
    await emit(snapshotOf(garden));
    assert.equal(await field.inputValue(), "Orchard draft");
    await page.setViewportSize({ width: 1280, height: 740 });
    await page.waitForFunction(() => document.querySelector(".room-rename-window").matches(":modal"));
    assert.equal(await field.inputValue(), "Orchard draft");
    await page.keyboard.press("Escape");
    await field.waitFor({ state: "detached" });
    assert.equal(await hasFocus(dots), true);
  }, { rooms: [garden] });
});
