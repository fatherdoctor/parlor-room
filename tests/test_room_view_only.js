// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// What a viewer, an operator and an owner find in one room. Every message is invented, and no request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const moss = { id: "moss", label: "Moss", provider: "claude", kind: "session" };
const nameless = fixture.members.map(member => ({ ...member, muted: false, session: null, profile: { name: null, look: null, face: null } }));
const message = (seq, extra = {}) => ({
  id: `aa${String(seq).padStart(30, "0")}`, seq, kind: "message", role: "assistant", text: `Message ${seq}`,
  timestamp: 1797724800 + seq, sender_id: "claude-a", mentions: [], ...extra,
});
const talk = [message(1, { role: "user", sender_id: "kite" }), message(2), message(3, { text: "Hello.\n\n[pitch]\nname: Pebble\nlook: rose" })];

const ROLES = {
  viewer: { capabilities: ["read"], offers: [] },
  operator: { capabilities: ["read", "write"], offers: ["nudge"] },
  owner: { capabilities: ["read", "write", "administer"], offers: ["nudge", "mute", "remove", "add"] },
};
const personOf = role => ({ account: "kite", label: "Kite", role, capabilities: ROLES[role].capabilities, mail: [], devices: [] });

async function withRoom(role, run, { width = 1280, kept = null } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 740 } });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(post => {
      if (post) sessionStorage.setItem("parlor-room:room-post:desk", JSON.stringify([post]));
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          this.url = url;
          window.testStream = this;
        }

        close() {}
      };
    }, kept);
    const sends = [];
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (route.request().method() === "POST") {
        sends.push(pathname);
        return route.fulfill({ json: { ok: true } });
      }
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk, moss] } });
      if (pathname === "/api/rooms") return route.fulfill({ json: { rooms: [], sessions: [], takes_agents: true } });
      if (pathname === "/core/me.js") {
        // The person is known before anything is drawn, as after the answer of /api/me.
        const source = fs.readFileSync(path.join(web, "core/me.js"), "utf8");
        return route.fulfill({ contentType: "text/javascript", body: `${source}\nsetMe(${JSON.stringify(personOf(role))});\n` });
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=desk`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = (messages, members = nameless, now = role) => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })),
    { ...fixture, earlier: null, images: {}, messages, members, people: { kite: "Kite" }, offers: ROLES[now].offers });
    await run({ page, emit });
    assert.deepEqual(sends, [], "nothing is sent by itself");
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

// For each role: what is there. `arrange` counts the rows of the list that say the keys which move them, and `holds` the
// rows that open "Name and icon": the room of several agents has no such name.
const EXPECTED = {
  viewer: { newRoom: 0, arrange: 0, holds: 0, viewOnly: 1, box: 0, roomMenu: 0, headFaces: 0, agentName: 0, ownName: 0, pitch: 0, entries: null,
    empty: [], noAgents: [] },
  operator: { newRoom: 0, arrange: 0, holds: 0, viewOnly: 0, box: 1, roomMenu: 0, headFaces: 2, agentName: 1, ownName: 1, pitch: 0, entries: ["Nudge"],
    empty: ["Write to Claude desk", "Write to Planner"], noAgents: [] },
  owner: { newRoom: 1, arrange: 2, holds: 1, viewOnly: 0, box: 1, roomMenu: 1, headFaces: 2, agentName: 1, ownName: 1, pitch: 1,
    entries: ["Nudge", "Mute", "Name and icon", "Remove from room"],
    empty: ["Write to Claude desk", "Write to Planner"], noAgents: ["Agents"] },
};

for (const width of [360, 1280]) {
  for (const [role, expected] of Object.entries(EXPECTED)) {
    test(`at ${width} px the room has for a person with the role ${role} what the role can use`, async () => {
      await withRoom(role, async ({ page, emit }) => {
        await emit(talk);
        await page.locator('.feed [data-seq="3"]').waitFor({ state: "attached" });
        const count = selector => page.locator(selector).count();
        if (role === "owner") {
          for (const place of ["#session-list .new-room", "#rail-new-room button"]) await page.locator(place).waitFor({ state: "attached" });
        }
        else await page.waitForTimeout(200);
        const found = {
          newRoom: await count(width < 800 ? "#session-list .new-room" : "#rail-new-room button"), arrange: await count("#session-list [aria-keyshortcuts]"),
          holds: await namedFromList(page),
          viewOnly: await page.getByText("View only", { exact: true }).count(), box: await count(".room .composer"),
          roomMenu: await roomGroup(page), headFaces: await count(width < 800 ? ".face-row button" : '.room-side .member[data-color]:not([data-role]) button.name'),
          agentName: await count('.feed [data-seq="2"] button.name'), ownName: await count('.feed [data-seq="1"] button.name'),
          pitch: await count(".pitch"), entries: null,
        };
        assert.equal(await count(width < 800 ? ".face-row .face" : ".room-side .member:not([data-role]) .face"), 2, "the faces are there for everyone");
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "nothing scrolls sideways");
        if (role === "viewer") {
          const line = await page.locator(".view-only").boundingBox();
          assert.ok(line.x >= 0 && line.x + line.width <= width && line.y + line.height <= 740, JSON.stringify(line));
          await page.locator('.feed [data-seq="2"] .face').click();
          assert.equal(await count("dialog[open]"), 0, "a face without a menu opens nothing");
        } else {
          await page.locator(page.viewportSize().width < 800 ? ".face-row button" : '.room-side .member[data-color]:not([data-role]) button.name').first().click();
          found.entries = await page.locator("dialog.member-menu[open] [role=menuitem]").allTextContents();
          await page.keyboard.press("Escape");
        }

        const buttons = () => page.locator(".empty-room button").allTextContents();
        await emit([]);
        await page.locator(".empty-room").waitFor();
        found.empty = await buttons();
        await emit([], []);
        await page.locator(".empty-room.no-agents").waitFor();
        found.noAgents = await buttons();
        assert.deepEqual(found, expected);
      }, { width });
    });
  }
}

// Each control of an owner, open at the moment when the right goes. `open` opens it, `gone` is what must not stay.
const menuEntry = async (page, name) => {
  await page.locator("#open-menu").click();
  await page.getByRole("menuitem", { name }).click();
};
const roomEntry = async (page, name) => {
  await page.locator("#open-menu").click();
  await page.getByRole("menuitem", { name, exact: true }).click();
};
// The entries of the room are a group in the menu More: how many such groups the menu shows.
const roomGroup = async page => {
  await page.locator("#open-menu").click();
  const groups = await page.getByRole("group", { name: "Room" }).count();
  await page.keyboard.press("Escape");
  return groups;
};
const faceMenu = page => page.locator(page.viewportSize().width < 800 ? ".face-row button" : '.room-side .member[data-color]:not([data-role]) button.name').first().click();
const NAMING = "dialog.rename[open]";
// How many rows of the list open "Name and icon" from their context menu. No row says this in a title any more, so the
// test does what the person does. The event goes to the row itself, because a phone has the list behind a button.
const namedFromList = async page => {
  const dialog = page.locator(NAMING);
  let opened = 0;
  for (const id of ["desk", "moss"]) {
    await page.locator(`#session-list [data-session="${id}"]`).dispatchEvent("contextmenu");
    if (!await dialog.waitFor({ timeout: 1000 }).then(() => true, () => false)) continue;
    opened += 1;
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await dialog.waitFor({ state: "detached" });
  }
  return opened;
};
const CONTROLS = [
  ["New room", page => page.locator("#rail-new-room button").click(),".rooms-dialog[open]"],
  ["the menu of the room", page => page.locator("#open-menu").click(), '[role=group][aria-label="Room"]'],
  ["Rename of the room", page => roomEntry(page, "Rename"), ".name-edit"],
  ["Agents of the room", page => roomEntry(page, "Agents"), "dialog[open]"],
  ["Answers in order", page => roomEntry(page, "Answers in order"), "dialog[open]"],
  ["Room limits", page => roomEntry(page, "Room limits"), "dialog[open]"],
  ["Messages without @", page => roomEntry(page, "Messages without @"), "dialog[open]"],
  ["Delete room", page => roomEntry(page, "Delete room"), "dialog[open]"],
  ["the menu of a face", faceMenu, "dialog.member-menu[open]"],
  ["the name of an agent in the room", async page => {
    await faceMenu(page);
    await page.getByRole("menuitem", { name: "Name and icon" }).click();
  }, NAMING],
  ["the name of an agent in the list", page => page.locator('#session-list [data-session="moss"]').click({ button: "right" }), NAMING],
  ["the colors in Settings", async page => {
    await page.locator("#rail-settings").click();
    await page.locator(".settings-nav").getByRole("button", { name: "Look" }).click();
  }, "#settings-dialog .color-sets"],
  // A wide page has the own name only in the list of the members.
  ["the own name, from the talk", page => page.locator('.feed [data-seq="1"] button.name').click(), NAMING, 390],
  ["the own name, from the list of the members", page => page.locator('.room-side .member[data-role="operator"] button.name').click(), NAMING],
  ["the own name in Settings", async page => {
    await page.locator("#rail-settings").click();
    await page.getByRole("navigation", { name: "Settings sections" })
      .getByRole("button", { name: "Your name and icon" }).click();
    await page.locator(".person-choice").click();
  }, `${NAMING}, .person-choice`],
];
for (const [name, open, gone, width = 1280] of CONTROLS) {
  test(`${name} closes when the right goes, and does not come back by itself`, async () => {
    await withRoom("owner", async ({ page, emit }) => {
      const become = async role => {
        await page.evaluate(async value => (await import("/core/me.js")).setMe(value), personOf(role));
        await emit(talk, nameless, role);
      };
      await emit(talk);
      await page.locator('.feed [data-seq="3"]').waitFor({ state: "attached" });
      // A phone has the list behind a button.
      const listed = () => page.locator("#rail-new-room button").waitFor({ state: width < 800 ? "attached" : "visible" });
      await listed();
      await open(page);
      await page.locator(gone).first().waitFor();
      await become("viewer");
      await page.waitForFunction(selector => !document.querySelector(selector), gone);
      await become("owner");
      await listed();
      await page.waitForTimeout(100);
      // The part of an open Settings is there again with the right. A dialog, a menu and a field are not. The menu More stays open as the person left it, and shows the entries of the room again.
      const dialogs = gone.split(", ").filter(selector => !/color-sets|person-choice|aria-label="Room"/.test(selector));
      for (const selector of dialogs) assert.equal(await page.locator(selector).count(), 0, selector);
    }, { width });
  });
}

test("who is no owner any more has no New room and no Name and icon", async () => {
  await withRoom("owner", async ({ page, emit }) => {
    await emit(talk);
    await page.evaluate(async value => (await import("/core/me.js")).setMe(value), personOf("operator"));
    // The row of a wide page, and the button of a phone in the heading.
    await page.waitForFunction(() => !document.querySelector("#rail-new-room button, #session-list .new-room"));
    await page.evaluate(() => { location.hash = "#s=moss"; });
    await page.locator("#session-title", { hasText: "Moss" }).waitFor();
    await page.locator("#open-menu").click();
    await page.locator("#open-details").waitFor();
    assert.equal(await page.getByRole("menuitem", { name: "Name and icon" }).count(), 0);
  });
});

test("a viewer gets no draft and no unconfirmed post of the person before", async () => {
  const kept = { id: "c1".repeat(16), text: "A post of before", at: 1797724800, state: "unconfirmed", image: false };
  const texts = page => page.evaluate(() => [...document.querySelectorAll(".room .copy")].map(node => node.textContent)
    .concat([...document.querySelectorAll(".room textarea")].map(node => node.value)));
  for (const role of ["viewer", "operator"]) {
    await withRoom(role, async ({ page, emit }) => {
      await page.evaluate(async () => (await import("/composer/box.js")).writeDraft("desk", "A draft of before"));
      await emit([message(1)]);
      await page.locator('.feed [data-seq="1"]').waitFor({ state: "attached" });
      if (role === "operator") {
        await page.locator(".receipt .again").waitFor();
        assert.deepEqual(await texts(page), ["Message 1", "A post of before", "A draft of before"]);
        // The same page with a lower role.
        await page.evaluate(async value => (await import("/core/me.js")).setMe(value), personOf("viewer"));
        await page.locator(".view-only").waitFor();
      }
      assert.deepEqual(await texts(page), ["Message 1"], role);
    }, { kept });
  }
});
