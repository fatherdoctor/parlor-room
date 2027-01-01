// The shared names of the page: what a person may use, which slot entries that leaves, and the view in place of a chat.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");

// Preact can look for these once, when it is imported, so they are here before any page module.
globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
globalThis.cancelAnimationFrame = clearTimeout;

const web = path.join(__dirname, "../parlor_room/web");
const page = name => import(pathToFileURL(path.join(web, name)).href);

const ROLES = { viewer: ["read"], operator: ["read", "write"], owner: ["read", "write", "administer"] };
const person = role => ({ account: "kite", label: "Kite", role, capabilities: ROLES[role], mail: [], devices: [] });

test("a slot leaves out an entry whose capability the person lacks", async () => {
  const { provide, useSlot } = await page("core/slots.js");
  const { setMe } = await page("core/me.js");
  const cases = [
    ["menu:all", { id: "writing", needs: "write" }, { viewer: false, operator: true }],
    ["menu:all", { id: "plain" }, { viewer: true }],
    ["settings", { id: "site" }, { operator: false, owner: true }],
    ["settings", { id: "reading", needs: "read" }, { viewer: true }],
    ["settings", { id: "devices" }, { viewer: true }],
    ["settings", { id: "look" }, { viewer: true }],
  ];
  for (const [slot, entry, expected] of cases) {
    const component = () => null;
    provide(slot, { ...entry, component });
    for (const [role, there] of Object.entries(expected)) {
      setMe(person(role));
      assert.equal(useSlot(slot).includes(component), there, `${slot} ${entry.id}, ${role}`);
    }
  }
  assert.throws(() => provide("menu:all", { id: "wrong", needs: "admin", component: () => null }), /"wrong"/);
});

test("a slot gives another array when the capabilities change, and keeps it after that", async () => {
  const { provide, useSlot } = await page("core/slots.js");
  const { setMe } = await page("core/me.js");
  provide("menu:room", { id: "writing", needs: "write", component: () => null });
  setMe(person("operator"));
  const before = useSlot("menu:room");
  setMe(person("viewer"));
  const after = useSlot("menu:room");
  assert.notEqual(after, before);
  setMe({ ...person("viewer"), label: "Moss" });
  assert.equal(useSlot("menu:room"), after, "another label is no change of the capabilities");
});

// What Preact and the modules ask of a browser, beside the document.
function startBrowser(doc) {
  doc.createElementNS = (_namespace, name) => doc.createElement(name);
  Object.assign(globalThis, {
    document: doc, localStorage: memoryStorage(),
    window: {
      matchMedia: () => Object.assign(new FakeNode("media"), { matches: false }),
      addEventListener() {},
    },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    MutationObserver: class { observe() {} },
  });
}

test("an open view has the place of the chat until another chat is chosen", async () => {
  const doc = fakeDocument([["section", "history"], ["div", "conversation-footer"], ["div", "active-view"]]);
  startBrowser(doc);
  const { createSlice } = await page("core/store.js");
  const { provide } = await page("core/slots.js");
  const { closeView, openView } = await page("core/view.js");
  const { html } = await page("vendor/preact-htm.js");
  createSlice("sessions", [{ id: "rivet" }, { id: "moss" }, { id: "table", kind: "room" }]);
  const activeId = createSlice("activeId", "rivet");
  provide("view:mail", { id: "test", component: () => html`<p>Mail</p>` });
  provide("view:room", { id: "test", component: () => html`<p>Room</p>` });
  (await page("shell/index.js")).mountView();

  const node = id => doc.getElementById(id);
  const shows = async (view, step) => {
    await settle();
    assert.equal(node("active-view").textContent, view, step);
    assert.deepEqual(["history", "conversation-footer", "active-view"].map(id => node(id).hidden),
      view ? [true, true, false] : [false, false, true], step);
  };
  const steps = [
    ["at the start", () => {}, ""],
    ["mail over a session", () => openView("mail"), "Mail"],
    ["another session", () => activeId.update(() => "moss"), ""],
    ["mail again", () => openView("mail"), "Mail"],
    ["a room", () => activeId.update(() => "table"), "Room"],
    ["mail over a room", () => openView("mail"), "Mail"],
    ["mail closed", closeView, "Room"],
  ];
  for (const [step, act, view] of steps) {
    act();
    await shows(view, step);
  }
  assert.throws(() => openView("post"), /"post"/);
});

test("with the owner of today the new modules hold their places and add nothing to the page", async t => {
  // A copy, because each module, its slices and its slots exist once for each page.
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-room-names-"));
  t.after(() => fs.rmSync(folder, { recursive: true, force: true }));
  fs.cpSync(web, folder, { recursive: true });
  fs.writeFileSync(path.join(folder, "package.json"), '{"type": "module"}');
  const load = name => import(pathToFileURL(path.join(folder, name)).href);

  const doc = fakeDocument([
    ["nav", "session-list"], ["nav", "mobile-session-list"], ["dialog", "session-drawer"], ["aside", "session-rail"],
    ["button", "open-sessions"], ["div", "events"], ["button", "clear-recovered-drafts"],
    ["dialog", "text-size-dialog"], ["dialog", "theme-dialog"], ["div", "menu-anchor"], ["span", "usage"], ["span", "title-trophies"],
  ]);
  const { querySelector } = doc;
  doc.querySelector = selector => selector === ".menu-anchor" ? doc.getElementById("menu-anchor") : querySelector(selector);
  startBrowser(doc);
  const { modules } = await load("modules.js");
  const { useSlot } = await load("core/slots.js");
  const { html, render } = await load("vendor/preact-htm.js");
  for (const module of modules) module.init();
  await settle();

  // For each slot the entries that it holds, and those of them that draw something with no chat selected.
  const expected = {
    "menu:all": [2, 1], settings: [8, 3], "view:mail": [1, 0], "view:room": [1, 0], banner: [1, 0],
    "menu:session": [3, 0], "menu:room": [5, 0],
  };
  for (const [slot, counts] of Object.entries(expected)) {
    const components = useSlot(slot);
    const drawn = components.filter(Component => {
      const host = new FakeNode("div");
      render(html`<${Component} />`, host);
      return host.firstChild !== null;
    });
    assert.deepEqual([components.length, drawn.length], counts, slot);
  }
  await settle();
});
