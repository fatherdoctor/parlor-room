// Browser-free: reads the text size of the composer from the page's stylesheets.
const assert = require("node:assert/strict");
const { test } = require("node:test");

const css = require("./web_source.js").css();

function declarations(body) {
  return Object.fromEntries(body.split(";").map(part => part.trim()).filter(Boolean).map(part => {
    const colon = part.indexOf(":");
    return [part.slice(0, colon).trim(), part.slice(colon + 1).trim()];
  }));
}

function rule(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = css.match(new RegExp(`(?:^|\\n)${escaped}\\s*\\{([^}]*)\\}`));
  assert.ok(match, `no rule for ${selector}`);
  return declarations(match[1]);
}

// Every block of any stylesheet whose selector names the box, also one that sits inside a media rule.
function boxRules() {
  const found = [];
  for (const [, selector, body] of css.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
    const names = selector.split(",").map(part => part.trim().split(/\s+/).pop());
    if (names.includes("textarea")) found.push(declarations(body));
  }
  return found;
}

test("the box has the size of a message, and no rule gives it another size on any screen", () => {
  // The size of the reply and the size of the typed text, at each of the four text sizes, in a chat and in a room.
  const message = rule(".message .copy")["font-size"];
  assert.equal(message, ".875rem");
  assert.equal(rule("textarea")["font-size"], ".875rem");
  const sizes = boxRules().map(found => found["font-size"]).filter(size => size !== undefined);
  assert.ok(sizes.length, "no stylesheet sets the size of the box");
  assert.deepEqual([...new Set(sizes)], [".875rem"]);

  // The line, the tap height and the growth of the box stay as they were.
  const box = rule(".composer textarea");
  assert.equal(box["line-height"], "var(--composer-line)");
  assert.equal(rule(".composer")["--composer-line"], "1.5rem");
  assert.equal(box["min-height"], "var(--composer-control)");
  assert.equal(rule(".composer")["--composer-control"], "var(--tap)");
  // Where --tap stands: a finger gets 44 px, also at the small text size (shell/app.css).
  assert.match(css, /--tap: max\(2\.75rem, 44px\);/);
  // The box starts at one line and grows to five.
  assert.equal(box["field-sizing"], "content");
  assert.equal(box["max-height"], "calc(var(--composer-control) + (var(--composer-max-lines) - 1) * var(--composer-line))");
  assert.equal(rule(".composer")["--composer-max-lines"], "5");
});
