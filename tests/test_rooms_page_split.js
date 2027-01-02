// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Answers in order and Room limits: moved whole and unchanged from tests/test_rooms_page.js, so that each file stays
// under 600 working lines. The fake server, the invented agents and the page come from tests/rooms_page_rig.js, so no
// request leaves a test. Every name is invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
// CI reads this word in a test file to know that it needs a browser (checks.yml); the rig starts the browser.
require("playwright");
const { fixture, garden, origin, snapshotOf, until, withPage, WIDTHS } = require("./rooms_page_rig.js");

// --- Answers in order ---

const trio = { ...garden, agents: ["rivet", "moss", "kite"] };
const withPolicy = policy => snapshotOf(trio, { policy: { ...fixture.policy, ...policy } });
const namesOf = dialog => dialog.locator(".agent-order .name").allTextContents();

for (const width of WIDTHS) {
  test(`at ${width} px the answers in order go on with an order, by keyboard only, and off again`, async () => {
    await withPage(async ({ page, server, emit, dialog, dots, choose, hasFocus }) => {
      const box = dialog.getByRole("switch", { name: "One agent after another" });
      const button = name => dialog.getByRole("button", { name, exact: true });
      await emit(withPolicy({}));
      await choose("Answers in order");
      assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [false, ["Rivet", "Moss", "Kite"]]);
      assert.equal(await hasFocus(box), true);
      const rule = await dialog.locator("form > p").first().textContent();
      assert.match(rule, /@everyone uses this order\./);
      assert.match(rule, /Specific\s+@names reply as written\./);
      const around = await dialog.boundingBox();
      for (const item of await dialog.getByRole("button").all()) {
        const { x, width: wide, height } = await item.boundingBox();
        assert.ok(x >= around.x && x + wide <= around.x + around.width && height >= 44 && wide >= 44, "it can be pressed");
      }
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth));

      await page.keyboard.press("Space");
      await button("Up: Kite").focus();
      for (const names of [["Rivet", "Kite", "Moss"], ["Kite", "Rivet", "Moss"], ["Kite", "Rivet", "Moss"]]) {
        await page.keyboard.press("Enter");
        assert.deepEqual(await namesOf(dialog), names);
        assert.equal(await hasFocus(button("Up: Kite")), true, "the focus goes with the agent, also at the end of the list");
      }
      assert.equal(await button("Up: Kite").getAttribute("aria-disabled"), "true");
      await button("Down: Kite").focus();
      await page.keyboard.press("Enter");
      await button("Save").focus();
      await page.keyboard.press("Enter");
      await dialog.waitFor({ state: "detached" });
      await until(() => hasFocus(dots), "the dots have the focus again");
      const saved = { room: garden.id, revision: 7, in_order: true, order: ["rivet", "kite", "moss"] };
      assert.deepEqual(server.posts, [["/api/room/order", saved]]);

      // An agent that is not in the list comes after it, and one that left is skipped.
      await emit(withPolicy({ revision: 8, in_order: true, order: ["gone", "kite"] }));
      await choose("Answers in order");
      assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [true, ["Kite", "Rivet", "Moss"]]);
      await box.click();
      await button("Save").click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(server.posts[1][1], { room: garden.id, revision: 8, in_order: false, order: ["gone", "kite"] });

      await choose("Answers in order");
      await button("Save").click();
      await dialog.waitFor({ state: "detached" });
      assert.equal(server.posts.length, 2, "nothing changed, so nothing is sent");
    }, { width, rooms: [trio] });
  });
}

test("the order list holds the formal name beside the chat name when they differ", async () => {
  await withPage(async ({ emit, dialog, choose }) => {
    const members = snapshotOf(trio).members.map(member => member.id === "rivet" ? { ...member, list_name: "Review desk" } : member);
    await emit(snapshotOf(trio, { members }));
    await choose("Answers in order");
    assert.equal(await dialog.locator('.agent-order [data-agent="rivet"] .name').textContent(), "Rivet Review desk");
    assert.equal(await dialog.locator(".agent-order .list-name").count(), 1, "the others keep the one name");
  }, { rooms: [trio] });
});

test("a refused save of the order keeps it, and a change of a second device shows how it is now", async () => {
  const answers = [{ status: 503, json: { error: "policy_unavailable" } }, { status: 409, json: { error: "stale_revision" } }];
  await withPage(async ({ server, emit, dialog, choose }) => {
    const box = dialog.getByRole("switch"), save = dialog.getByRole("button", { name: "Save" });
    await emit(withPolicy({}));
    await choose("Answers in order");
    await emit(withPolicy({ revision: 8, order: ["kite"] }));
    await until(async () => (await namesOf(dialog))[0] === "Kite", "an untouched dialog follows the stream");
    await dialog.getByRole("button", { name: "Up: Moss" }).click();
    await box.click();
    await save.click();
    await dialog.getByRole("alert").filter({ hasText: "This did not work. Try again." }).waitFor();
    assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [true, ["Kite", "Moss", "Rivet"]]);

    await emit(withPolicy({ revision: 9, order: ["moss"] }));
    assert.deepEqual(await namesOf(dialog), ["Kite", "Moss", "Rivet"], "a change that is not saved stays");
    await save.click();
    await dialog.getByRole("alert").filter({ hasText: "Another device changed this room." }).waitFor();
    assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [false, ["Moss", "Rivet", "Kite"]]);
    await box.click();
    await save.click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts.map(([, { revision, in_order, order }]) => [revision, in_order, order]),
      [[8, true, ["kite", "moss", "rivet"]], [8, true, ["kite", "moss", "rivet"]], [9, true, ["moss"]]]);
  }, { rooms: [trio], refuse: what => what === "/api/room/order" ? answers.shift() : null });
});

test("while the order is saved nothing in the dialog changes, and after a refusal it can change again", async () => {
  let answer;
  const answered = new Promise(resolve => { answer = resolve; });
  await withPage(async ({ page, server, emit, dialog, choose, hasFocus }) => {
    const box = dialog.getByRole("switch"), up = dialog.getByRole("button", { name: "Up: Kite" });
    await page.route(`${origin}/api/room/order`, async route => {
      server.posts.push(route.request().postDataJSON());
      await answered;
      await route.fulfill({ status: 503, json: { error: "policy_unavailable" } });
    });
    await emit(withPolicy({}));
    await choose("Answers in order");
    await up.click();
    await dialog.getByRole("button", { name: "Save" }).click();
    await until(() => server.posts.length === 1, "the save is on its way");
    await up.evaluate(node => node.click());
    await box.evaluate(node => node.click());
    assert.deepEqual([await box.isChecked(), await namesOf(dialog), await up.getAttribute("aria-disabled")],
      [false, ["Rivet", "Kite", "Moss"], "true"]);
    assert.equal(await hasFocus(dialog.getByRole("button", { name: "Save" })), true);
    answer();
    await dialog.getByRole("alert").filter({ hasText: "This did not work." }).waitFor();
    await up.click();
    await box.click();
    assert.deepEqual([await box.isChecked(), await namesOf(dialog)], [true, ["Kite", "Rivet", "Moss"]]);
  }, { rooms: [trio] });
});

test("a server without the order has no entry for it", async () => {
  await withPage(async ({ emit, dots, entries }) => {
    await emit(withPolicy({ in_order: undefined }));
    await dots.click();
    await entries.first().waitFor();
    assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Room limits", "Messages without @", "Delete room"]);
  }, { rooms: [trio] });
});

for (const width of WIDTHS) {
  test(`at ${width} px the choice for messages without a name is sent once, and only when saved`, async () => {
    await withPage(async ({ page, server, emit, dialog, choose }) => {
      const wait = dialog.getByRole("radio", { name: /^Wait/ }), wake = dialog.getByRole("radio", { name: /^Wake everybody/ });
      await emit(withPolicy({}));
      await choose("Messages without @");
      assert.equal(await wait.isChecked(), true);
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth));
      await wake.check();
      await dialog.getByRole("button", { name: "Cancel" }).click();
      await dialog.waitFor({ state: "detached" });
      await choose("Messages without @");
      await wake.check();
      await dialog.getByRole("button", { name: "Save" }).click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(server.posts, [["/api/room/without-name", { room: garden.id, revision: 7, without_name: "wake_everybody" }]]);
      await emit(withPolicy({ revision: 8, without_name: "wake_everybody" }));
      await choose("Messages without @");
      assert.equal(await wake.isChecked(), true);
    }, { width, rooms: [trio] });
  });
}

test("a stale choice shows the room as it is, and a server without the setting has no entry", async () => {
  await withPage(async ({ server, emit, dialog, dots, entries, choose }) => {
    await emit(withPolicy({}));
    await choose("Messages without @");
    await dialog.getByRole("radio", { name: /^Wake everybody/ }).check();
    await emit(withPolicy({ revision: 8 }));
    await dialog.getByRole("button", { name: "Save" }).click();
    await dialog.getByRole("alert").filter({ hasText: "Another device changed this room." }).waitFor();
    assert.equal(await dialog.getByRole("radio", { name: /^Wait/ }).isChecked(), true);
    await dialog.getByRole("radio", { name: /^Wake everybody/ }).check();
    await dialog.getByRole("button", { name: "Save" }).click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts.map(([, { revision }]) => revision), [7, 8]);
    await emit(withPolicy({ without_name: undefined }));
    await dots.click();
    await entries.filter({ hasText: "Delete room" }).waitFor();
    assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Answers in order", "Room limits", "Delete room"]);
  }, { rooms: [trio], refuse: (what, body) => what === "/api/room/without-name" && body.revision === 7
    ? { status: 409, json: { error: "stale_revision" } } : null });
});

// --- Room limits ---

for (const width of WIDTHS) {
  test(`at ${width} px the pause of the room goes alone, by keyboard only, in a dialog that fits`, async () => {
    await withPage(async ({ page, server, emit, dialog, dots, choose, hasFocus }) => {
      const box = dialog.getByRole("switch", { name: "Pause the room" });
      await emit(withPolicy({}));
      await choose("Room limits");
      assert.equal(await hasFocus(box), true, "the first control of the dialog has the focus");
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "the page does not scroll sideways");
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), "nor does the dialog");
      for (const control of await dialog.locator(".room-limits > label, .room-limits select").all()) {
        assert.ok((await control.boundingBox()).height >= 44, "a finger has 44 px on it");
      }
      await page.keyboard.press("Space");
      assert.equal(await box.isChecked(), true);
      await dialog.getByRole("button", { name: "Save" }).focus();
      await page.keyboard.press("Enter");
      await dialog.waitFor({ state: "detached" });
      await until(() => hasFocus(dots), "More has the focus again");
      assert.deepEqual(server.posts, [["/api/room/limits", { room: garden.id, revision: 7, paused: true }]]);
    }, { width, rooms: [trio] });
  });

  test(`at ${width} px the requests between agents go alone, and nothing is sent when nothing changed`, async () => {
    await withPage(async ({ page, server, emit, dialog, choose }) => {
      const pick = dialog.getByRole("combobox", { name: "Requests between agents" }), save = () => dialog.getByRole("button", { name: "Save" }).click();
      const close = () => dialog.waitFor({ state: "detached" });
      await emit(withPolicy({}));
      await choose("Room limits");
      assert.equal(await pick.inputValue(), "0", "off is what the room has");
      assert.equal(await dialog.locator(".room-limits option:checked").textContent(), "Off");
      // A choice that is put back the way it was is no change, and its save sends nothing either.
      await pick.selectOption("4");
      await pick.selectOption("0");
      await save();
      await close();
      for (const leave of ["Save", "Cancel", "Escape"]) {
        await choose("Room limits");
        if (leave === "Escape") await page.keyboard.press("Escape");
        else await dialog.getByRole("button", { name: leave }).click();
        await close();
      }
      assert.deepEqual(server.posts, [], "nothing changed, so nothing is sent");
      await choose("Room limits");
      await pick.selectOption("3");
      await save();
      await close();
      assert.deepEqual(server.posts, [["/api/room/limits", { room: garden.id, revision: 7, handoffs: 3 }]]);
    }, { width, rooms: [trio] });
  });
}

test("a refused change of the limits stays, a stale one goes, and two presses are one request", async () => {
  const answers = [{ status: 422, json: { error: "handoffs_over" } }, { status: 409, json: { error: "stale_revision" } }];
  await withPage(async ({ server, emit, dialog, choose }) => {
    const pick = dialog.locator(".room-limits select"), save = dialog.getByRole("button", { name: "Save" });
    const said = words => dialog.getByRole("alert").filter({ hasText: words }).waitFor();
    await emit(withPolicy({}));
    await choose("Room limits");
    await pick.selectOption("3");
    await save.click();
    await said("The room did not take these values.");
    assert.equal(await pick.inputValue(), "3", "what the person chose stays for another try");
    await emit(withPolicy({ revision: 8, handoffs: 1 }));
    assert.equal(await pick.inputValue(), "3", "a change that is not saved stays");
    await save.click();
    await said("Another device changed this room.");
    assert.equal(await pick.inputValue(), "1", "and then the room as the stream has it");
    await emit(withPolicy({ revision: 9, handoffs: 4 }));
    await until(async () => await pick.inputValue() === "4", "an untouched dialog follows the stream");
    await pick.selectOption("5");
    await save.evaluate(node => { node.click(); node.click(); });
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts.map(([, body]) => [body.revision, body.handoffs]), [[7, 3], [7, 3], [9, 5]], "two presses, one request");
  }, { rooms: [trio], refuse: what => what === "/api/room/limits" ? answers.shift() : null });
});

test("a server that says nothing of the limits has no entry for them", async () => {
  await withPage(async ({ emit, dots, entries }) => {
    await emit(withPolicy({ active: undefined }));
    await dots.click();
    await entries.first().waitFor();
    assert.deepEqual(await entries.allTextContents(), ["Rename", "Agents", "Answers in order", "Messages without @", "Delete room"]);
  }, { rooms: [trio] });
});

test("at 360 px the active hours are set, refused with no day, and saved", async () => {
  await withPage(async ({ page, server, emit, dialog, choose }) => {
    const zone = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
    const hours = dialog.getByRole("switch", { name: "Active hours" });
    const day = name => dialog.getByRole("group", { name: "Active days" }).getByRole("button", { name, exact: true });
    const start = dialog.getByLabel("Start", { exact: true }), end = dialog.getByLabel("End", { exact: true });
    const save = dialog.getByRole("button", { name: "Save", exact: true });
    await emit(withPolicy({}));
    await choose("Room limits");
    await hours.click();
    for (const name of ["Tuesday", "Thursday", "Friday"]) await day(name).click();
    await start.fill("17:00");
    await end.fill("09:00");
    await dialog.getByText("Ends on the next day.").waitFor();
    for (const name of ["Monday", "Wednesday"]) await day(name).click();
    await save.click();
    await dialog.getByRole("alert").filter({ hasText: "Choose at least one day." }).waitFor();
    assert.deepEqual(server.posts, [], "no day is no request");
    await day("Monday").click();
    await day("Wednesday").click();
    await start.fill("09:00");
    await end.fill("17:00");
    const boxes = await dialog.locator(".room-limits-days button, .room-limits-times input, .room-limits-zone input")
      .evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
    assert.ok(boxes.every(box => box.width >= 44 && box.height >= 44), JSON.stringify(boxes));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth));
    await save.click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts, [["/api/room/limits", { room: garden.id, revision: 7,
      window: { days: [0, 2], start: "09:00", end: "17:00", zone } }]]);
  }, { width: 360, rooms: [trio] });
});

test("stored active hours keep their zone, and the switch off sends null", async () => {
  await withPage(async ({ page, server, emit, dialog, choose }) => {
    const zone = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC");
    const other = zone === "UTC" ? "America/New_York" : "UTC";
    await emit(withPolicy({ window: { days: [1, 3], start: "08:00", end: "20:00", zone: other } }));
    await choose("Room limits");
    assert.equal(await dialog.getByRole("switch", { name: "Active hours" }).isChecked(), true);
    assert.equal(await dialog.getByLabel("Start", { exact: true }).inputValue(), "08:00");
    assert.equal(await dialog.getByLabel("End", { exact: true }).inputValue(), "20:00");
    assert.equal(await dialog.getByLabel("Time zone", { exact: true }).inputValue(), other);
    const days = dialog.getByRole("group", { name: "Active days" });
    assert.equal(await days.getByRole("button", { name: "Tuesday", exact: true }).getAttribute("aria-pressed"), "true");
    assert.equal(await days.getByRole("button", { name: "Wednesday", exact: true }).getAttribute("aria-pressed"), "false");
    await dialog.getByRole("button", { name: "Use this device's time zone" }).click();
    assert.equal(await dialog.getByLabel("Time zone", { exact: true }).inputValue(), zone);
    await dialog.getByRole("switch", { name: "Active hours" }).click();
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(server.posts, [["/api/room/limits", { room: garden.id, revision: 7, window: null }]]);
  }, { rooms: [trio] });
});

test("the active hours words follow the order policy", async () => {
  // The words say what holds outside the hours, so they are the same inside them (`active`) and outside.
  for (const [policy, words] of [
    [{ in_order: true, reply_wait: 180, active: true }, /one agent expire after 60 minutes.*several agents, each is skipped after 3 minutes/],
    [{ in_order: true, reply_wait: 180, active: false }, /one agent expire after 60 minutes.*several agents, each is skipped after 3 minutes/],
    [{ in_order: true, reply_wait: 60 }, /skipped after 1 minute without/],
    [{ in_order: true, reply_wait: 90 }, /skipped after 90 seconds without/],
    [{ in_order: true, preset: "scheduled" }, /Requests expire after 60 minutes unless active hours start\./],
    [{ in_order: false, active: true }, /Requests expire after 60 minutes unless active hours start\./],
    [{ in_order: false, active: false }, /Requests expire after 60 minutes unless active hours start\./],
  ]) {
    await withPage(async ({ emit, dialog, choose }) => {
      await emit(withPolicy(policy));
      await choose("Room limits");
      // Wait for the dialog: count() does not auto-wait, and an empty dialog would pass the guard below for the wrong reason.
      await dialog.waitFor();
      // The fixture policy has no window, so the words stay away until the Active hours switch is on.
      const hours = dialog.locator(".room-limits p").filter({ hasText: "outside active hours" });
      assert.equal(await hours.count(), 0);
      await dialog.getByRole("switch", { name: "Active hours" }).click();
      const line = await hours.textContent();
      assert.match(line, /Messages save right away\. Agents cannot answer outside active hours\./);
      assert.match(line, words);
      if (policy.in_order !== true || policy.preset === "scheduled") assert.doesNotMatch(line, /skipped after/);
    }, { rooms: [trio] });
  }
});
