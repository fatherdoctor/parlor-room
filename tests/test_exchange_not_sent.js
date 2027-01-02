// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The menu at "Not sent. Check options" in a shared room, and the place of the open marks in a group of messages. The test
// plays the routes; every name and text is invented, and no request leaves it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const REMOVE = "/api/exchange/delete";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const TEXT = "The plan of Kite";
const own = (seq, text) => ({ id: String(seq).padStart(32, "0"), seq, kind: "message", role: "user", sender_id: "operator", text,
  timestamp: 1797725000 + seq, mentions: [] });
const snapshotOf = (messages, outbound) => ({ ...fixture, earlier: null, images: {}, messages,
  room: { ...fixture.room, kind: "shared" }, exchange: { pair: "7d1e0b9c4a2f5368", state: "confirmed", site_slug: "north",
    link: "current", link_reason: null, held: null, external: {}, outbound, not_taken_here: {}, removed: [],
    partner: { site: "0c93e5d1a7b84f26", slug: "south", label: "South" } } });
const notSent = snapshotOf([own(1, TEXT)], { 1: { state: "not_sent", why: "unsupported" } });

async function withRoom(run, { snapshot = notSent, answer = () => ({ json: { removed: true, partner: "not_sent" } }), width = 1280 } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 740 } });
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
    const posts = [];
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [
          { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "shared" }] } });
      }
      if (route.request().method() === "POST") posts.push([pathname, route.request().postDataJSON()]);
      if (pathname === REMOVE) return route.fulfill(answer());
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=desk`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await emit(snapshot);
    await page.locator('.feed [data-seq="1"]').waitFor();
    const menu = page.locator("dialog.member-menu[open]");
    const button = page.getByRole("button", { name: "Not sent. Check options" });
    const field = page.locator(".room .composer textarea");
    await run({
      page, emit, menu, button, field,
      acts: () => posts.filter(([pathname]) => /^\/api\/(exchange|room\/send)/.test(pathname)),
      choose: name => menu.getByRole("menuitem", { name, exact: true }).click(),
      hasFocus: locator => locator.evaluate(node => node === document.activeElement),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

for (const width of [390, 1280]) {
  test(`at ${width} px the menu opens at the message, and Escape or a press beside it gives the focus back`, async () => {
    await withRoom(async ({ page, menu, button, hasFocus, acts }) => {
      for (const close of [() => page.keyboard.press("Escape"), () => page.mouse.click(5, 100)]) {
        await button.click();
        await menu.waitFor();
        await menu.getByText("The other side needs a newer Parlor.").waitFor();
        const items = menu.locator("[role=menuitem]");
        assert.deepEqual(await items.allTextContents(), ["Edit and send again", "Remove"]);
        assert.equal(await hasFocus(items.nth(0)), true);
        assert.equal(await menu.evaluate(node => node.closest(".feed") === null), true, "no refresh of the feed can move it");
        await page.keyboard.press("ArrowDown");
        assert.equal(await hasFocus(items.nth(1)), true);
        await page.keyboard.press("ArrowDown");
        assert.equal(await hasFocus(items.nth(0)), true, "the last entry goes on to the first");
        const box = await menu.boundingBox();
        assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= width && box.y + box.height <= 741, JSON.stringify(box));
        await close();
        await menu.waitFor({ state: "detached" });
        assert.equal(await hasFocus(button), true);
      }
      assert.deepEqual(acts(), []);
    }, { width });
  });
}

test("Edit and send again fills the empty box, sets the focus there and sends nothing", async () => {
  await withRoom(async ({ page, menu, button, field, choose, hasFocus, acts }) => {
    await button.click();
    await choose("Edit and send again");
    await menu.waitFor({ state: "detached" });
    await page.waitForFunction(text => document.querySelector(".room .composer textarea").value === text, TEXT);
    assert.equal(await hasFocus(field), true);
    assert.deepEqual(acts(), []);
  });
});

test("a box that holds text is not replaced, and the menu says so", async () => {
  await withRoom(async ({ menu, button, field, choose, acts }) => {
    await field.fill("A draft of Moss");
    await button.click();
    await choose("Edit and send again");
    await menu.getByText("Send or clear your draft first.").waitFor();
    assert.equal(await field.inputValue(), "A draft of Moss");
    assert.deepEqual(acts(), []);
  });
});

test("a box that holds only whitespace is not replaced", async () => {
  await withRoom(async ({ menu, button, field, choose, acts }) => {
    await field.fill("  ");
    await button.click();
    await choose("Edit and send again");
    await menu.getByText("Send or clear your draft first.").waitFor();
    assert.equal(await field.inputValue(), "  ");
    assert.deepEqual(acts(), []);
  });
});

test("Remove asks the server once and closes the menu; a refusal stays in it as one line", async () => {
  const asked = [REMOVE, { room: "desk", seq: 1 }];
  await withRoom(async ({ page, emit, menu, button, acts }) => {
    await button.click();
    await menu.getByRole("menuitem", { name: "Remove", exact: true }).evaluate(node => { node.click(); node.click(); });
    await menu.waitFor({ state: "detached" });
    assert.deepEqual(acts(), [asked]);
    await emit(snapshotOf([own(1, "Removed from the room")], { 1: { state: "removed", why: "here_only" } }));
    await page.locator(".feed").getByText("Removed here only").waitFor();
    assert.equal(await button.count(), 0);
  });
  await withRoom(async ({ menu, button, choose, acts }) => {
    await button.click();
    await choose("Remove");
    await menu.locator("[role=status]", { hasText: "Nothing was changed: the exchange is unavailable. Try again later." }).waitFor();
    assert.deepEqual(acts(), [asked]);
  }, { answer: () => ({ status: 503, json: { error: "exchange_unavailable" } }) });
});

test("a menu closes for good when its message goes out by itself", async () => {
  const at = entry => snapshotOf([own(1, TEXT)], { 1: entry });
  const waits = at({ state: "waiting", why: "access" });
  await withRoom(async ({ emit, menu, button }) => {
    await button.click();
    await menu.waitFor();
    assert.deepEqual(await menu.locator("[role=menuitem]").allTextContents(), ["Remove"]);
    await emit(at({ state: "queued" }));
    await menu.waitFor({ state: "detached" });
    await emit(waits);
    await button.waitFor();
    assert.equal(await menu.count(), 0);
  }, { snapshot: waits });
});

test("an open menu follows the state of its message", async () => {
  const at = entry => snapshotOf([own(1, TEXT)], { 1: entry });
  await withRoom(async ({ emit, menu, button }) => {
    await button.click();
    await menu.waitFor();
    await emit(at({ state: "not_sent", why: "secret" }));
    await menu.getByText("It looks like a password or key.").waitFor();
    assert.deepEqual(await menu.locator("[role=menuitem]").allTextContents(), ["Edit and send again", "Remove"]);
  }, { snapshot: at({ state: "waiting", why: "access" }) });
});

test("a refresh that moves the row leaves the open menu modal and keeps its focus", async () => {
  const first = own(1, "First line");
  const unsent = own(2, TEXT);
  const before = snapshotOf([first, unsent], { 2: { state: "not_sent", why: "unsupported" } });
  const after = { ...snapshotOf([{ ...unsent, seq: 1 }, { ...first, seq: 2 }], { 1: { state: "not_sent", why: "unsupported" } }),
    room_generation: "moved" };
  await withRoom(async ({ page, emit, menu, button, hasFocus }) => {
    await button.click();
    await menu.waitFor();
    const items = menu.locator("[role=menuitem]");
    await page.keyboard.press("ArrowDown");
    assert.equal(await hasFocus(items.nth(1)), true);
    assert.equal(await menu.evaluate(node => node.matches(":modal") && node.closest(".feed") === null), true);
    await emit(after);
    await page.locator('.feed [data-seq="1"]', { hasText: TEXT }).waitFor();
    assert.equal(await menu.evaluate(node => node.open && node.matches(":modal")), true);
    assert.equal(await hasFocus(items.nth(1)), true);
    await page.keyboard.press("Escape");
    await menu.waitFor({ state: "detached" });
    assert.equal(await hasFocus(button), true);
  }, { snapshot: before });
});

for (const width of [390, 1280]) {
  test(`at ${width} px an open mark in a group of a shared room stays and covers nothing`, async () => {
    const messages = [1, 2, 3, 4].map(seq => own(seq, `Line ${seq}`));
    const outbound = { 1: { state: "published" }, 2: { state: "taken" }, 3: { state: "taken" }, 4: { state: "queued" } };
    await withRoom(async ({ page }) => {
      const rows = await page.locator(".feed .message").evaluateAll(nodes => nodes.map(node => ({
        follows: node.hasAttribute("data-follows"), sign: node.querySelector(".sign")?.getBoundingClientRect().toJSON() ?? null,
        bubble: node.querySelector(".body").getBoundingClientRect().toJSON() })));
      assert.deepEqual(rows.map(({ follows }) => follows), [false, true, true, true], "the four are one group");
      assert.deepEqual(rows.map(({ sign }) => (sign?.width ?? 0) > 0), [true, false, true, false]);
      for (const index of [0, 2]) {
        assert.ok(rows[index + 1].bubble.top >= rows[index].sign.bottom, `the bubble after ${index} is free: ${JSON.stringify(rows)}`);
      }
      const gap = index => rows[index + 1].bubble.top - rows[index].bubble.bottom;
      assert.ok(gap(1) < gap(0), "without a mark the messages of a group stand close");
    }, { snapshot: snapshotOf(messages, outbound), width });
  });
}
