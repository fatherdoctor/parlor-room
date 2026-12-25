// Browser-free: reads the composer rules from the page's stylesheets and works out the sizes they give.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const web = path.join(__dirname, "../parlor_room/web");
const css = require("./web_source.js").css();
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");

function rule(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = css.match(new RegExp(`(?:^|\\n)${escaped}\\s*\\{([^}]*)\\}`));
  assert.ok(match, `no rule for ${selector}`);
  return Object.fromEntries(match[1].split(";").map(part => part.trim()).filter(Boolean).map(part => {
    const colon = part.indexOf(":");
    return [part.slice(0, colon).trim(), part.slice(colon + 1).trim()];
  }));
}

const tap = css.match(/--tap: ([^;]+);/)[1];
const box = rule(".composer");
const field = rule(".composer textarea");
const actions = rule(".composer-actions");
const button = rule(".composer .icon-button");

// The sizes the rules give at one root font size, in px. The formulas are asserted as written below.
function sizes(rootPx) {
  const rem = value => parseFloat(value) * rootPx;
  assert.equal(box["--composer-control"], "var(--tap)");
  const [, controlRem, floorPx] = tap.match(/^max\(([\d.]+)rem,\s*(\d+)px\)$/);
  const control = Math.max(rem(controlRem), Number(floorPx));
  const line = rem(box["--composer-line"]);
  const maxLines = Number(box["--composer-max-lines"]);
  const padding = (control - line) / 2;
  const min = control;
  const max = control + (maxLines - 1) * line;
  const height = lines => Math.min(Math.max(lines * line + 2 * padding, min), max);
  return { control, line, maxLines, padding, height, max };
}

test("the box starts at one line, grows with the text and stops at the cap", () => {
  assert.equal(field["field-sizing"], "content");
  assert.equal(field["line-height"], "var(--composer-line)");
  assert.equal(field["padding-block"], "calc((var(--composer-control) - var(--composer-line)) / 2)");
  assert.equal(field["min-height"], "var(--composer-control)");
  assert.equal(field["max-height"], "calc(var(--composer-control) + (var(--composer-max-lines) - 1) * var(--composer-line))");
  assert.match(html, /<textarea id="message"[^>]*rows="1"/);

  const standard = sizes(16);
  assert.equal(standard.height(1), 44);
  assert.equal(standard.height(2), 68);
  assert.equal(standard.height(standard.maxLines), 140);
  assert.equal(standard.height(standard.maxLines + 4), 140);
  assert.ok(standard.max < 16 * 9, "the cap stays under the old 9rem limit");
  // Past the cap the text scrolls inside the box, and the scroll stays in the box.
  assert.equal(field["overscroll-behavior"], "contain");

  const small = sizes(14);
  assert.equal(small.height(1), 44);
  assert.equal(small.height(2), 65);
});

test("the controls sit inline at the right, centered on the last line", () => {
  assert.equal(box.display, "grid");
  assert.equal(box["grid-template-columns"], "minmax(0, 1fr) auto");
  assert.equal(box["align-items"], "end");
  assert.equal(actions["min-height"], "var(--composer-control)");
  assert.equal(actions["align-items"], "center");
  // The label is out of the flow, so the form has exactly two grid items: the text and the controls.
  const form = html.match(/<form id="composer"[\s\S]*?<\/form>/)[0];
  assert.match(form, /<label class="visually-hidden"[^>]*>[^<]*<\/label>\s*<textarea id="message"[^>]*><\/textarea>\s*<div class="composer-actions">[\s\S]*id="send"[\s\S]*<\/div>\s*<\/form>/);
  assert.equal(rule(".visually-hidden").position, "absolute");

  for (const root of [14, 16, 20, 24]) {
    const { control, line, padding, height } = sizes(root);
    for (const lines of [1, 2, 5]) {
      // Both items end at the bottom edge of the box.
      const bottom = height(lines);
      const lastLineCenter = bottom - padding - line / 2;
      const buttonCenter = bottom - control / 2;
      assert.equal(lastLineCenter, buttonCenter, `root ${root}px, ${lines} lines`);
    }
  }
});

test("on a phone the text has the only column, so the controls go below it", () => {
  const phone = css.match(/@media \(max-width: 44rem\) \{\n  \.composer \{([^}]*)\}/);
  assert.ok(phone, "composer.css has a phone rule for the box");
  assert.equal(phone[1].trim(), "grid-template-columns: minmax(0, 1fr);");
});

test("the text takes the size of a message, and a touch screen keeps 16 px against the zoom", () => {
  const text = rule("textarea");
  assert.equal(text["font-size"], ".875rem");
  // The floor is for a pointer, never for the width of the window, so a small window on a computer stays at .875rem.
  const coarse = css.match(/@media \(pointer: coarse\) \{\n  textarea \{([^}]*)\}/);
  assert.ok(coarse, "composer.css has a touch rule for the text");
  assert.equal(coarse[1].trim(), "font-size: max(1.06rem, 16px);");
});

test("the tap area stays at least 44 px and the box padding is about half", () => {
  assert.equal(button["inline-size"], "var(--composer-control)");
  assert.equal(button["block-size"], "var(--composer-control)");
  for (const root of [14, 16, 20, 24]) assert.ok(sizes(root).control >= 44, `root ${root}px`);
  assert.equal(box.padding, ".25rem .3rem");
  assert.equal(box.gap, ".25rem");
});
