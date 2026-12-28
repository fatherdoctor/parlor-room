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
