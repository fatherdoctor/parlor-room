// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The dialog "Name and icon" of the menu at a face. The test plays the route, and no request leaves it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const [reviewer, planner] = fixture.members;
const NONE = { name: null, look: null, face: null };
// As a server sends them that cannot change it.
const members = [{ ...reviewer, profile: { name: "Reviewer", look: "teal", face: null } }, { ...planner, profile: NONE }]
  .map(({ handles, ...member }) => member);
// As a server sends them that can change the word after the "@".
const withHandles = members.map(member => ({ ...member, handles: [member.handle] }));
// Noon, so that it is this day in the time zone of the test.
const LAST_DAY = Date.UTC(2027, 0, 21, 12) / 1000;
// Juniper was @kite and @scout before.
const juniper = { ...withHandles[0], handle: "juniper", handles: ["juniper", "kite", "scout"],
  reserved: ["kite", "scout"].map(handle => ({ handle, until: LAST_DAY })), profile: { name: "Juniper", look: "teal", face: null } };

async function withRoom(run, { list = members, removed = [], answer = () => ({ json: { profile: NONE } }),
  viewport = { width: 1280, height: 720 } } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport });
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
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk] } });
      if (pathname.startsWith("/api/room/") && route.request().method() === "POST") {
        sends.push([pathname, route.request().postDataJSON()]);
        return route.fulfill(await answer(sends.length));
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
      field: dialog.getByLabel("Name", { exact: true }), offer: dialog.getByRole("button", { name: /^Use @/ }),
      // Found by what a screen reader hears, with the "@".
      at: dialog.getByRole("textbox", { name: "@ name", exact: true }), button: name => dialog.getByRole("button", { name, exact: true }),
      hasFocus: locator => locator.evaluate(node => node === document.activeElement),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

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
      assert.deepEqual(sends[index][1], { room: "desk", member: "planner-b", ...NONE, ...changed }, words);
    }
  }, { list: [members[0], withHandles[1]] });
});

test("a typed name offers its short form, and a tap only fills the field", async () => {
  const cases = [
    ["Juniper the Gardener", "juniper"], ["Critic", "critic"], ["J the Gardener", "j-the-gardener"],
    ["Fern the Gardener", "fern-the-gardener"], ["Fern", null], ["Moss", null], ["Café owner", "cafe"], ["?! …", null],
    ["Planner-B", null], ["Room keeper", null], [`${"x".repeat(21)} y`, null],
    // An old handle of another member is free only when it is not reserved.
    ["Claude-A", "claude-a"], ["Kite", null], ["Kite the Builder", "kite-the-builder"],
  ];
  await withRoom(async ({ page, sends, open, face, field, at, offer }) => {
    await open(face(1));
    assert.equal(await offer.count(), 0, "nothing was typed");
    for (const [name, expected] of cases) {
      await field.fill(name);
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.deepEqual(await offer.allTextContents(), expected ? [`Use @${expected}`] : [], name);
      assert.equal(await at.inputValue(), "planner-b", "the page does not fill the field by itself");
    }
    await field.fill("Juniper the Gardener");
    await offer.click();
    await offer.waitFor({ state: "detached" });
    assert.equal(await at.inputValue(), "juniper");
    assert.deepEqual(sends, []);
  }, { list: [{ ...withHandles[0], handle: "fern", handles: ["fern", "kite", "claude-a"], reserved: [{ handle: "kite", until: LAST_DAY }] },
    withHandles[1]],
    removed: [{ id: "agy-c", handle: "moss", label: "Critic", provider: "gemini" }] });
});

test("a refusal shows at its field, keeps the edit and frees Save again", async () => {
  const cases = [[422, "invalid_name", "name"], [409, "name_taken", "name"], [422, "invalid_handle", "handle"],
    [409, "handle_taken", "handle"], [422, "invalid_look", "look"],
    [422, "invalid_face", "face"], [503, "policy_unavailable", null]];
  await withRoom(async ({ page, sends, dialog, open, face, field, button }) => {
    await open(face(0));
    await field.fill("Planner");
    for (const [index, [, error, part]] of cases.entries()) {
      // The second press of the double click comes after the answer or before it: one request either way.
      await button("Save").dblclick();
      const notes = part ? dialog.locator(`[data-part="${part}"] [role=alert]`) : dialog.locator("form > [role=alert]");
      await notes.filter({ hasText: /\S/ }).waitFor();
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
      const sent = ["/api/room/profile", { room: "desk", member: "claude-a", name: "Juniper", look: "teal", face: null, free: "kite" }];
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

test("a reserved @ name is refused with its agent and its day, and a bad form is not sent", async () => {
  await withRoom(async ({ sends, dialog, open, face, at, button }) => {
    const refused = dialog.locator('[data-part="handle"] > [role=alert]').filter({ hasText: /\S/ });
    await open(face(1));
    for (const word of ["-kite", "kite-"]) {
      await at.fill(word);
      await button("Save").press("Enter");
      await refused.waitFor();
    }
    assert.deepEqual(sends, []);
    await at.fill("kite");
    await button("Save").press("Enter");
    await refused.filter({ hasText: "January 21" }).waitFor();
    const words = await refused.textContent();
    for (const part of ["@kite", "Juniper"]) assert.ok(words.includes(part), words);
    assert.equal(sends[0][1].handle, "kite");
    // One that the page knows no holder of, such as an agent that was taken out.
    await at.fill("pebble");
    await button("Save").press("Enter");
    await refused.filter({ hasNotText: "January 21" }).waitFor();
    assert.equal(sends.length, 2);
  }, { list: [juniper, withHandles[1]], answer: () => ({ status: 409, json: { error: "handle_reserved" } }) });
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
      [{ room: "desk", member: "claude-a", name: "Critic", look: "blue", face: null }]);
  });
});

test("the offer and the @ name work by keyboard", async () => {
  await withRoom(async ({ page, sends, dialog, open, face, at, offer, button, hasFocus }) => {
    await open(face(0));
    await dialog.getByLabel("Name", { exact: true }).focus();
    await page.keyboard.press("Control+A");
    await page.keyboard.type("Juniper the Gardener");
    await offer.waitFor();
    // "Standard" stands at the end of the line of the name.
    await page.keyboard.press("Tab");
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
      look: "teal", face: null, handle: "juniper-2" }]);
  }, { list: withHandles });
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
  await withRoom(async ({ page, sends, dialog, field, button, hasFocus }) => {
    const name = page.locator('.message[data-role="operator"] button.name').first();
    // On a wide page the own message shows no name. The keyboard still finds its button.
    await name.focus();
    await page.keyboard.press("Enter");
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
    // The members have a column on a wide page, and the own message has its face on a phone.
    for (const [place, width] of [['.message[data-role="operator"]', 390], ['.room-side .member[data-role="operator"]', 1280]]) {
      await page.setViewportSize({ width, height: 720 });
      assert.equal(await page.locator(`${place}[data-color="green"] .face[data-face="fox"]`).first().isVisible(), true, place);
    }
    await page.locator("#open-menu").click();
    await page.getByRole("menuitem", { name: "Settings" }).click();
    await page.locator(".person-choice", { hasText: "Juniper" }).click();
    await dialog.waitFor();
    assert.equal(await field.inputValue(), "Juniper");
  }, { answer: async () => ({ json: { person: own } }) });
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
