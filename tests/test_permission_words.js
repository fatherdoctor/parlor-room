// The words under one choice of permissions in the small list of a wide page (menu/setting-list.js): what the
// permission means and what a change to it may mean, each as its own sentence. No browser: the page files are loaded
// as tests/test_sign_out.js loads them, with a stand-in document, and the two functions are called with made-up
// choices. The whole page is in tests/test_session_details.js.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

const load = name => import(pathToFileURL(path.join(web, name)).href);

test("a row of the list keeps its two sentences apart, and each warning is the page's own", async t => {
  const before = globalThis.document;
  globalThis.document = fakeDocument([]);
  t.after(() => { globalThis.document = before; });
  const live = await load("menu/live-settings.js");
  const { choiceWords } = await load("menu/setting-list.js");

  // One table. Each row: what the case is called, the choice of the offer, the permission of now, the sentence about
  // the change, and the whole line of the row. "own" stands for a permission of the user's own configuration, whose
  // order beside the built-in ones the page does not know.
  const cases = [
    ["a wider choice between two built-in permissions",
      { id: ":danger-full-access", about: "Runs tools without asking", wider: true }, ":workspace",
      "Wider than now.", "Runs tools without asking. Wider than now."],
    ["a wider choice whose order is unknown",
      { id: ":danger-full-access", about: "Runs tools without asking", wider: true }, "own",
      "May give broader access.", "Runs tools without asking. May give broader access."],
    ["a built-in choice whose present permission is unknown",
      { id: ":read-only", about: "Asks before each change of a file", wider: true }, live.NOT_KNOWN,
      "May give broader access: the present permissions are not known.",
      "Asks before each change of a file. May give broader access: the present permissions are not known."],
    ["a narrower choice",
      { id: ":read-only", about: "Asks before each change of a file", wider: false }, ":danger-full-access",
      "", "Asks before each change of a file."],
    ["a description that already ends with a period",
      { id: ":workspace", about: "Edits files.", wider: true }, ":read-only",
      "Wider than now.", "Edits files. Wider than now."],
    ["no description from the chat",
      { id: ":workspace", about: null, wider: true }, "own",
      "May give broader access.", "May give broader access."],
    ["nothing to say about the choice",
      { id: ":workspace", about: null, wider: false }, ":read-only", "", ""],
  ];

  for (const [why, choice, raw, warning, row] of cases) {
    assert.equal(live.widerWords(choice, { raw }), warning, why);
    assert.equal(choiceWords(choice, { raw }), row, why);
  }

  // A sentence of the page holds at most 12 words, wherever it shows.
  for (const [why, , , , row] of cases) {
    for (const sentence of row.split(". ").filter(Boolean)) {
      assert.ok(sentence.split(/\s+/).length <= 12, `${why}: ${sentence}`);
    }
  }
});

test("the list of a wide page puts the two sentences under the choices that have them", async t => {
  const doc = fakeDocument([["div", "composer-context"], ["div", "host"]]);
  const host = doc.getElementById("host");
  const held = {
    document: globalThis.document, window: globalThis.window, matchMedia: globalThis.matchMedia,
    requestAnimationFrame: globalThis.requestAnimationFrame, cancelAnimationFrame: globalThis.cancelAnimationFrame,
  };
  // The list is a modal dialog above its label, so it reads the page around it and Preact waits for a frame.
  Object.assign(globalThis, {
    document: doc, window: { addEventListener() {}, removeEventListener() {} },
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
    requestAnimationFrame: callback => setTimeout(callback, 0), cancelAnimationFrame: clearTimeout,
  });
  t.after(() => Object.assign(globalThis, held));
  doc.activeElement = doc.body;
  FakeNode.prototype.close = function () { this.open = false; };
  // Only the two shapes the list asks for, "[role=menuitemradio]" and "[aria-checked="true"]"; anything else finds
  // nothing, and the list then stays where it is.
  FakeNode.prototype.querySelectorAll = function (selector) {
    const found = selector.match(/^\[([\w-]+)(?:="([^"]*)")?\]$/);
    if (!found) return [];
    const [, name, value] = found;
    return this.all(node => (value === undefined ? node.getAttribute(name) !== null : node.getAttribute(name) === value));
  };
  FakeNode.prototype.querySelector = function (selector) { return this.querySelectorAll(selector)[0] ?? null; };

  const { html, render } = await load("vendor/preact-htm.js");
  const live = await load("menu/live-settings.js");
  const { SettingList } = await load("menu/setting-list.js");
  // The permissions of now are ":workspace". One choice is wider between two built-in permissions and gives a
  // description without a period; one of its own has no description; one is narrower and has nothing to say.
  const state = {
    connection: "connected", context: { permission_mode: ":workspace" },
    settingOffers: { permission_mode: { id: "modes", choices: [
      { id: ":danger-full-access", label: "Full access", full_access: false, description: "Runs tools without asking" },
      { id: "own", label: "Own", full_access: true },
      { id: ":read-only", label: "Read only", full_access: false, wider: false },
    ] } },
  };
  live.connectSettings(async () => "refused");
  live.followSettings({ id: "chat", context: { permission_mode: ":workspace" } }, state);
  live.openSettingList("permission_mode");
  render(html`<${SettingList} />`, host);
  await settle();

  assert.deepEqual(host.all(node => node.localName === "small").map(node => node.textContent),
    ["Runs tools without asking. Wider than now.", "May give broader access."],
    "the description ends with its own period, and the narrower choice adds nothing");
});