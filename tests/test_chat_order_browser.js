// The same order through mouse, touch, keyboard, the arrows of Settings, and a reload. The Rename of the chat list is
// identity only: it offers no moves and writes no order.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const agent = label => ({ id: label.toLowerCase(), label, kind: "session", provider: "codex" });
const room = (label, id = label.toLowerCase()) => ({ id, label, kind: "room", form: "group", members: [] });
const initial = ["Rivet", "Moss", "Kite", "Scout"].map(agent).concat(
  [room("Juniper"), room("Pebble")], Array.from({ length: 12 }, (_, index) => room("Juniper", `juniper-${index}`)));

async function exercise(browser, touch) {
  const context = await browser.newContext({
    viewport: { width: touch ? 360 : 1280, height: 660 }, hasTouch: touch, isMobile: touch,
  });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  let rows = [...initial];
  let refuse;
  let refresh;
  const moves = [];
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget { close() {} };
    const schedule = window.setInterval;
    window.setInterval = (callback, delay, ...args) => {
      if (delay === 10000) window.refreshChats = callback;
      return schedule(callback, delay, ...args);
    };
  });
  await page.route(`${origin}/**`, async route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/api/sessions") {
      const answer = { sessions: rows, site: {} };
      if (refresh) await refresh(route, answer);
      else await route.fulfill({ json: answer });
      return;
    }
    if (pathname === "/api/settings/order") {
      const move = route.request().postDataJSON();
      moves.push(move);
      if (refuse) {
        await refuse;
        return route.fulfill({ status: 422, json: { error: "invalid_order" } });
      }
      const entry = rows.find(row => row.id === move.chat);
      rows = rows.filter(row => row !== entry);
      const i = move.before === null
        ? rows.findLastIndex(row => row.kind === entry.kind) + 1
        : rows.findIndex(row => row.id === move.before);
      rows.splice(i, 0, entry);
      return route.fulfill({ json: { order: rows.map(row => row.id) } });
    }
    if (pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: {} });
    return serveApp(route, pathname);
  });

  const list = page.locator(touch ? "#mobile-session-list" : "#session-list");
  const row = id => list.locator(`[data-session="${id}"]`);
  const dialog = page.locator("dialog.rename[open]");
  const read = () => list.locator(".session-button").evaluateAll(nodes => nodes.map(node => node.dataset.session));
  const check = async (wanted, count) => {
    await page.waitForFunction(({ id, wanted }) => [...document.getElementById(id).querySelectorAll(".session-button")]
      .slice(0, wanted.length).every((node, index) => node.dataset.session === wanted[index]),
    { id: touch ? "mobile-session-list" : "session-list", wanted });
    assert.deepEqual((await read()).slice(0, wanted.length), wanted);
    assert.equal(moves.length, count);
  };
  const point = async id => {
    const { x, y, width, height } = await row(id).boundingBox();
    return { x: x + width / 2, y: y + height / 2 };
  };
  // The words of each status of the list that a person can read, or null without one. The status that is only spoken is a
  // box of one pixel, and the browser calls that visible.
  const listId = touch ? "mobile-session-list" : "session-list";
  const readableNotes = id => {
    const texts = [...document.getElementById(id).querySelectorAll('[role="status"]')].filter(node => {
      const { width, height } = node.getBoundingClientRect();
      return width > 1 && height > 1 && getComputedStyle(node).visibility !== "hidden" && node.textContent.trim();
    }).map(node => node.textContent);
    return texts.length ? texts : null;
  };
  const hash = () => new URL(page.url()).hash;
  const gather = ["rivet", "moss", "kite", "scout", "juniper", "pebble"];

  try {
    await page.goto(`${origin}/#s=moss`);
    if (touch) await page.locator("#open-sessions").click();
    await row("rivet").waitFor();
    if (touch) {
      const session = await context.newCDPSession(page);
      const finger = (type, ...touchPoints) => session.send("Input.dispatchTouchEvent", { type, touchPoints });
      const panel = page.locator(".drawer-panel");
      const scout = await point("scout");
      const rivet = await point("rivet");
      await finger("touchStart", scout);
      await finger("touchMove", { x: scout.x, y: scout.y - 25 });
      await finger("touchMove", { x: scout.x, y: scout.y - 155 });
      await finger("touchEnd");
      await page.waitForFunction(() => document.querySelector(".drawer-panel").scrollTop > 0);
      await page.waitForTimeout(550);
      await check(gather, 0);
      assert.equal(await dialog.count(), 0);
      assert.equal(hash(), "#s=moss");
      await panel.evaluate(node => { node.scrollTop = 0; });
      await page.waitForFunction(() => document.querySelector(".drawer-panel").scrollTop === 0);

      await finger("touchStart", rivet);
      await finger("touchMove", { x: rivet.x, y: rivet.y + 8 });
      await page.waitForTimeout(600);
      await finger("touchMove", { x: rivet.x, y: rivet.y + 11 });
      assert.equal(await dialog.count(), 0);
      await finger("touchEnd");
      await dialog.waitFor();
      // Rename offers no moves, and canceling it writes no order.
      assert.equal(await dialog.getByRole("button", { name: "Move up" }).count(), 0);
      assert.equal(await dialog.getByRole("button", { name: "Move down" }).count(), 0);
      await dialog.getByRole("button", { name: "Cancel" }).click();
      assert.equal(moves.length, 0);

      const kite = await point("kite");
      await finger("touchStart", rivet);
      await page.waitForTimeout(600);
      await finger("touchMove", { x: rivet.x, y: kite.y + 14 });
      const saved = page.waitForResponse(response => response.url().endsWith("/api/settings/order"));
      await finger("touchEnd");
      await saved;
      await check(["moss", "kite", "rivet", "scout", "juniper", "pebble"], 1);
      assert.equal(hash(), "#s=moss");
      assert.equal(await dialog.count(), 0);
      await row("scout").tap();
      await page.waitForURL("**/#s=scout");
    } else {
      const drag = async (id, target) => {
        const start = await point(id);
        await page.mouse.move(start.x, start.y);
        await page.mouse.down();
        await page.mouse.move(target.x, target.y, { steps: 5 });
      };
      await row("rivet").focus();
      await page.keyboard.press("Alt+ArrowUp");
      await check(gather, 0);
      await row("kite").click();
      await page.waitForURL("**/#s=kite");
      await page.locator("#message").evaluate(node => { node.value = "Pebble"; });

      const heading = await list.locator('[data-group="rooms"]').boundingBox();
      const rivet = await point("rivet");
      await drag("rivet", { x: rivet.x, y: heading.y + heading.height / 2 });
      await page.keyboard.press("Escape");
      await page.waitForTimeout(600);
      await page.mouse.move(rivet.x, rivet.y);
      await page.mouse.up();
      await check(gather, 0);
      assert.equal(hash(), "#s=kite");

      rows.push(room("Pebble", "pebble-extra"));
      let holdRefresh;
      const caught = new Promise(resolve => {
        refresh = async (route, answer) => {
          await new Promise(release => { holdRefresh = release; resolve(); });
          await route.fulfill({ json: answer });
        };
      });
      await page.evaluate(() => { void window.refreshChats(); });
      await caught;
      await drag("rivet", { x: rivet.x, y: heading.y + heading.height / 2 });
      refresh = null;
      const refreshed = page.waitForResponse(response => response.url().includes("/api/sessions?summary=1"));
      holdRefresh();
      await refreshed;
      await check(gather, 0);
      assert.equal(await row("pebble-extra").count(), 0);
      const saved = page.waitForResponse(response => response.url().endsWith("/api/settings/order"));
      await page.mouse.up();
      await saved;
      const moved = ["moss", "kite", "scout", "rivet", "juniper", "pebble"];
      await check(moved, 1);
      await row("pebble-extra").waitFor({ state: "attached" });
      assert.equal(hash(), "#s=kite");
      assert.equal(await page.locator("#message").inputValue(), "Pebble");

      let allowRefusal;
      refuse = new Promise(resolve => { allowRefusal = resolve; });
      await row("rivet").focus();
      const refused = page.waitForResponse(response => response.url().endsWith("/api/settings/order"));
      await page.keyboard.press("Alt+ArrowUp");
      assert.deepEqual((await read()).slice(0, 4), ["moss", "kite", "rivet", "scout"]);
      allowRefusal();
      await refused;
      await page.waitForFunction(readableNotes, listId);
      await check(moved, 2);
      assert(await row("rivet").evaluate(node => node === document.activeElement));
      refuse = null;

      // Rename of the chat list is identity only: it offers no moves, and canceling it writes no order.
      await row("rivet").click({ button: "right" });
      await dialog.waitFor();
      assert.equal(await dialog.getByRole("button", { name: "Move up" }).count(), 0);
      assert.equal(await dialog.getByRole("button", { name: "Move down" }).count(), 0);
      await dialog.getByRole("button", { name: "Cancel" }).click();
      assert.equal(moves.length, 2);
      // The order moves in Settings, among the local rows alone, and the list and a reload follow it.
      await page.locator("#rail-settings").click();
      const settings = page.locator("#settings-dialog[open]");
      await settings.locator(".settings-nav button").filter({ hasText: "Agents" }).click();
      const movedThere = page.waitForResponse(response => response.url().endsWith("/api/settings/order"));
      await settings.locator(".agents-setting-row").filter({ hasText: "Rivet" })
        .getByRole("button", { name: "Move up" }).click();
      await movedThere;
      await check(["moss", "kite", "rivet", "scout", "juniper", "pebble"], 3);
    }

    const expected = rows.map(entry => entry.id);
    await page.reload();
    if (touch) await page.locator("#open-sessions").click();
    await row("rivet").waitFor();
    assert.deepEqual(await read(), expected);
    if (!touch) {
      let expire;
      refuse = new Promise(resolve => { expire = resolve; });
      await row("rivet").focus();
      const refused = page.waitForResponse(response => response.url().endsWith("/api/settings/order"));
      await page.keyboard.press("Alt+ArrowUp");
      expire();
      await refused;
      await page.waitForFunction(readableNotes, listId);
      refuse = null;
      refresh = async route => route.fulfill({ status: 401, json: { error: "Open a one-time Parlor Room link" } });
      await page.evaluate(() => { void window.refreshChats(); });
      await page.waitForFunction(() => !document.querySelector("#session-list .session-button"));
      assert.equal(await list.locator('[role="status"]').textContent(), "");
      assert.equal(await page.evaluate(readableNotes, listId), null);
    }
    assert.deepEqual(errors, []);
  } finally {
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const touch of [false, true]) await exercise(browser, touch);
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
