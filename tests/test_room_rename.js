// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The dialog "Name and icon" of the menu at a face. The test plays the route, and no request leaves it.
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const [reviewer, planner] = fixture.members;
// The formal name that claude-a has in the chat list, and none for a runner member of a group room.
const FORMAL = "Review desk";
const NONE = { name: null, look: null, face: null };
// As a server sends them that cannot change it.
const members = [{ ...reviewer, list_name: FORMAL, profile: { name: "Reviewer", look: "teal", face: null } },
  { ...planner, profile: NONE }].map(({ handles, ...member }) => member);
// As a server sends them that can change the word after the "@".
const withHandles = members.map(member => ({ ...member, handles: [member.handle] }));
// Noon, so that it is this day in the time zone of the test.
const LAST_DAY = Date.UTC(2027, 0, 21, 12) / 1000;
// Juniper was @kite and @scout before.
const juniper = { ...withHandles[0], handle: "juniper", handles: ["juniper", "kite", "scout"],
  reserved: ["kite", "scout"].map(handle => ({ handle, until: LAST_DAY })), profile: { name: "Juniper", look: "teal", face: null } };

async function withRoom(run, { list = members, removed = [], sessions = [desk], answer = () => ({ json: { profile: NONE } }),
  viewport = { width: 1280, height: 720 }, hasTouch = false } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport, hasTouch });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          this.url = url;
          window.testStream = this;
        }

        close() {}
      };
    });
    const sends = [];
    let person; // the server sends a saved name with every list of chats
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site", ...(person && { person }) }, sessions } });
      if (pathname.startsWith("/api/room/") && route.request().method() === "POST") {
        sends.push([pathname, route.request().postDataJSON()]);
        const given = await answer(sends.length);
        if (pathname === "/api/room/person") person = given.json?.person ?? person;
        return route.fulfill(given);
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=desk`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), { ...fixture, removed, members: data });
    await emit(list);
    await page.locator('.feed [data-seq="415"]').waitFor({ state: "attached" });
    const dialog = page.locator("dialog.rename[open]");
    const open = async face => {
      await face.click();
      await page.getByRole("menuitem", { name: "Name and icon", exact: true }).click();
      await dialog.waitFor();
      await page.waitForFunction(() => [...document.styleSheets].some(({ href }) => href?.endsWith("/rename.css")));
    };
    await run({
      page, emit, sends, dialog, open, face: index => page.locator(page.viewportSize().width < 800 ? ".face-row button" : '.room-side .member[data-color]:not([data-role]) button.name').nth(index),
      // The field of the name: "Name in rooms" for a member, and "Name" alone for the person, who has no second name.
      field: dialog.getByLabel(/^Name( in rooms)?$/), offer: dialog.getByRole("button", { name: /^Use @/ }),
      // Found by what a screen reader hears, with the "@".
      at: dialog.getByRole("textbox", { name: "@ name", exact: true }), button: name => dialog.getByRole("button", { name, exact: true }),
      hasFocus: locator => locator.evaluate(node => node === document.activeElement),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

test("color choices fit and respond on narrow and wide touch screens", async () => {
  for (const viewport of [{ width: 390, height: 844 }, { width: 1180, height: 820 }]) {
    await withRoom(async ({ page, dialog, open, face }) => {
      assert.equal(await page.evaluate(() => matchMedia("(any-pointer: coarse)").matches), true);
      await open(face(1));
      const colors = dialog.locator(".colors");
      const choices = colors.locator("button");
      assert.equal(await choices.count(), 8);
      if (viewport.width === 390) {
        const tracks = await colors.evaluate(node => {
          const { gridTemplateColumns, gridTemplateRows } = getComputedStyle(node);
          return [gridTemplateColumns.split(" ").length, gridTemplateRows.split(" ").length];
        });
        assert.deepEqual(tracks, [4, 2]);
        for (const choice of await choices.all()) {
          await choice.tap();
          assert.equal(await choice.getAttribute("aria-pressed"), "true");
        }
      } else {
        for (const button of await dialog.getByRole("button").all()) {
          const box = await button.boundingBox();
          assert.ok(box.width >= 44 && box.height >= 44, JSON.stringify(box));
        }
      }
    }, { viewport, hasTouch: true });
  }
});

test("the dialog sends the three values once, and the room shows them with the next snapshot", async () => {
  let release;
  const waiting = new Promise(resolve => { release = resolve; });
  await withRoom(async ({ page, emit, sends, dialog, open, face, field, button, hasFocus }) => {
    await open(face(1));
    assert.equal(await field.inputValue(), "");
    assert.equal(await button("Standard").first().getAttribute("aria-pressed"), "true");
    await field.fill("<i>Critic</i>");
    await button("Rose").click();
    // One face that is free, and one that the other member has.
    const taken = await page.locator(".room-side .member[data-color]:not([data-role]) .face").first().getAttribute("data-face");
    assert.equal(await dialog.getByRole("button", { name: /, used by Reviewer$/ }).isDisabled(), true);
    const free = taken === "owl" ? "frog" : "owl";
    await button(taken === "owl" ? "Frog" : "Owl").click();
    // A snapshot during the edit changes nothing of it.
    await emit([{ ...members[0], running: true }, members[1]]);
    assert.equal(await field.inputValue(), "<i>Critic</i>");
    await button("Save").dblclick();
    release();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends, [["/api/room/profile",
      { room: "desk", member: "planner-b", name: "<i>Critic</i>", look: "rose", face: free }]]);
    assert.equal(await hasFocus(face(1)), true);

    await emit([members[0], { ...members[1], profile: { name: "<i>Critic</i>", look: "rose", face: free } }]);
    await page.locator(".room-side .member button.name", { hasText: "<i>Critic</i>" }).waitFor();
    assert.equal(await page.locator(`.room-side .face[data-face="${free}"][data-color="rose"]`).count(), 1);
    assert.equal(await page.locator(".room i, .room-side i").count(), 0);

    // An empty name and Standard ask for the values of the configuration.
    await open(face(1));
    await field.fill("  ");
    for (const part of ["look", "face"]) await dialog.locator(`[data-part="${part}"]`).getByRole("button", { name: "Standard" }).click();
    await button("Save").click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends[1][1], { room: "desk", member: "planner-b", ...NONE });
  }, { answer: async () => { await waiting; return { json: { profile: NONE } }; } });
});

test("an agent with a chat of its own is asked for both names, and a runner member for the name in rooms alone",
  async () => {
    await withRoom(async ({ dialog, open, face, field, sends }) => {
      await open(face(0));
      const listField = dialog.getByLabel("Name in lists and in its own chat", { exact: true });
      assert.deepEqual([await listField.inputValue(), await field.inputValue()], [FORMAL, "Reviewer"]);
      for (const words of ["Shows in the side menu and at the top of its chat.", "Shows on its messages and in a room's member list."]) {
        assert.ok(await dialog.getByText(words).isVisible(), words);
      }
      // Empty fields ask for the values of the configuration: the label of the one of the list, and none of the other.
      await listField.fill("  ");
      await field.fill("Reviewer");
      await dialog.getByRole("button", { name: "Save" }).click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(sends.at(-1)[1], { room: "desk", member: "claude-a", list_name: null });

      // A runner member of a group room has no row of the chat list, and so no formal name.
      await open(face(1));
      assert.equal(await dialog.locator('[data-part="list-name"]').count(), 0);
      await field.fill("Critic");
      await dialog.getByRole("button", { name: "Save" }).click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(sends.at(-1)[1], { room: "desk", member: "planner-b", name: "Critic" });
    });
  });

test("the formal name prefers the room snapshot over a stale session list, and goes only when changed", async () => {
  const stale = { id: "claude-a", label: "Stale", kind: "session", given: { name: "Stale" } };
  await withRoom(async ({ dialog, open, face, button, sends }) => {
    await open(face(0));
    const listField = dialog.getByLabel("Name in lists and in its own chat", { exact: true });
    assert.equal(await listField.inputValue(), "Fresh");
    await button("Blue").click();
    await button("Save").click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends[0][1], { room: "desk", member: "claude-a", look: "blue" });

    await open(face(0));
    await listField.fill("Updated");
    await button("Save").click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends[1][1], { room: "desk", member: "claude-a", list_name: "Updated" });
  }, { sessions: [stale, desk], list: [{ ...members[0], list_name: "Fresh" }, members[1]] });
});

test("the @ name is there only with the key handles, and is sent only when it was changed", async () => {
  await withRoom(async ({ page, sends, dialog, open, face, field, at, button }) => {
    await open(face(0));
    assert.equal(await at.count(), 0);
    assert.equal(await dialog.getByText("@claude-a stays.").count(), 1);
    await button("Cancel").click();
    await dialog.waitFor({ state: "detached" });

    const cases = [
      ["untouched", () => field.fill("Critic"), "planner-b", { name: "Critic" }],
      ["a pasted @ and capitals", () => at.fill("@JuniPer"), "juniper", { handle: "juniper" }],
      ["capitals before other letters", async () => {
        await at.press("Home");
        await page.keyboard.type("My");
      }, "myplanner-b", { handle: "myplanner-b" }],
      ["empty", () => at.fill(""), "", { handle: null }],
    ];
    for (const [index, [words, edit, shown, changed]] of cases.entries()) {
      await open(face(1));
      assert.equal(await at.inputValue(), "planner-b", words);
      assert.equal(await dialog.getByText("stays.").count(), 0, words);
      await edit();
      assert.equal(await at.inputValue(), shown, words);
      await button("Save").click();
      await dialog.waitFor({ state: "detached" });
      assert.deepEqual(sends[index][1], { room: "desk", member: "planner-b", ...changed }, words);
    }
  }, { list: [members[0], withHandles[1]] });
});

test("the server and rename offer fold the same names, and an offer only fills the field when pressed", async () => {
  const cases = [
    ["Juniper Vale", "junipervale"], ["Café owner", "cafeowner"], ["Dr. Moss-Hill 2", "drmosshill2"],
    ["🌿", null], ["Greenhouse Gardener Extra", "greenhousegardenerex"],
    ["Everyone", null], ["J", null],
    ["Juniper the Gardener", "juniperthegardener"], ["Critic", "critic"], ["J the Gardener", "jthegardener"],
    ["Fern the Gardener", "fernthegardener"], ["?! …", null], ["Planner-B", "plannerb"],
    ["Room keeper", "roomkeeper"], ["Claude-A", "claudea"], ["Kite the Builder", "kitethebuilder"],
  ];
  const server = execFileSync("python3", ["-B", "-c",
    "import json, sys; from parlor_room.site_config import default_handle; " +
    "print(json.dumps([default_handle(name) for name in json.load(sys.stdin)]))"], {
    cwd: path.join(__dirname, ".."), input: JSON.stringify(cases.map(([name]) => name)), encoding: "utf8",
  });
  assert.deepEqual(JSON.parse(server), cases.map(([, handle]) => handle));
  await withRoom(async ({ page, sends, open, face, field, at, offer }) => {
    await open(face(1));
    assert.equal(await offer.count(), 0, "nothing was typed");
    for (const [name, expected] of [...cases, ["Fern", null], ["Moss", null], ["Kite", null]]) {
      await field.fill(name);
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.deepEqual(await offer.allTextContents(), expected ? [`Use @${expected}`] : [], name);
      assert.equal(await at.inputValue(), "planner-b", "the page does not fill the field by itself");
      if (expected) {
        await offer.click();
        await offer.waitFor({ state: "detached" });
        assert.equal(await at.inputValue(), expected, name);
        await at.fill("planner-b");
      }
    }
    assert.deepEqual(sends, []);
  }, { list: [{ ...withHandles[0], handle: "fern", handles: ["fern", "kite", "claudea"], reserved: [{ handle: "kite", until: LAST_DAY }] },
    withHandles[1]],
    removed: [{ id: "agy-c", handle: "moss", label: "Critic", provider: "gemini" }] });
});

test("a refusal shows at its field, keeps the edit and frees Save again", async () => {
  // The last value is the member that the note names, or null for nobody. No @ name is asked for here.
  const cases = [[422, "invalid_name", "name", null], [422, "invalid_list_name", "list-name", null],
    [422, "invalid_room_name", "name", null], [409, "name_taken", "name", "Planner"], [422, "invalid_handle", "handle", null],
    [409, "handle_taken", "handle", null], [422, "invalid_look", "look", null],
    [422, "invalid_face", "face", null], [503, "policy_unavailable", null, null]];
  await withRoom(async ({ page, sends, dialog, open, face, field, button }) => {
    await open(face(0));
    await field.fill("Planner");
    for (const [index, [, error, part, holder]] of cases.entries()) {
      // The second press of the double click comes after the answer or before it: one request either way.
      await button("Save").dblclick();
      const notes = part ? dialog.locator(`[data-part="${part}"] [role=alert]`) : dialog.locator("form > [role=alert]");
      await notes.filter({ hasText: /\S/ }).waitFor();
      const words = await notes.filter({ hasText: /\S/ }).textContent();
      assert.deepEqual(["Planner", "Reviewer"].filter(name => words.includes(name)), holder ? [holder] : [], error);
      assert.equal((await dialog.locator("[role=alert]").allTextContents()).filter(Boolean).length, 1, error);
      if (part) {
        assert.equal(await page.evaluate(() => document.activeElement.closest("[data-part]")?.dataset.part), part, error);
      }
      assert.equal(await field.inputValue(), "Planner");
      assert.equal(sends.length, index + 1, error);
      // Longer than the time in which the browser counts a double click.
      await page.waitForTimeout(600);
    }
    await button("Save").click();
    await dialog.waitFor({ state: "detached" });
  }, { list: withHandles, answer: count => cases[count - 1] ? { status: cases[count - 1][0], json: { error: cases[count - 1][1] } }
    : { json: { profile: NONE } } });
});

for (const width of [360, 1280]) {
  test(`an old @ name is freed in its line at ${width} px, by keyboard, after one question`, async () => {
    await withRoom(async ({ page, emit, sends, dialog, open, face, field, button, hasFocus }) => {
      const lines = dialog.locator(".old-name");
      await open(face(0));
      assert.equal(await lines.count(), 2);
      for (const [index, handle] of ["kite", "scout"].entries()) {
        const words = await lines.nth(index).textContent();
        for (const part of [`@${handle}`, "Juniper", "January 21"]) assert.ok(words.includes(part), words);
      }
      await field.fill("An edit");

      const kite = lines.first();
      await kite.getByRole("button", { name: "Free it now" }).press("Enter");
      assert.equal(await hasFocus(button("Keep it")), true);
      for (const control of await kite.locator("button").all()) {
        const box = await control.boundingBox();
        assert.ok(box.width >= 44 && box.height >= 44 && box.x >= 0 && box.x + box.width <= width, JSON.stringify(box));
      }
      assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true, "nothing scrolls sideways");
      await page.keyboard.press("Enter");
      assert.equal(await hasFocus(kite.getByRole("button", { name: "Free it now" })), true);
      await kite.getByRole("button", { name: "Free it now" }).dblclick();
      assert.deepEqual(sends, [], "the question alone and a double click send nothing");

      // The first answer is a failure: the line stays, and the same button tries again.
      await button("Keep it").focus();
      await page.keyboard.press("Shift+Tab");
      assert.equal(await hasFocus(button("Free it")), true);
      await page.keyboard.press("Enter");
      await kite.locator("[role=alert]").filter({ hasText: /\S/ }).waitFor();
      await page.keyboard.press("Enter");
      await page.waitForFunction(() => document.querySelectorAll(".old-name").length === 1);
      const sent = ["/api/room/profile", { room: "desk", member: "claude-a", free: "kite" }];
      assert.deepEqual(sends, [sent, sent], "the present values, and not the edit");
      assert.match(await lines.textContent(), /@scout/);
      assert.equal(await field.inputValue(), "An edit");
      assert.equal(await dialog.evaluate(node => node.contains(document.activeElement)), true);
      await emit([{ ...juniper, reserved: juniper.reserved.slice(1) }, withHandles[1]]);
      assert.equal(await lines.count(), 1);
    }, { list: [juniper, withHandles[1]], viewport: { width, height: 740 },
      answer: count => count === 1 ? { status: 503, json: { error: "policy_unavailable" } } : { json: { profile: NONE, handle: "juniper" } } });
  });
}

test("an invalid @ name is refused without sending the form", async () => {
  await withRoom(async ({ sends, dialog, open, face, at, button }) => {
    const refused = dialog.locator('[data-part="handle"] > [role=alert]').filter({ hasText: /\S/ });
    await open(face(1));
    for (const word of ["-kite", "kite-"]) {
      await at.fill(word);
      await button("Save").press("Enter");
      await refused.waitFor();
    }
    assert.deepEqual(sends, []);
  }, { list: [juniper, withHandles[1]] });
});

test("name conflicts identify the holder and how to recover the name", async () => {
  const gone = { id: juniper.id, handle: juniper.handle, label: "Rivet", provider: juniper.provider };
  const outside = { ...juniper, id: "out.3b7a0e94d1c5", site: "outside", handle: "pebble", handles: ["pebble"], reserved: [],
    label: "Pebble", profile: { name: "Pebble", look: "rose", face: null } };
  // `names` is the holder that the note names, or null for nobody.
  const groups = [
    [false, [juniper, outside, withHandles[1]], [], [
      { error: "handle_reserved", value: "kite", reserved: true, names: "Juniper" },
      { error: "handle_reserved", value: "pebble", names: null },
      { error: "handle_taken", value: "juniper", names: "Juniper" },
      { error: "name_taken", value: "@JUNIPER", names: "Juniper" },
      { error: "name_taken", value: "Claude desk", label: true, names: "Juniper" },
      // An agent of another site holds no name here, and nobody in this room has the last one.
      { error: "name_taken", value: "Pebble", names: null },
      { error: "handle_taken", value: "moss", names: null },
    ]],
    [true, [withHandles[1]], [gone], [
      // The server's answer has the chat name, and the snapshot only the label.
      { error: "handle_reserved", value: "kite", reserved: true, names: "Juniper" },
      { error: "handle_taken", value: "juniper", names: "Rivet" },
      { error: "name_taken", value: "Juniper", names: "Rivet" },
      // The label, which no dialog changes, and a chat name that the snapshot does not have.
      { error: "name_taken", value: "Rivet", label: true, names: "Rivet" },
      { error: "handle_taken", value: "rivet", label: true, names: "Rivet" },
      { error: "name_taken", value: "Scout", names: null },
      { error: "handle_taken", value: "scout", names: null },
    ]],
  ];
  for (const [out, list, removed, cases] of groups) {
    let reply;
    await withRoom(async ({ sends, dialog, open, face, at, field, button }) => {
      for (const { error, value, reserved, label, names } of cases) {
        reply = { error, ...(reserved && { agent: gone.id, name: "Juniper", until: LAST_DAY }) };
        const input = error === "name_taken" ? field : at;
        const before = sends.length;
        await open(face(list.length - 1));
        await input.fill(value);
        await button("Save").press("Enter");
        const note = dialog.locator('[role="alert"]').filter({ hasText: /\S/ });
        await note.waitFor();
        const words = await note.textContent();
        const row = `${error} ${value}, ${out ? "taken out" : "present"}: ${words}`;
        assert.deepEqual(["Juniper", "Rivet", "Pebble", "Planner"].filter(name => words.includes(name)), names ? [names] : [], row);
        assert.equal(await input.getAttribute("aria-invalid"), "true");
        assert.equal(await input.inputValue(), value);
        if (reserved) {
          assert.match(words, /@kite/);
          assert.match(words, /January 21/);
          assert.match(words, /free/i);
        } else {
          assert.doesNotMatch(words, /January 21/, row);
        }
        assert.equal(/Agents/.test(words), Boolean(out && names), row);
        // The dialog of the holder is no way to free its label.
        assert.equal(/Name and icon/.test(words), Boolean(names && !label), row);
        assert.equal(sends.length, before + 1);
        assert.equal(sends.at(-1)[1][error === "name_taken" ? "name" : "handle"], value);
        await button("Cancel").click();
        await dialog.waitFor({ state: "detached" });
      }
    }, { list, removed, answer: () => ({ status: 409, json: reply }) });
  }
});

test("a reserved name without holder details uses the room snapshot", async () => {
  await withRoom(async ({ sends, dialog, open, face, at, button }) => {
    await open(face(1));
    await at.fill("kite");
    await button("Save").press("Enter");
    const note = dialog.locator('[data-part="handle"] [role=alert]').filter({ hasText: /January 21/ });
    await note.waitFor();
    assert.match(await note.textContent(), /Juniper/);
    assert.equal(sends[0][1].handle, "kite");
  }, { list: [juniper, withHandles[1]], answer: () => ({ status: 409, json: { error: "handle_reserved" } }) });
});

test("a dialog that is not of a room member names nobody for a taken name", async () => {
  await withRoom(async ({ page, dialog, field, button }) => {
    await page.locator('.room-side .member[data-role="operator"] button.name').first().click();
    await dialog.waitFor();
    await field.fill("Juniper");
    await button("Save").click();
    const note = dialog.locator('[data-part="name"] [role=alert]').filter({ hasText: /\S/ });
    await note.waitFor();
    assert.doesNotMatch(await note.textContent(), /Juniper/);
  }, { list: [juniper, withHandles[1]], answer: () => ({ status: 409, json: { error: "name_taken" } }) });
});

test("without the key reserved the dialog says nothing of old @ names", async () => {
  const { reserved: _, ...older } = juniper;
  await withRoom(async ({ dialog, open, face, at }) => {
    await open(face(0));
    assert.equal(await at.count(), 1);
    assert.equal(await dialog.locator(".old-names").count(), 0);
    assert.equal(await dialog.getByText("30 days").count(), 0);
  }, { list: [older, withHandles[1]] });
});

test("the dialog works by keyboard, and Escape and Cancel send nothing and give the focus back", async () => {
  await withRoom(async ({ page, sends, dialog, open, face, field, button, hasFocus }) => {
    for (const leave of [() => page.keyboard.press("Escape"), () => button("Cancel").press("Enter")]) {
      await open(face(0));
      assert.equal(await dialog.evaluate(node => node.contains(document.activeElement)), true);
      assert.equal(await hasFocus(field), false, "no keyboard of a phone covers the faces");
      await field.fill("Other");
      await leave();
      await dialog.waitFor({ state: "detached" });
      assert.equal(await hasFocus(face(0)), true);
    }
    assert.deepEqual(sends, []);

    await face(0).press("Enter");
    const entry = page.getByRole("menuitem", { name: "Name and icon" });
    for (let press = 0; press < 5 && !await hasFocus(entry); press++) await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await dialog.waitFor();
    await field.fill("Critic");
    await button("Teal").focus();
    await page.keyboard.press("Tab");
    assert.equal(await hasFocus(button("Blue")), true);
    await page.keyboard.press("Space");
    assert.equal(await button("Blue").getAttribute("aria-pressed"), "true");
    await field.press("Enter");
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends.map(([, body]) => body),
      [{ room: "desk", member: "claude-a", name: "Critic", look: "blue" }]);
  });
});

test("the offer and the @ name work by keyboard", async () => {
  await withRoom(async ({ page, sends, dialog, open, face, at, offer, button, hasFocus }) => {
    await open(face(0));
    await dialog.getByLabel("Name in rooms", { exact: true }).focus();
    await page.keyboard.press("Control+A");
    await page.keyboard.type("Juniper the Gardener");
    await offer.waitFor();
    // The offer stands after the field of the name, so one Tab reaches it: the label and its "Standard" come before.
    await page.keyboard.press("Tab");
    assert.equal(await hasFocus(offer), true);
    await page.keyboard.press("Enter");
    await offer.waitFor({ state: "detached" });
    assert.equal(await hasFocus(at), true);
    assert.deepEqual(sends, []);
    await page.keyboard.press("End");
    await page.keyboard.type("-2");
    await page.keyboard.press("Tab");
    assert.equal(await hasFocus(dialog.locator('[data-part="face"]').getByRole("button", { name: "Standard" })), true);
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Enter");
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends.map(([, body]) => body), [{ room: "desk", member: "claude-a", name: "Juniper the Gardener",
      handle: "juniperthegardener-2" }]);
  }, { list: withHandles });
});

test("color-only, face-only and unchanged saves send only what changed", async () => {
  await withRoom(async ({ page, sends, dialog, open, face, button }) => {
    await open(face(0));
    await button("Save").click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends, []);

    await open(face(0));
    await button("Blue").click();
    await button("Save").click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends[0][1], { room: "desk", member: "claude-a", look: "blue" });

    const other = await page.locator(".room-side .member[data-color]:not([data-role]) .face").nth(1).getAttribute("data-face");
    const free = other === "owl" ? "frog" : "owl";
    await open(face(0));
    await button(other === "owl" ? "Frog" : "Owl").click();
    await button("Save").click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends[1][1], { room: "desk", member: "claude-a", face: free });
  });
});

test("with eight members on a phone every control is a full target on the page, and only their seven faces are taken", async () => {
  const eight = Array.from({ length: 8 }, (_, index) => ({ ...planner, id: `agent-${index}`, handle: `agent-${index}`,
    handles: [`agent-${index}`], label: `Agent ${index}`, profile: NONE }));
  for (const [width, height] of [[320, 568], [360, 740]]) await withRoom(async ({ page, dialog, open, field, offer }) => {
    await page.locator(".open-members").click();
    await open(page.locator(".room-dialog .member button.name").last());
    await field.fill("Greenhouse-Gardener of the room");
    await offer.waitFor();
    const box = await dialog.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= height, JSON.stringify(box));
    assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true, "nothing scrolls sideways");
    assert.deepEqual(await dialog.locator(".colors button").evaluateAll(nodes => nodes.map(node => node.title)),
      ["Teal", "Blue", "Violet", "Rose", "Amber", "Green", "Slate", "Brown"]);
    const order = await dialog.locator("[data-part]").evaluateAll(nodes => nodes.map(node => node.dataset.part));
    assert.deepEqual(order, ["name", "handle", "face", "look"], "the fields come first, away from the keyboard");
    assert.ok(await dialog.locator(".face-choices button").count() >= 24);
    for (const control of await dialog.locator("button, input").all()) {
      const { width, height } = await control.boundingBox();
      assert.ok(width >= 44 && height >= 44, `${await control.evaluate(node => node.outerHTML)}: ${width} x ${height}`);
    }
    assert.equal(await dialog.locator(".face-choices button:disabled").count(), 7);
  }, { list: eight, viewport: { width, height } });
});

test("the person's own dialog saves name, color and face, and the room shows them at once", async () => {
  const own = { name: "Juniper", look: "green", face: "fox" };
  // The name of the person stands at the own message on a phone, and in the list of the members on a wide page.
  for (const [width, place] of [[390, '.message[data-role="operator"]'], [1280, '.room-side .member[data-role="operator"]']]) await withRoom(async ({
    page, sends, dialog, field, button, hasFocus }) => {
    const name = page.locator(`${place} button.name`).first();
    await name.click();
    await dialog.getByRole("heading", { name: "Your name and icon" }).waitFor();
    assert.equal(await button("Curls").getAttribute("aria-pressed"), "true", "the standard face");
    await button("Fox").click();
    await button("Green").click();
    await field.fill("Juniper");
    await button("Save").click();
    await dialog.waitFor({ state: "detached" });
    assert.deepEqual(sends, [["/api/room/person", own]]);
    assert.equal(await name.textContent(), "Juniper");
    assert.equal(await hasFocus(name), true);
    assert.equal(await page.locator(`${place}[data-color="green"] .face[data-face="fox"]`).first().isVisible(), true, place);
    if (!await page.locator("#rail-settings").isVisible()) await page.locator("#open-sessions").click();
    await page.locator("#rail-settings").click();
    if (width > 704) await page.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "Your name and icon" }).click();
    await page.locator(".person-choice", { hasText: "Juniper" }).click();
    await dialog.waitFor();
    assert.equal(await field.inputValue(), "Juniper");
  }, { answer: async () => ({ json: { person: own } }), viewport: { width, height: 720 } });
});

test("the dialog of a member that leaves closes for good, and a server that cannot rename gets no entry", async () => {
  await withRoom(async ({ page, emit, dialog, open, face }) => {
    await open(face(1));
    await emit(members.slice(0, 1));
    await dialog.waitFor({ state: "detached" });
    await emit(members);
    await face(1).waitFor();
    assert.equal(await dialog.count(), 0);
    await emit(fixture.members);
    await face(1).click();
    await page.getByRole("menuitem", { name: "Nudge" }).waitFor();
    assert.equal(await page.getByRole("menuitem", { name: "Name and icon" }).count(), 0);
  });
});

// The layout of the two name fields (rename.css): a field takes the whole width of its part, its label ends before its
// button, and the helper text under it stays quiet.
test("rename.css gives each name field the whole width, and its label the room beside its button", () => {
  const style = fs.readFileSync(path.join(__dirname, "..", "parlor_room/web/room-feed/rename.css"), "utf8");
  for (const rule of [".rename .part-head label { flex: 1 1 auto; min-width: 0; }", ".rename .hint { color: var(--muted); font-size: .8125rem; }",
    '.rename [data-part="list-name"] .field-note { min-block-size: 0; }']) assert.ok(style.includes(rule), rule);
  assert.match(style, /\.rename input \{[^}]*width: 100%;\s*box-sizing: border-box;/);
});
