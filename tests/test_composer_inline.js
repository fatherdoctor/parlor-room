// Browser-free: reads the text size of the composer from the page's stylesheets.
const assert = require("node:assert/strict");
const { test } = require("node:test");

const css = require("./web_source.js").css();

function rule(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = css.match(new RegExp(`(?:^|\\n)${escaped}\\s*\\{([^}]*)\\}`));
  assert.ok(match, `no rule for ${selector}`);
  return Object.fromEntries(match[1].split(";").map(part => part.trim()).filter(Boolean).map(part => {
    const colon = part.indexOf(":");
    return [part.slice(0, colon).trim(), part.slice(colon + 1).trim()];
  }));
}

test("the text takes the size of a message, and a touch screen keeps 16 px against the zoom", () => {
  const text = rule("textarea");
  assert.equal(text["font-size"], ".875rem");
  // The floor is for any coarse pointer, also with a trackpad attached, and never for the width of the window.
  const coarse = css.match(/@media \(any-pointer: coarse\) \{\n  textarea \{([^}]*)\}/);
  assert.ok(coarse, "composer.css has a touch rule for the text");
  assert.equal(coarse[1].trim(), "font-size: max(1.06rem, 16px);");
});
