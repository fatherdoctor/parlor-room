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

// What each device says in its `userAgent`, how many touch points it has, and whether the page stays still on focus.
const devices = [
  ["an iPhone", "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    + "Version/17.2 Mobile/15E148 Safari/604.1", 5, true],
  // An iPad of today says "Macintosh"; more than one touch point says it has a finger.
  ["an iPad that names itself a Mac", "Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    + "Version/17.2 Safari/605.1.15", 5, true],
  // Android would lose its two-finger zoom, so its tag stays as it is.
  ["an Android phone", "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 "
    + "Mobile Safari/537.36", 5, false],
  // One touch point is a mouse or a trackpad, not a finger, so the count has to be more than one.
  ["a Mac with one touch point", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    + "Version/17.2 Safari/605.1.15", 1, false],
  ["a Mac", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    + "Version/17.2 Safari/605.1.15", 0, false],
];

test("an iPhone or an iPad leaves the page as it is on the focus, and every other device keeps its tag", () => {
  // The tag of the page itself (index.html), as the function finds it.
  const tag = html.match(/<meta name="viewport" content="([^"]+)">/)[1];
  const rest = tag.split(",").map(part => part.trim());
  assert.ok(rest.includes("viewport-fit=cover"), "the page reaches under a notch");
  assert.ok(rest.includes("interactive-widget=resizes-content"), "the keyboard resizes the content");
  const script = declarations(["stopZoomOnFocus"]);
  for (const [name, userAgent, maxTouchPoints, held] of devices) {
    const meta = {
      content: tag,
      getAttribute: attribute => attribute === "content" ? meta.content : null,
      setAttribute: (attribute, value) => { meta.content = value; },
    };
    const context = {
      navigator: { userAgent, maxTouchPoints },
      document: { querySelector: selector => selector === 'meta[name="viewport"]' ? meta : null },
    };
    // Twice, so the second call has nothing to add.
    vm.runInNewContext(`${script}\nstopZoomOnFocus(); stopZoomOnFocus();`, context);
    const parts = meta.content.split(",").map(part => part.trim());
    // Once, and not twice: the count sees a duplicate that `includes` would hide.
    assert.equal(parts.filter(part => part.startsWith("maximum-scale")).length, held ? 1 : 0, name);
    // Everything else in the tag stays, in its place.
    assert.deepEqual(parts.filter(part => !part.startsWith("maximum-scale")), rest, name);
  }
  // A page with no viewport tag has nothing to change, and the call does not throw.
  const bare = {
    navigator: { userAgent: devices[0][1], maxTouchPoints: devices[0][2] },
    document: { querySelector: () => null },
  };
  vm.runInNewContext(`${script}\nstopZoomOnFocus();`, bare);
  // The page starts it: settings/index.js takes the name from ui-settings.js and calls it beside the rest of the fit.
  // Without the name in the import the module fails to load, or the call finds no such name and the settings never
  // start, so both lines are read from the file itself (`moduleScript` and `appSource` take the import lines out).
  const start = fs.readFileSync(path.join(web, "settings/index.js"), "utf8");
  assert.match(start, /^import \{[^}]*\bstopZoomOnFocus\b[^}]*\} from "\.\/ui-settings\.js";$/m);
  assert.match(start, /^  fitVisibleViewport\(\);\n  stopZoomOnFocus\(\);$/m);
});
