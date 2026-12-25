// "Name and icon" of an agent in the chat list, on two devices that share one server: a long press and the three-dot menu
// open it, the name wins over the label of the configuration, survives a reload, shows on the other device and goes back.
// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser. tests/test_settings_api.py has the server
// itself. Every name is invented, and no request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  // What the server has: the names of the list, and the icons of the room.
  const given = {};
  const icons = { rivet: { look: null, face: null }, moss: { look: "rose", face: "owl" } };
  const roomNames = { rivet: "Rivet", moss: "Moss" };
  const saves = [];
  // What the lists say of a session that is not open and of the room: both are well and have a time.
  const well = { status: "Connected", lastActivity: 1797724800 };
  let rivetNow = well;
  let deskNow = { last_seq: 0, last_note: 0, last_at: 1797724800 };
  const list = () => [
    { id: "rivet", label: "Codex", provider: "codex", kind: "session", summary: rivetNow },
    { id: "moss", label: "Claude", provider: "claude", kind: "session" },
    { id: "desk", label: "Signal Lab", kind: "room", form: "group", room_kind: "local",
      members: Object.entries(icons).map(([id, icon]) => ({ id, session: id, ...icon })) },
  ].map(row => given[row.id] ? { ...row, given: { name: given[row.id] } } : row);
  const snapshot = () => ({ ...fixture, room: { ...fixture.room, label: "Signal Lab" }, offers: [], removed: [], messages: [],
    members: Object.entries(icons).map(([id, icon]) => ({ ...fixture.members[0], id, handle: id, session: id,
      label: id === "rivet" ? "Codex" : "Claude", profile: { name: roomNames[id], ...icon } })) });

  const device = async (options = {}) => {
    const context = await browser.newContext({ viewport: { width: 1000, height: 800 }, colorScheme: "dark", ...options });
    const page = await context.newPage();
    page.errors = [];
    page.on("pageerror", error => page.errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) { super(); this.url = url; window.testStream = this; }
        close() {}
      };
    });
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: list() } });
      if (pathname === "/api/room/summary") {
        return route.fulfill({ json: { room_generation: fixture.room_generation, member_count: 2, paused: false, muted: false, ...deskNow } });
      }
      if (pathname === "/api/settings/chat") {
        const { chat, name, look, face } = route.request().postDataJSON();
        saves.push({ chat, name, look, face });
        if (name === "x".repeat(41)) return route.fulfill({ status: 422, json: { error: "invalid_name" } });
        if (name) given[chat] = name;
        else delete given[chat];
        icons[chat] = { look, face };
        return route.fulfill({ json: { chat, agent: chat, given: name ? { name } : {} } });
      }
      if (pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: { error: "none" } });
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=moss`);
    await page.locator(".session-button").first().waitFor({ state: "attached" });
    return page;
  };
  const row = (page, id, place = "#session-list") => page.locator(`${place} [data-session="${id}"]`);
  const nameOf = (page, id, place) => row(page, id, place).locator("strong").textContent();
  const faceOf = (page, id, place) => row(page, id, place).locator(".face").getAttribute("data-face");
  const dialog = page => page.locator("dialog.rename[open]");
  const becomes = async (read, wanted, why, turns = 60) => {
    for (let turn = 0; turn < turns && await read() !== wanted; turn += 1) await new Promise(done => setTimeout(done, 200));
    assert.equal(await read(), wanted, why);
  };
  try {
    const desktop = await device();
    assert.equal(await nameOf(desktop, "moss"), "Claude");
    assert.equal(await row(desktop, "moss").locator("small").count(), 0, "no second line");
    assert.equal(await faceOf(desktop, "moss"), "owl", "the face of the room");
    assert.equal(await row(desktop, "desk").locator(".face").count(), 1);
    assert.equal(await faceOf(desktop, "desk"), "house", "a room of several has a picture and no face of an agent");

    // The look of the list on a wide page: one line for each chat, and the state in the dot on the face. The look of this
    // device is on before the first paint, and its colors are what the measures below read.
    await desktop.waitForFunction(() => document.documentElement.dataset.look);
    const side = locator => locator.evaluate(node => {
      const { width, height } = node.getBoundingClientRect();
      return [Math.round(width), Math.round(height)];
    });
    const font = (locator, property) => locator.evaluate((node, name) => getComputedStyle(node)[name], property);
    assert.equal((await side(desktop.locator("#session-rail")))[0], 248, "the menu is 15.5rem wide");
    for (const id of ["moss", "rivet", "desk"]) {
      assert.equal((await side(row(desktop, id)))[1], 36, `the row of ${id} is 2.25rem high`);
    }
    assert.deepEqual(await side(row(desktop, "moss").locator(".face")), [24, 24], "the face is 1.5rem");
    assert.deepEqual(await side(row(desktop, "moss").locator(".status-dot")), [8, 8], "the dot is 0.5rem");
    // The dot stands on the lower right corner of the face, and a ring of the panel's color goes around it.
    const corners = await desktop.evaluate(() => {
      const list = document.querySelector('#session-list [data-session="moss"]');
      const edge = node => { const { right, bottom } = node.getBoundingClientRect(); return [right, bottom]; };
      return [edge(list.querySelector(".face")), edge(list.querySelector(".status-dot"))];
    });
    assert.ok(corners[0].every((edge, index) => Math.abs(edge - corners[1][index]) <= 1),
      `the dot stands on the corner of the face: ${JSON.stringify(corners)}`);
    const [panel, ring] = await desktop.evaluate(() => [
      getComputedStyle(document.querySelector("#session-rail")).backgroundColor,
      getComputedStyle(document.querySelector('#session-list [data-session="moss"] .status-dot')).boxShadow,
    ]);
    assert.ok(ring.startsWith(panel), `the ring is in the panel's color: ${ring} on ${panel}`);
    assert.equal(await font(row(desktop, "moss").locator(".session-name"), "fontSize"), "13px", "the name");
    assert.equal(await font(row(desktop, "moss").locator(".session-name strong"), "fontWeight"), "400", "the name");
    assert.equal(await font(row(desktop, "rivet").locator(".session-list-time"), "fontSize"), "11px", "the time");
    assert.equal(await font(desktop.locator('.list-heading[data-group="agents"]'), "fontSize"), "12px", "the heading");
    assert.equal(await font(desktop.locator('.list-heading[data-group="agents"]'), "fontWeight"), "500", "the heading");
    // The open chat has a quiet fill, and no border and no bar.
    const open = desktop.locator('#session-list [aria-current="true"]');
    assert.deepEqual(await open.evaluate(node => ["borderTopWidth", "borderInlineStartWidth"].map(name => getComputedStyle(node)[name])),
      ["0px", "0px"], "the open row has no border");
    assert.notEqual(await open.evaluate(node => getComputedStyle(node).backgroundColor),
      await desktop.locator("#session-rail").evaluate(node => getComputedStyle(node).backgroundColor), "the fill of the open row");
    // A state that is not well keeps its short word, and the dot carries the same word for a screen reader.
    assert.equal(await row(desktop, "moss").locator(".status-dot").getAttribute("data-state"), "connecting");
    assert.equal(await row(desktop, "moss").locator(".state-word").textContent(), "Connecting…");
    assert.equal(await row(desktop, "moss").locator(".status-dot").getAttribute("aria-label"), "Connecting…");
    assert.equal(await row(desktop, "moss").locator(".state-word").isVisible(), true);
    // A state that is well shows no word: the color of the dot says it, and its text is the word.
    assert.equal(await row(desktop, "rivet").locator(".status-dot").getAttribute("data-state"), "ready");
    assert.equal(await row(desktop, "rivet").locator(".state-word").textContent(), "Connected");
    assert.equal(await row(desktop, "rivet").locator(".status-dot").getAttribute("aria-label"), "Connected");
    assert.equal(await row(desktop, "rivet").locator(".state-word").isVisible(), false, "a state that is well shows no word");
    // A room that is well shows no word either. Its dot has no text, so the word stays on the page for a screen reader, in a
    // box of one pixel.
    const roomWord = row(desktop, "desk").locator(".session-list-status > span:last-child");
    await becomes(() => roomWord.textContent(), "Connected · 2 agents", "the word of a room");
    assert.deepEqual(await side(roomWord), [1, 1], "the word of a room that is well is out of sight");
    const roomTime = row(desktop, "desk").locator(".session-list-time");
    assert.ok((await side(roomTime))[0] > 1, "nothing is new, so the room shows its time");

    // Something new in a room, a note or a message: a dot in place of the time, and its words for a screen reader.
    const refresh = () => desktop.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    for (const [now, part, words] of [
      [{ last_note: 2 }, ".new-notes", "new notes"],
      [{ last_seq: 3 }, ".unread", "3 new"],
    ]) {
      deskNow = { ...deskNow, ...now };
      await refresh();
      const news = row(desktop, "desk").locator(part);
      await news.waitFor();
      assert.deepEqual(await side(news), [8, 8], `${words}: a dot`);
      assert.equal(await news.locator(".visually-hidden").textContent(), words);
      assert.deepEqual(await side(roomTime), [1, 1], `${words}: the dot stands in place of the time`);
      assert.equal(await font(news, "backgroundColor"), await desktop.evaluate(() => {
        const probe = document.body.appendChild(document.createElement("i"));
        probe.style.color = "var(--accent)";
        const { color } = getComputedStyle(probe);
        probe.remove();
        return color;
      }), `${words}: the main color`);
      assert.equal((await side(row(desktop, "desk")))[1], 36, `${words}: the row keeps its height`);
    }

    // The longest word beside a time leaves the name a place.
    rivetNow = { ...well, pending: 1 };
    await refresh();
    const asking = row(desktop, "rivet").locator(".state-word", { hasText: "Waiting for approval" });
    await asking.waitFor();
    const [name, word, time] = await Promise.all([row(desktop, "rivet").locator("strong"), asking,
      row(desktop, "rivet").locator(".session-list-time")].map(part => part.boundingBox()));
    assert.ok(name.width >= 47 && word.width >= 40 && name.x + name.width <= word.x && word.x + word.width <= time.x,
      `the name, the word and the time stand side by side: ${JSON.stringify([name, word, time])}`);
    rivetNow = well;

    // The three dots of the open chat.
    await desktop.locator("#open-menu").click();
    await desktop.getByRole("menuitem", { name: "Name and icon" }).click();
    await dialog(desktop).waitFor();
    await dialog(desktop).getByText("Standard: Claude.").waitFor();
    // The face of another agent cannot be had.
    const other = await faceOf(desktop, "rivet");
    assert(await dialog(desktop).locator(`.face-choices button:has([data-face="${other}"])`).isDisabled());
    await dialog(desktop).locator("#rename-name").fill("x".repeat(41));
    await dialog(desktop).getByRole("button", { name: "Save" }).click();
    await dialog(desktop).locator("#rename-note-name", { hasText: "1 to 40" }).waitFor();
    await dialog(desktop).locator("#rename-name").fill("Night desk");
    await dialog(desktop).getByRole("button", { name: "Save" }).click();
    await dialog(desktop).waitFor({ state: "detached" });
    assert.equal(await nameOf(desktop, "moss"), "Night desk", "at once");
    assert.equal(await desktop.locator("#session-title").textContent(), "Night desk", "the head of the chat too");
    assert.deepEqual(saves.at(-1), { chat: "moss", name: "Night desk", look: "rose", face: "owl" });

    await desktop.reload();
    await becomes(() => nameOf(desktop, "moss"), "Night desk", "a reload keeps it");

    // The second device is a phone: a long press in the drawer opens the dialog and selects nothing.
    const phone = await device({ viewport: { width: 412, height: 892 }, hasTouch: true, isMobile: true });
    await phone.locator("#open-sessions").click();
    const drawer = "#mobile-session-list";
    assert.equal(await nameOf(phone, "moss", drawer), "Night desk");
    // The drawer of a phone keeps its two-line rows: the name above and the state below.
    const drawerRow = await row(phone, "moss", drawer).evaluate(node => {
      const box = part => node.querySelector(part).getBoundingClientRect();
      const [name, state] = [box(".session-name"), box(".session-list-status")];
      return { high: Math.round(node.getBoundingClientRect().height), second: state.top >= name.bottom - 1 };
    });
    assert.ok(drawerRow.high >= 64 && drawerRow.second, `the drawer keeps two lines: ${JSON.stringify(drawerRow)}`);
    const touch = await phone.context().newCDPSession(phone);
    const box = await row(phone, "rivet", drawer).boundingBox();
    const at = [{ x: box.x + 60, y: box.y + 20 }];
    // A finger that moves scrolls and opens nothing.
    await touch.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: at });
    await touch.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: at[0].x, y: at[0].y + 40 }] });
    await phone.waitForTimeout(700);
    await touch.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    assert.equal(await dialog(phone).count(), 0);
    await touch.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: at });
    await phone.waitForTimeout(600);
    await touch.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await dialog(phone).waitFor();
    await phone.waitForTimeout(200);
    assert.equal(new URL(phone.url()).hash, "#s=moss", "the row was not selected");
    assert.equal(await dialog(phone).count(), 1, "the end of the press closes nothing");
    await dialog(phone).locator('.face-choices button[title="Frog"]').click();
    await dialog(phone).locator("#rename-name").fill("Day desk");
    await dialog(phone).getByRole("button", { name: "Save" }).click();
    await dialog(phone).waitFor({ state: "detached" });
    assert.deepEqual([await nameOf(phone, "rivet", drawer), await faceOf(phone, "rivet", drawer)], ["Day desk", "frog"]);
    // A short press still selects.
    await row(phone, "rivet", drawer).tap();
    await becomes(async () => new URL(phone.url()).hash, "#s=rivet", "a short press selects");

    // The page that was open all the time follows without a reload.
    await becomes(() => nameOf(desktop, "rivet"), "Day desk", "the other device", 75);
    assert.equal(await faceOf(desktop, "rivet"), "frog");

    // The room shows the same face, its own name, and the name of the list beside it in the menu.
    await row(desktop, "desk").click();
    await desktop.waitForFunction(() => window.testStream.url.includes("/api/room/events"));
    await desktop.evaluate(data => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data })), JSON.stringify(snapshot()));
    const inRoom = desktop.locator('.room-side .member[data-color]:not([data-role]) button.name').first();
    await inRoom.waitFor();
    assert.equal(await desktop.locator(".room-side .member[data-color]:not([data-role]) .face").first().getAttribute("data-face"), "frog");
    await inRoom.click();
    assert.match(await desktop.locator(".member-menu .name").first().textContent(), /^Rivet/);
    assert.equal(await desktop.locator(".member-menu .list-name").textContent(), "Day desk");
    await desktop.keyboard.press("Escape");

    // The right button of a mouse, and "Standard" brings the label of the configuration back.
    await row(desktop, "moss").click({ button: "right" });
    await dialog(desktop).waitFor();
    await dialog(desktop).locator('[data-part="name"]').getByRole("button", { name: "Standard" }).click();
    await dialog(desktop).getByRole("button", { name: "Save" }).click();
    await dialog(desktop).waitFor({ state: "detached" });
    assert.equal(await nameOf(desktop, "moss"), "Claude");
    assert.equal(saves.at(-1).name, null);
    // A row of several agents has no dialog.
    await row(desktop, "desk").click({ button: "right" });
    assert.equal(await dialog(desktop).count(), 0);
    if (process.env.SHOTS) {
      await phone.locator("#open-sessions").click();
      await phone.screenshot({ path: `${process.env.SHOTS}/names-list.png` });
      await row(phone, "moss", drawer).dispatchEvent("contextmenu");
      await dialog(phone).waitFor();
      await phone.waitForTimeout(300);
      await phone.screenshot({ path: `${process.env.SHOTS}/names-dialog.png` });
    }
    assert.deepEqual([...desktop.errors, ...phone.errors], []);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
