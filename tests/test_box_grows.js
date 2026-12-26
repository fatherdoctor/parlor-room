// The height of the message box where the browser has no `field-sizing: content`: composer/box.js measures it. This runs
// the real box on the stand-in objects of tests/test_device_prefs.js, which have no layout, so the height of a text is
// worked out here. tests/test_box_grows_browser.js has the real layout and the largest height.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { test } = require("node:test");

const { web } = require("./web_source.js");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");

const LINE = 24;
const PAD = 20;
const high = lines => `${lines * LINE + PAD}px`;

// `columns` is the width of the field in characters.
function heightOf({ value, columns = 8 }) {
  const lines = value.split("\n").map(line => Math.max(1, Math.ceil(line.length / columns)));
  return lines.reduce((sum, count) => sum + count, 0) * LINE + PAD;
}

// One page with a session's box. `supported` is what the browser says about the property.
async function openBox(supported) {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-room-box-"));
  fs.writeFileSync(path.join(folder, "package.json"), '{"type": "module"}');
  for (const name of ["composer", "core", "lib", "vendor"]) {
    fs.cpSync(path.join(web, name), path.join(folder, name), { recursive: true });
  }
  const load = name => import(pathToFileURL(path.join(folder, name)).href);

  const doc = fakeDocument([]);
  const create = doc.createElement;
  doc.createElement = tag => {
    const node = create(tag);
    if (tag === "textarea") {
      Object.defineProperty(node, "scrollHeight", { get: () => heightOf(node) });
      node.oninput = null; // Preact writes the name of an event in lower case only when the element has this property.
    }
    return node;
  };
  const watchers = [];
  Object.assign(globalThis, {
    document: doc, localStorage: memoryStorage(),
    window: Object.assign(new FakeNode("window"), {
      matchMedia: () => Object.assign(new FakeNode("media"), { matches: false }),
    }),
    CSS: { supports: (property, value) => property === "field-sizing" && value === "content" ? supported : true },
    ResizeObserver: class {
      constructor(callback) { watchers.push(callback); }
      observe() {}
      disconnect() {}
    },
  });
  globalThis.requestAnimationFrame ??= callback => setTimeout(callback, 0);
  globalThis.cancelAnimationFrame ??= clearTimeout;

  const { html, render } = await load("vendor/preact-htm.js");
  const { ComposerBox } = await load("composer/box.js");
  fs.rmSync(folder, { recursive: true, force: true });

  const host = new FakeNode("div");
  doc.body.append(host);
  // As ui-composer.js does it: each edit draws the box again with the text of the field.
  const draw = text => render(html`<${ComposerBox} viewId="demo" kind="session" onSubmit=${() => {}}
    controls=${{ text, onInput: draw }} />`, host);
  draw("");
  await settle();
  const [field] = host.all(node => node.localName === "textarea");
  return {
    height: () => field.style.height ?? "",
    type(text) {
      field.value = text;
      field.fire("input");
    },
    setFromOutside(text) {
      field.value = text;
      draw(text);
    },
    async narrow() {
      field.columns = 4;
      for (const callback of watchers) callback();
      await settle();
    },
  };
}

for (const supported of [false, true]) {
  test(`the script ${supported ? "sets no height where the browser has the property" : "sets the height of the text"}`, async () => {
    const box = await openBox(supported);
    for (const [name, act, lines] of [
      ["empty", () => {}, 1],
      ["two lines", () => box.type("Hi\nthere"), 2],
      ["ten lines", () => box.type(Array(10).fill("a").join("\n")), 10],
      ["shorter again", () => box.type("Hi"), 1],
      ["a text from outside the field", () => box.setFromOutside("Hi\nthere\nyou"), 3],
      ["one full line", () => box.type("Hi there"), 1],
      ["the same text in a narrower field", () => box.narrow(), 2],
    ]) {
      await act();
      assert.equal(box.height(), supported ? "" : high(lines), name);
    }
  });
}
