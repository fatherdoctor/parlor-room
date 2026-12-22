const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const web = path.join(__dirname, "../parlor_room/web");
const { css: pageCss, declarations } = require("./web_source.js");
const css = pageCss();
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");

test("keyboard resize fits the shell and keeps the latest message visible while typing", () => {
  assert.match(html, /<meta name="viewport"[^>]*interactive-widget=resizes-content/);
  assert.match(css, /\.workspace\s*\{[^}]*height:\s*var\(--visible-height,\s*100dvh\)[^}]*inset:\s*var\(--visible-top,\s*0px\)/);
  assert.match(css, /\.conversation\s*\{[^}]*grid-template-rows:\s*auto minmax\(0,\s*1fr\) auto/);

  const viewport = new EventTarget();
  Object.assign(viewport, { height: 844, offsetTop: 0, scale: 1 });
  const layout = new Map();
  const message = {};
  const document = { documentElement: { style: { setProperty: layout.set.bind(layout) } }, activeElement: message };
  const conversationHistory = { scrollTop: 120, scrollHeight: 2100 };
  vm.runInNewContext(
    declarations(["showField", "fitVisibleViewport"]) + "\nfitVisibleViewport();",
    { window: { visualViewport: viewport }, document, message, conversationHistory },
  );

  const resize = (height, offsetTop, scale = 1) => {
    Object.assign(viewport, { height, offsetTop, scale });
    viewport.dispatchEvent(new Event("resize"));
  };
  const shell = () => {
    const top = parseFloat(layout.get("--visible-top"));
    const height = parseFloat(layout.get("--visible-height"));
    return { top, height, bottom: top + height };
  };

  assert.deepEqual(shell(), { top: 0, height: 844, bottom: 844 });
  resize(500, 24);
  assert.deepEqual(shell(), { top: 24, height: 500, bottom: 524 });
  assert.equal(conversationHistory.scrollTop, conversationHistory.scrollHeight);

  conversationHistory.scrollTop = 300;
  viewport.offsetTop = 36;
  viewport.dispatchEvent(new Event("scroll"));
  assert.deepEqual(shell(), { top: 36, height: 500, bottom: 536 });
  assert.equal(conversationHistory.scrollTop, 300);

  // Twice as large: the same page, and half of it in sight.
  resize(250, 50, 2);
  assert.deepEqual(shell(), { top: 36, height: 500, bottom: 536 });
  // The keyboard goes away and comes back while the page is zoomed.
  resize(422, 50, 2);
  assert.deepEqual(shell(), { top: 36, height: 844, bottom: 880 });
  resize(250, 50, 2);
  assert.deepEqual(shell(), { top: 36, height: 500, bottom: 536 });
  assert.equal(conversationHistory.scrollTop, conversationHistory.scrollHeight);
  conversationHistory.scrollTop = 300;
  assert.equal(conversationHistory.scrollTop, 300);
  resize(844, 0);
  assert.deepEqual(shell(), { top: 0, height: 844, bottom: 844 });

  document.activeElement = conversationHistory;
  resize(650, 0);
  assert.equal(conversationHistory.scrollTop, 300);
});

// --- The edges of the page, computed from the stylesheets. tests/test_room_menu.js measures the same in a browser. ---

const read = name => fs.readFileSync(path.join(web, name), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");

// The bodies of the rules with exactly this selector, in the order of the file.
function bodies(name, selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return Array.from(read(name).matchAll(new RegExp(`(?:^|\\n)[ ]*${escaped} \\{([^}]*)\\}`, "g")), ([, body]) =>
    Object.fromEntries(body.split(";").filter(line => line.trim()).map(line => {
      const colon = line.indexOf(":");
      return [line.slice(0, colon).trim(), line.slice(colon + 1).trim()];
    })));
}

// The parts of a shorthand. A space inside brackets parts nothing.
function parts(value) {
  let depth = 0;
  const list = [""];
  for (const character of value) {
    depth += (character === "(") - (character === ")");
    if (!depth && /\s/.test(character)) list.push("");
    else list[list.length - 1] += character;
  }
  return list.filter(Boolean);
}

// A page as { px }, which gives a length in pixels at the standard text size.
function pageOf({ full = false, installed = full, width = 390, safe = {} } = {}) {
  const [base, corners, above] = bodies("shell/layout.css", ":root");
  const bar = bodies("shell/app.css", ":root").find(body => "--bar-height" in body);
  const names = { ...bar, ...base, ...installed && corners, ...full && above, ...bodies("room-feed/room-feed.css", ".conversation")[0] };
  const px = value => {
    let text = value;
    while (text.includes("var(")) {
      text = text.replace(/var\((--[a-z-]+)\)/g, (_, name) => {
        assert.ok(name in names, `${name} is not set`);
        return `(${names[name]})`;
      });
    }
    text = text.replace(/env\(safe-area-inset-([a-z]+), 0px\)/g, (_, side) => `${safe[side] ?? 0}px`)
      .replace(/(\d*\.?\d+)(px|rem|vw)\b/g, (_, count, unit) => String(count * { px: 1, rem: 16, vw: width / 100 }[unit]));
    const result = vm.runInNewContext(text, { max: Math.max, min: Math.min, calc: sum => sum,
      clamp: (low, middle, high) => Math.max(low, Math.min(middle, high)) });
    return Math.round(result * 100) / 100;
  };
  return { px };
}

const BUTTON = 44;

// The space of the controls of a one-to-one chat from the edges, without the safe areas that the page itself keeps free.
function chatEdges(options = {}) {
  const { px } = pageOf(options);
  const [topbar] = bodies("sessions/sessions.css", ".topbar");
  const [top, side, bottom] = parts(topbar.padding).map(px);
  const [narrow, wide] = bodies("shell/layout.css", ".conversation-footer");
  const [typing] = bodies("shell/layout.css", ".conversation-footer:has(#message:focus)");
  const [column] = bodies("messages/messages.css", ".events, .conversation-footer");
  return {
    top: Math.round((top + (px(topbar["min-height"]) - top - bottom - BUTTON) / 2) * 100) / 100,
    // The icon counts at the side, not the space for the finger around it.
    side: Math.round((side + px(".7rem")) * 100) / 100,
    boxSide: px(column["padding-inline"]),
    below: px(((options.width ?? 390) <= 704 ? narrow : wide)["padding-bottom"]),
    typing: px(typing["padding-bottom"]),
  };
}

const drawerEdges = options => parts(bodies("shell/layout.css", ".drawer-panel")[0].padding).map(pageOf(options).px);

test("a tab keeps the edges that it had", () => {
  assert.deepEqual(chatEdges(), { top: 4, side: 12, boxSide: 12, below: 0, typing: 0 });
  assert.deepEqual(chatEdges({ width: 1280 }), { top: 4, side: 12, boxSide: 12, below: 13.6, typing: 0 });
  assert.deepEqual(drawerEdges(), [12, 12, 12, 12]);
});

test("in full screen a one-to-one chat and the drawer keep clear of the round corners", () => {
  assert.deepEqual(chatEdges({ full: true }), { top: 20, side: 20, boxSide: 20, below: 18, typing: 18 });
  assert.deepEqual(drawerEdges({ full: true }), [18, 20, 18, 20]);
  const installed = chatEdges({ installed: true });
  assert.deepEqual([installed.top, installed.side], [4, 20], "an installed page starts below the status bar");
  // The larger one of the least space and the safe area counts, never both together.
  const { below, top } = chatEdges({ full: true, safe: { bottom: 34, top: 47 } });
  assert.deepEqual([below, top], [34, 4]);
  assert.equal(chatEdges({ full: true, safe: { left: 44 } }).side, 20, "the other side has corners too");
  assert.equal(pageOf({ full: true, safe: { left: 44, right: 44 } }).px("var(--corner-side)"), 0);
});

test("the safe areas stay free at every width, in a tab too", () => {
  const safe = { top: 0, right: 44, bottom: 34, left: 44 };
  for (const full of [false, true]) {
    for (const width of [390, 667, 844]) assert.equal(chatEdges({ full, width, safe }).below, 34, `${width} px`);
    const [, , bottom, left] = drawerEdges({ full, safe });
    assert.deepEqual([bottom, left], [34, 44]);
  }
  assert.equal(drawerEdges({ safe: { top: 47 } })[0], 47);
});

test("a room takes the space for the corners from the same place", () => {
  const [base] = bodies("room-feed/room-feed.css", ".conversation");
  const spaces = full => ["--room-side", "--room-top", "--room-gap"].map(name => pageOf({ full }).px(base[name]));
  assert.deepEqual(spaces(false), [12, 0, 8]);
  assert.deepEqual(spaces(true), [20, 16, 20]);
  assert.equal(bodies("room-feed/room-feed.css", ".conversation").at(-1)["--room-bottom"], "var(--corner-bottom)");
});
