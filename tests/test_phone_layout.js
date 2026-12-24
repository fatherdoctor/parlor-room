const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { web, assets, serveApp } = require("./web_source.js");
const fixture = require("./fixtures/room_snapshot.json");

const short = "(pointer: coarse) and (max-height: 30rem) and (max-width: 60rem)";
const phone = "(max-width: 44rem), " + short;
const desktop = `not ((max-width: 44rem) or (${short}))`;
const roomPhone = "(max-width: 49.99rem), " + short;
const roomDesktop = `(min-width: 50rem) and (not (${short}))`;

test("styles and scripts share the phone boundary", () => {
  const defined = [];
  for (const { name } of assets) {
    if (!/\.(css|js)$/.test(name)) continue;
    const source = fs.readFileSync(path.join(web, name), "utf8").replace(/\s+/g, " ");
    const boundary = /(?:min|max)-width\s*:\s*(?:(?:44|44\.0625|49\.99|50|60)rem|(?:704|705|799|800|960)px)/;
    if (name.endsWith(".css")) {
      for (const [, query] of source.matchAll(/@media\s+([^{}]+)\{/g)) {
        if (boundary.test(query)) {
          assert.ok([phone, desktop, roomPhone, roomDesktop,
            short + " and (min-width: 560px) and (orientation: landscape)"].includes(query.trim()), name + query);
        }
      }
    } else {
      for (const [, query] of source.matchAll(/["'`]([^"'`]*(?:min|max)-width[^"'`]*)["'`]/g)) {
        if (!boundary.test(query)) continue;
        if (name === "room-feed/index.js" && query === "(max-width: 49.99rem)") continue;
        assert.equal(name, "shell/phone.js");
        defined.push(query);
      }
    }
  }
  assert.deepEqual(defined, [phone]);
});

const views = [
  // width, height, touch, phone, roomSide, height with keyboard
  [412, 915, true, true, false], [915, 412, true, true, false], [780, 360, true, true, false], [780, 360, true, true, false, 200],
  [360, 340, true, true, false], // upright, with the keyboard: wider than high, and still not sideways
  [768, 1024, true, false, false], [768, 700, false, false, false], // 705 to 799 px: rail visible, room keeps faces in the head
  [1280, 800, false, false, true], [1024, 768, false, false, true], [1180, 820, true, false, true], [1180, 420, true, false, true],
];

async function open(page, room, keyboardHeight) {
  const roomInfo = { ...fixture.room, kind: "shared" };
  const session = room ? { ...roomInfo, kind: "room", room_kind: roomInfo.kind }
    : { id: "rivet", label: "Rivet", provider: "codex", send: true, context: { model: "Example" } };
  const members = ["Rivet", "Moss", "Kite", "Scout", "Juniper"].map(label => {
    const id = label.toLowerCase();
    return { ...fixture.members[1], id, label, handle: id, handles: [id] };
  });
  const messages = Array.from({ length: 48 }, (_, index) => ({
    id: String(index + 1).padStart(32, "0"), seq: index + 1, kind: "message", role: "assistant",
    text: "A line that wraps when the phone is upright. ".repeat(3) + index,
    timestamp: 1797724800 + index, sender_id: members[0].id, mentions: [],
  }));
  const snapshot = room ? { ...fixture, room: roomInfo, members, earlier: null, images: {}, messages }
    : { status: "Ready", generation: "demo", send: true, pictures: true, events: messages, pending: [] };
  await page.addInitScript(height => {
    window.EventSource = class extends EventTarget {
      constructor() { super(); window.stream = this; }
      close() {}
    };
    if (height) {
      // Some browsers resize only the visual viewport when the keyboard opens.
      const viewport = Object.assign(new EventTarget(), { height: window.innerHeight, offsetTop: 0, scale: 1 });
      Object.defineProperty(window, "visualViewport", { value: viewport });
      window.showKeyboard = () => {
        viewport.height = height;
        viewport.dispatchEvent(new Event("resize"));
      };
    }
  }, keyboardHeight);
  await page.route("**/*", route => {
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") return route.fulfill({ json: { sessions: [session] } });
    if (file === "/api/room/summary") return route.fulfill({ json: {
      room_generation: fixture.room_generation, last_seq: messages.length, member_count: members.length,
    } });
    return serveApp(route, file);
  });
  await page.goto("http://localhost/#s=" + session.id);
  await page.waitForFunction(() => window.stream && document.documentElement.dataset.look);
  await page.evaluate(data => window.stream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(data) })), snapshot);
  await page.locator(".message .copy:visible").first().waitFor();
}

async function check(page, room, mobile, roomSide, keyboardHeight) {
  const { width, height: layoutHeight } = page.viewportSize();
  const height = keyboardHeight ?? layoutHeight;
  assert.equal(await page.locator(".rail").isVisible(), !mobile);
  assert.equal(await page.locator("#open-sessions").getAttribute("aria-controls"), mobile ? "session-drawer" : "session-rail");
  if (room) {
    assert.equal(await page.locator(".room-side").isVisible(), roomSide);
    assert.equal(await page.locator(".face-row").isVisible(), !roomSide);
    assert.equal(await page.locator("#app-menu button", { hasText: /^Members$/ }).count(), roomSide ? 0 : 1);
    if (!roomSide) assert.equal(await page.locator(".face-row > *").count(), 4);
    assert.equal(await page.locator(".room-kind .brief").isVisible(), !roomSide);
    assert.equal(await page.locator(".room-kind .short").isVisible(), roomSide);
  } else {
    assert.equal(await page.locator(".composer-context").isVisible(), !mobile);
    assert.equal(await page.locator("#open-details").textContent(), mobile ? "Chat details" : "Connection details");
  }
  const box = page.locator(".composer:visible");
  const field = box.locator("textarea");
  await field.fill("A draft");
  const history = page.locator(room ? ".feed" : ".history");
  if (keyboardHeight) {
    await history.evaluate(node => { node.scrollTop = node.scrollHeight; });
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
    await page.evaluate(() => window.showKeyboard());
    assert.equal(await page.evaluate(() => window.innerHeight), layoutHeight);
    await page.waitForFunction(selector => {
      const node = document.querySelector(selector);
      return document.querySelector(".workspace").clientHeight === window.visualViewport.height
        && node.scrollHeight - node.scrollTop - node.clientHeight <= 1;
    }, room ? ".feed" : ".history");
  }
  const panel = await box.boundingBox();
  const text = await field.boundingBox();
  const send = await box.locator(".send-button:visible").boundingBox();
  assert.ok(panel.y + panel.height <= height && panel.x >= 0 && panel.x + panel.width <= width);
  if (mobile && (height > width || width < 560)) assert.ok(text.y + text.height <= send.y);
  else assert.ok(text.x + text.width <= send.x && Math.abs(text.y - send.y) < 1);
  const area = await history.boundingBox();
  const head = await page.locator(room ? ".room-head" : ".topbar").boundingBox();
  assert.ok(head.y >= 0 && head.y + head.height <= area.y + 1 && area.height >= 24 && area.y + area.height <= panel.y + 1);
  if (mobile) assert.ok((await history.locator(".message .copy").last().boundingBox()).width >= .8 * width);

  const controls = await page.locator(".topbar button:visible, .topbar h1:visible, .room-title:visible, " +
    ".face-row button:visible, .composer textarea:visible, .composer button:visible").evaluateAll(nodes =>
    nodes.map(node => node.getBoundingClientRect().toJSON()));
  for (const [i, rect] of controls.entries()) {
    assert.ok(rect.left >= 0 && rect.top >= 0 && rect.right <= width && rect.bottom <= height, JSON.stringify(rect));
    for (const other of controls.slice(i + 1)) {
      assert.ok(rect.bottom <= other.top || other.bottom <= rect.top || rect.right <= other.left || other.right <= rect.left,
        JSON.stringify([rect, other]));
    }
  }
}

async function rotate(page, room) {
  const history = page.locator(room ? ".feed" : ".history");
  const settle = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
  if (!room) {
    await page.locator("#message").evaluate(async field => {
      const blob = await new Promise(done => document.createElement("canvas").toBlob(done));
      const data = new DataTransfer();
      data.items.add(new File([blob], "picture.png", { type: blob.type }));
      field.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
    });
    await page.locator(".composer-pictures canvas").waitFor();
  }
  await history.evaluate(node => { node.scrollTop = 600; });
  await settle();
  const before = page.url();
  const row = await history.evaluate(node => {
    const top = node.getBoundingClientRect().top;
    return [...node.querySelectorAll(".message")].findIndex(item => item.getBoundingClientRect().bottom > top);
  });
  assert.ok(row >= 0);
  const position = () => history.evaluate(node => node.scrollTop);
  const top = await position();
  assert.ok(top > 0);
  const dialog = page.locator(room ? ".room-dialog[open]" : "#session-drawer[open]");
  if (room) await page.locator(".room-kind").click();
  else await page.locator("#open-sessions").click();
  for (const viewport of [{ width: 915, height: 412 }, { width: 412, height: 915 }]) {
    await page.setViewportSize(viewport);
    await settle();
    assert.equal(page.url(), before);
    const area = await history.boundingBox();
    const kept = await history.locator(".message").nth(row).boundingBox();
    assert.ok(kept.y + kept.height > area.y && kept.y < area.y + area.height);
    assert.equal(await page.locator(".composer:visible textarea").inputValue(), "A draft");
    if (!room) assert.equal(await page.locator(".composer-pictures canvas").count(), 1);
    assert.ok(await dialog.isVisible());
  }
  await dialog.locator(room ? ".dialog-head button" : ".drawer-header button").click();
  assert.ok(Math.abs(await position() - top) <= 1);
}

test("chat and room layout across phone, tablet and mouse screens", async () => {
  const { chromium } = require("playwright");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const [width, height, touch, mobile, roomSide, keyboardHeight] of views) {
      for (const room of [false, true]) {
        const page = await browser.newPage({ viewport: { width, height }, isMobile: touch, hasTouch: touch });
        try {
          await open(page, room, keyboardHeight);
          await check(page, room, mobile, roomSide, keyboardHeight);
          if (width === 412) await rotate(page, room);
        } catch (error) {
          error.message = `${width}x${keyboardHeight ?? height} ${room ? "room" : "chat"}: ${error.message}`;
          throw error;
        } finally {
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
  }
});
