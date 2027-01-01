// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The options menu of a message that did not arrive stays modal and interactive when rows are put in anew, in both
// a one-on-one chat and a room, at phone and desktop widths. The room's member menu stays modal too. Every route is
// answered here, every name is invented, and no request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test: runTest } = require("node:test");
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // Without Playwright the browser checks are skipped.
}
const test = (name, fn) => runTest(name, chromium ? {} : { skip: "Playwright is not installed" }, fn);
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const roomFixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const chatEntry = { id: "rivet", label: "Rivet", provider: "claude", kind: "session", send: true };
const roomEntry = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };

const chatEvent = (id, role, text, extra = {}) => ({ id, kind: "message", role, text, timestamp: 1797724800, ...extra });
const chatFirst = chatEvent("e1", "assistant", "Hello from Rivet.");
const chatSnapshot = (events, extra = {}) => ({
  status: "Connected", send: true, generation: "gen-1", events, pending: [], delivery: null, ...extra,
});
const roomMessage = (seq, text, extra = {}) => ({
  id: `aa${String(seq).padStart(30, "0")}`, seq, kind: "message", role: "assistant", text,
  timestamp: 1797724800 + seq, sender_id: "claude-a", mentions: [], ...extra,
});
const roomBase = {
  ...roomFixture, earlier: null, images: {}, mute: { members: [] }, removed: [],
  members: roomFixture.members.map(member => ({ ...member, muted: false })),
};

const VIEWPORTS = [
  ["390x844", { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }],
  ["1280x720", { viewport: { width: 1280, height: 720 }, isMobile: false, hasTouch: false }],
];

async function until(check, words) {
  for (const end = Date.now() + 10000; Date.now() < end; await new Promise(resolve => setTimeout(resolve, 25))) {
    if (await check()) return;
  }
  assert.fail(`not in time: ${words}`);
}

async function withPage(surface, size, run) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage(size);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      // Offline test machines still report navigator.onLine = false; every route here is local.
      Object.defineProperty(navigator, "onLine", { get: () => true });
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          this.url = url;
          this.readyState = 1;
          window.testStream = this;
        }
        close() {}
      };
    });
    const sends = [];
    let sendReply = () => ({ status: 409, json: { error: "other" } });
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [chatEntry, roomEntry] } });
      }
      if (pathname === "/api/room/summary") {
        return route.fulfill({ json: {
          room_generation: roomFixture.room_generation, last_seq: 415, member_count: 2, paused: false, muted: false,
        } });
      }
      if (pathname === "/api/send" || pathname === "/api/room/send") {
        sends.push(route.request().postDataJSON());
        return route.fulfill(sendReply());
      }
      if (pathname === "/api/room/mute") {
        return route.fulfill({ json: { ok: true } });
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=${surface === "chat" ? chatEntry.id : roomEntry.id}`);
    await page.waitForFunction(() => Boolean(window.testStream && document.documentElement.dataset.look));
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    const menu = page.locator("dialog.member-menu[open]");
    const dialog = page.locator("dialog.member-menu");
    const again = page.locator(".receipt .again");
    const isModal = () => menu.evaluate(node => node.matches(":modal"));
    const itemsClickable = () => menu.locator("[role=menuitem]").evaluateAll(nodes => nodes.length > 0 && nodes.every(node => {
      const { left, top, width, height } = node.getBoundingClientRect();
      const hit = document.elementFromPoint(left + width / 2, top + height / 2);
      return width > 0 && height > 0 && hit !== null && (hit === node || node.contains(hit));
    }));
    const hasFocus = locator => locator.evaluate(node => node === document.activeElement);
    const dismissOutside = () => size.hasTouch ? page.touchscreen.tap(5, 100) : page.mouse.click(5, 100);
    await run({
      page, emit, sends, menu, dialog, again, isModal, itemsClickable, hasFocus, dismissOutside,
      setSendReply: fn => { sendReply = fn; },
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

for (const surface of ["chat", "room"]) {
  for (const [label, size] of VIEWPORTS) {
    test(`message menu in a ${surface} at ${label} stays modal across row refreshes, runs all three choices, and returns focus`, async () => {
      await withPage(surface, size, async tools => {
        const { page, emit, sends, menu, dialog, again, isModal, itemsClickable, hasFocus, dismissOutside, setSendReply } = tools;
        const listSelector = surface === "chat" ? "#events" : ".feed";
        const field = surface === "chat" ? page.locator("#message") : page.locator(".room .composer textarea");
        const sendButton = surface === "chat" ? page.locator("#send") : page.locator(".room .composer .send-button");
        let events = [chatFirst];
        let messages = [...roomBase.messages];
        let nextSeq = 416;

        const refresh = async text => {
          if (surface === "chat") {
            const id = `r-${events.length}`;
            events = [...events, chatEvent(id, "assistant", text)];
            await emit(chatSnapshot(events));
            await page.locator(`#events [data-message-id="${id}"]`).waitFor();
          } else {
            const seq = nextSeq++;
            messages = [...messages, roomMessage(seq, text)];
            await emit({ ...roomBase, messages });
            await page.locator(`.feed [data-seq="${seq}"]`).waitFor();
          }
        };
        const deliverLast = async text => {
          const last = sends.at(-1);
          if (surface === "chat") {
            const id = `u-${events.length}`;
            events = [...events, chatEvent(id, "user", text)];
            await emit(chatSnapshot(events, { sent_as: { [id]: last.id } }));
          } else {
            const seq = nextSeq++;
            messages = [...messages, roomMessage(seq, text, {
              role: "user", sender_id: "operator", client_msg_id: last.client_msg_id,
            })];
            await emit({ ...roomBase, messages });
          }
        };
        const assertModalOutside = async step => {
          assert.equal(await isModal(), true, `${step}: still modal`);
          const outside = await page.evaluate(selector => {
            const list = document.querySelector(selector);
            const node = document.querySelector("dialog.member-menu[open]");
            return Boolean(list && node && !list.contains(node));
          }, listSelector);
          assert.equal(outside, true, `${step}: dialog stands outside the list`);
          assert.equal(await itemsClickable(), true, `${step}: all items are unobstructed`);
        };
        const sendFailed = async text => {
          await field.fill(text);
          await sendButton.click();
          await again.waitFor();
        };

        if (surface === "chat") {
          await emit(chatSnapshot(events));
          await page.waitForFunction(() => !document.querySelector("#message").disabled);
        } else {
          await emit({ ...roomBase, messages });
          await page.locator('.feed [data-seq="415"]').waitFor();
        }

        await sendFailed("Check the plan");

        // Snapshot refresh puts rows in anew: Escape still closes the menu and restores focus to the live button.
        await again.click();
        await menu.waitFor();
        await assertModalOutside("before refresh");
        await refresh("Reply one");
        await assertModalOutside("after snapshot refresh");
        await page.keyboard.press("Escape");
        await dialog.waitFor({ state: "detached" });
        assert.equal(await hasFocus(again), true, "Escape returns focus to the button");

        // Detaching and reinserting all rows (as replaceChildren does for kept rows): backdrop click still closes it.
        await again.click();
        await menu.waitFor();
        await page.evaluate(selector => {
          const list = document.querySelector(selector);
          list.replaceChildren(...list.childNodes);
        }, listSelector);
        await assertModalOutside("after replaceChildren");
        await dismissOutside();
        await dialog.waitFor({ state: "detached" });
        assert.equal(await hasFocus(again), true, "backdrop press returns focus to the button");

        // All three choices work after rows are put in anew.
        await again.click();
        await menu.waitFor();
        await refresh("Reply before Edit");
        await assertModalOutside("before Edit");
        await menu.getByRole("menuitem", { name: "Edit", exact: true }).click();
        await dialog.waitFor({ state: "detached" });
        await again.waitFor({ state: "detached" });
        assert.equal(await field.inputValue(), "Check the plan");
        assert.equal(await hasFocus(field), true, "Edit moves focus to the message box");

        await sendButton.click();
        await again.waitFor();
        const beforeResend = sends.length;
        await again.click();
        await menu.waitFor();
        await refresh("Reply before Send again");
        await assertModalOutside("before Send again");
        await menu.getByRole("menuitem", { name: "Send again", exact: true }).click();
        await dialog.waitFor({ state: "detached" });
        await until(() => sends.length === beforeResend + 1, "Send again sends another request");
        await again.waitFor();

        await again.click();
        await menu.waitFor();
        await refresh("Reply before Remove");
        await assertModalOutside("before Remove");
        await menu.getByRole("menuitem", { name: "Remove", exact: true }).click();
        await dialog.waitFor({ state: "detached" });
        await again.waitFor({ state: "detached" });
        assert.equal(await again.count(), 0, "Remove drops the failed row");

        // The menu still closes automatically when its message arrives and leaves the outbox.
        if (surface === "chat") setSendReply(() => ({ status: 503, json: { error: "unavailable" } }));
        await sendFailed("Arrives later");
        await again.click();
        await menu.waitFor();
        await deliverLast("Arrives later");
        await dialog.waitFor({ state: "detached" });
        assert.equal(await again.count(), 0, "arrived message leaves no failed button");
      });
    });
  }
}

// How each menu opens, and what its words stand in line with: the title, or the head of the member with the face.
const MENUS = [
  ["message menu in a chat", "chat", ".menu-why > strong", async ({ page, emit, again }) => {
    await emit(chatSnapshot([chatFirst]));
    await page.waitForFunction(() => !document.querySelector("#message").disabled);
    await page.locator("#message").fill("Check the plan");
    await page.locator("#send").click();
    await again.click();
  }],
  ["menu of a face in a room", "room", ".menu-body > .member", async ({ page, emit }) => {
    await emit(roomBase);
    await page.locator('.message[data-seq="414"] button.name').click();
  }],
];

for (const [name, surface, head, open] of MENUS) {
  for (const [label, size] of VIEWPORTS) {
    for (const colorScheme of ["light", "dark"]) {
      test(`${name} at ${label}, ${colorScheme}, has full rows and one highlight for the mouse and the keyboard`, async () => {
        await withPage(surface, { ...size, colorScheme }, async tools => {
          const { page, menu } = tools;
          await open(tools);
          await menu.waitFor();
          assert.equal(await page.evaluate(() => document.documentElement.dataset.scheme), colorScheme);
          const items = menu.locator("[role=menuitem]");
          const count = await items.count();
          assert.ok(count >= 3, `${count} entries`);

          const places = await menu.evaluate((node, selector) => {
            const wordsLeft = element => {
              const range = document.createRange();
              range.selectNodeContents(element);
              return range.getBoundingClientRect().left;
            };
            const title = node.querySelector(selector);
            return {
              left: node.getBoundingClientRect().left + node.clientLeft, width: node.clientWidth,
              title: title.matches(".member") ? title.getBoundingClientRect().left : wordsLeft(title),
              rows: [...node.querySelectorAll("[role=menuitem]")].map(item => {
                const { left, width } = item.getBoundingClientRect();
                return { left, width, words: wordsLeft(item) };
              }),
            };
          }, head);
          for (const row of places.rows) {
            for (const [key, expected] of [["left", places.left], ["width", places.width], ["words", places.title]]) {
              assert.ok(Math.abs(row[key] - expected) <= .6, `${key}: ${row[key]}, not ${expected}`);
            }
          }
          assert.ok(places.title - places.left >= 8, "there is room before the words");

          const styles = () => items.evaluateAll(nodes => nodes.map(node => {
            const { backgroundColor, boxShadow, outline, outlineStyle } = getComputedStyle(node);
            return { backgroundColor, boxShadow, outline, outlineStyle };
          }));
          const wanted = await menu.evaluate(node => {
            const probe = document.createElement("i");
            probe.style.cssText = "background-color: var(--current); box-shadow: inset 4px 0 var(--signal)";
            node.append(probe);
            const { backgroundColor, boxShadow } = getComputedStyle(probe);
            probe.remove();
            return { backgroundColor, boxShadow };
          });
          const only = async (index, step) => {
            const found = await styles();
            for (const [at, { backgroundColor, boxShadow, outlineStyle }] of found.entries()) {
              assert.deepEqual({ backgroundColor, boxShadow, outlineStyle }, at === index ? { ...wanted, outlineStyle: "none" }
                : { backgroundColor: "rgba(0, 0, 0, 0)", boxShadow: "none", outlineStyle: "none" }, `${step}: entry ${at}`);
            }
            return found[index];
          };
          const moveTo = async index => {
            const { x, y, width, height } = await items.nth(index).boundingBox();
            await page.mouse.move(x + width / 2, y + height / 2);
          };

          const opened = await only(0, "after opening");
          await moveTo(0);
          assert.deepEqual(await only(0, "under the mouse"), opened);
          await moveTo(1);
          await only(1, "the mouse on the second entry");
          // The mouse rests on the second entry while the keys move the highlight.
          await page.keyboard.press("ArrowDown");
          await only(2, "arrow down");
          await page.keyboard.press("ArrowUp");
          await page.keyboard.press("ArrowUp");
          await only(0, "arrow up twice");
          await items.nth(2).dispatchEvent("pointermove", { pointerType: "touch" });
          await only(0, "a touch on the third entry");

          await page.emulateMedia({ forcedColors: "active" });
          assert.notEqual((await styles())[0].outlineStyle, "none", "forced colors keep an outline");
        });
      });
    }
  }
}

for (const [label, size] of VIEWPORTS) {
  test(`member menu opened from a room message row at ${label} stays modal across room refreshes`, async () => {
    await withPage("room", size, async ({ page, emit, menu, dialog, isModal, itemsClickable, hasFocus }) => {
      await emit(roomBase);
      await page.locator('.feed [data-seq="415"]').waitFor();
      const opener = page.locator('.message[data-seq="414"] button.name');
      await opener.click();
      await menu.waitFor();
      assert.equal(await isModal(), true, "member menu starts modal");
      assert.equal(await page.evaluate(() => !document.querySelector(".feed").contains(
        document.querySelector("dialog.member-menu[open]"))), true, "member menu stands outside the feed");

      const messages = [...roomBase.messages, roomMessage(416, "New reply while member menu is open")];
      await emit({ ...roomBase, messages });
      await page.locator('.feed [data-seq="416"]').waitFor();
      assert.equal(await isModal(), true, "member menu stays modal after refresh");
      assert.equal(await itemsClickable(), true, "member menu items stay clickable");
      await menu.getByRole("menuitem", { name: "Mute", exact: true }).click();
      await menu.locator("[role=status]", { hasText: "Muted." }).waitFor();
      await page.keyboard.press("Escape");
      await dialog.waitFor({ state: "detached" });
      assert.equal(await hasFocus(opener), true, "Escape returns focus to the sender button");
    });
  });
}
