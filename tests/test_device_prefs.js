// The device preferences and the settings slot. The other tests of the settings module (test_text_size.js,
// test_theme.js, test_first_setup.js) take the browser stand-in below from here; the checks run only when this file
// is started itself.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { css, web } = require("./web_source.js");

function memoryStorage(entries = []) {
  const values = new Map(entries);
  return {
    values,
    get length() { return values.size; },
    key(index) { return [...values.keys()][index] ?? null; },
    getItem(name) { return values.has(name) ? values.get(name) : null; },
    setItem(name, value) { values.set(name, String(value)); },
    removeItem(name) { values.delete(name); },
  };
}

const blocked = {
  getItem() { throw new Error("Storage blocked"); },
  setItem() { throw new Error("Storage blocked"); },
  removeItem() { throw new Error("Storage blocked"); },
};

// A small stand-in for a DOM node: what Preact needs to draw, and what a test needs to read and press.
class FakeNode {
  constructor(tag, data) {
    Object.assign(this, { localName: tag, nodeType: tag ? 1 : 3, data, id: "", value: "", open: false,
      onclick: null, onchange: null, parentNode: null, childNodes: [], attributes: {}, dataset: {}, listeners: {},
      classList: new Set(), style: { setProperty() {}, removeProperty() {} } });
  }

  get firstChild() { return this.childNodes[0] ?? null; }
  get nextSibling() { return this.parentNode?.childNodes[this.parentNode.childNodes.indexOf(this) + 1] ?? null; }
  get textContent() {
    return this.nodeType === 3 ? String(this.data) : this.childNodes.map(node => node.textContent).join("");
  }

  insertBefore(node, before) {
    node.parentNode?.removeChild(node);
    this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, node);
    node.parentNode = this;
    return node;
  }

  appendChild(node) { return this.insertBefore(node, null); }
  append(...nodes) { for (const node of nodes) this.appendChild(node); }
  removeChild(node) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
  }

  replaceChildren(...nodes) {
    for (const node of [...this.childNodes]) this.removeChild(node);
    this.append(...nodes);
  }

  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  removeAttribute(name) { delete this.attributes[name]; }
  getBoundingClientRect() { return { x: 0, y: 0, width: 0, height: 0, left: 0, top: 0, right: 0, bottom: 0 }; }
  addEventListener(type, callback) { (this.listeners[type] ??= []).push(callback); }
  showModal() { this.open = true; }

  // Only the form "#one, #two".
  closest(selector) {
    for (let node = this; node; node = node.parentNode) {
      if (node.id && selector.split(", ").includes(`#${node.id}`)) return node;
    }
    return null;
  }

  // Sends an event that bubbles.
  fire(type) {
    const event = { type, target: this };
    for (let node = this; node; node = node.parentNode) {
      for (const callback of node.listeners[type] ?? []) callback.call(node, event);
    }
  }

  all(test) { return this.childNodes.flatMap(node => [...(test(node) ? [node] : []), ...node.all(test)]); }
}

// A document whose body holds one element for each [tag, id, attributes].
function fakeDocument(elements) {
  const doc = new FakeNode("#document");
  const root = new FakeNode("html");
  const meta = new FakeNode("meta");
  const body = new FakeNode("body");
  doc.append(root);
  root.append(meta, body);
  for (const [tag, id, attributes = {}] of elements) {
    const node = new FakeNode(tag);
    Object.assign(node, { id, attributes });
    body.append(node);
  }
  return Object.assign(doc, {
    documentElement: root, body, meta,
    createElement: tag => new FakeNode(tag),
    createTextNode: text => new FakeNode(null, text),
    getElementById: id => doc.all(node => node.id === id)[0] ?? null,
    querySelector: selector => (selector === 'meta[name="theme-color"]' ? meta : null),
  });
}

// Lets Preact finish its queued draws and effects.
async function settle() {
  for (let turn = 0; turn < 8; turn += 1) await new Promise(resolve => setTimeout(resolve, 1));
}

// One browser tab with the settings module started. Each tab loads its own copy of the page files, because a module
// and the store exist once for each page. The scripts read the globals at each call, so every action first points
// them at this tab. `fill(slots, html)` fills slots as a later page module does.
async function openTab(storage, { dark = false, fill } = {}) {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-room-tab-"));
  fs.writeFileSync(path.join(folder, "package.json"), '{"type": "module"}');
  for (const name of ["core", "lib", "settings", "vendor", "theme.js", "looks.js"]) {
    fs.cpSync(path.join(web, name), path.join(folder, name), { recursive: true });
  }
  const load = name => import(pathToFileURL(path.join(folder, name)).href);

  const doc = fakeDocument([
    ["button", "open-text-size", { "aria-controls": "text-size-dialog" }],
    ["button", "open-theme", { "aria-controls": "theme-dialog" }],
    ["dialog", "text-size-dialog"], ["dialog", "theme-dialog"],
  ]);
  // The markup that index.html brings, which the module replaces.
  doc.getElementById("theme-dialog").append(new FakeNode("p"));
  const colorScheme = Object.assign(new FakeNode("media"), { matches: dark });
  const narrow = Object.assign(new FakeNode("media"), { matches: false });
  // This stand-in has no layout. Color preference does not imply a wide viewport.
  const window = Object.assign(new FakeNode("window"), {
    matchMedia: query => query === "(prefers-color-scheme: dark)" ? colorScheme : narrow,
  });
  const inTab = action => (...args) => {
    Object.assign(globalThis, { document: doc, window, localStorage: storage });
    return action(...args);
  };
  // This tab has no stylesheet, so no color is chosen or read here; test_colors_browser.js has the colors.
  globalThis.getComputedStyle ??= () => ({ getPropertyValue: () => "" });
  globalThis.MutationObserver ??= class { observe() {} };
  globalThis.requestAnimationFrame ??= callback => setTimeout(callback, 0);
  globalThis.cancelAnimationFrame ??= clearTimeout;

  inTab(() => {})();
  const slots = await load("core/slots.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { applySiteDisplay } = await load("settings/ui-settings.js");
  const settings = await load("settings/index.js");
  fs.rmSync(folder, { recursive: true, force: true });
  inTab(() => {
    settings.init();
    fill?.(slots, html);
  })();
  await settle();

  const node = id => doc.getElementById(id);
  return {
    doc, node, slots,
    root: doc.documentElement.dataset,
    applySite: inTab(applySiteDisplay),
    press: inTab(id => node(id).fire("click")),
    choose: inTab((id, value) => {
      node(id).value = value;
      node(id).fire("change");
    }),
    deviceChanges: inTab(isDark => {
      colorScheme.matches = isDark;
      colorScheme.fire("change");
    }),
    draw: inTab((component, host) => render(html`<${component} />`, host)),
  };
}

module.exports = { FakeNode, blocked, fakeDocument, memoryStorage, openTab, settle };

async function checkPreferences() {
  const { DEVICE_PREFS, readDevicePref, saveDevicePref, resetDevicePrefs, readDraft, saveDraft, clearDrafts, pruneRoomDrafts } =
    await import(pathToFileURL(path.join(web, "lib/device-prefs.js")).href);

  // The text size key predates the model; a saved choice must survive the upgrade.
  assert.equal(DEVICE_PREFS.textSize.key, "parlor-room-text-size");
  const keys = Object.values(DEVICE_PREFS).map(pref => pref.key);
  assert.equal(new Set(keys).size, keys.length);
  for (const pref of Object.values(DEVICE_PREFS)) assert(pref.values.includes(pref.fallback));

  const phone = memoryStorage([["parlor-room-text-size", "large"]]);
  assert.deepEqual(readDevicePref(phone, "textSize", "small"), { value: "large", source: "device" });
  assert.deepEqual(readDevicePref(phone, "theme", "dark"), { value: "dark", source: "site" });
  assert.deepEqual(readDevicePref(phone, "theme", "neon"), { value: "system", source: "default" });
  assert.deepEqual(readDevicePref(phone, "density"), { value: "comfortable", source: "default" });
  phone.setItem("parlor-room-sidebar", "sideways");
  assert.deepEqual(readDevicePref(phone, "sidebar"), { value: "open", source: "default" });
  assert.deepEqual(readDevicePref(blocked, "textSize", "large"), { value: "large", source: "site" });
  assert.deepEqual(readDevicePref(null, "textSize"), { value: "standard", source: "default" });

  // Two devices keep independent choices.
  const laptop = memoryStorage();
  assert.equal(saveDevicePref(phone, "density", "compact"), true);
  assert.equal(readDevicePref(laptop, "density").value, "comfortable");
  assert.equal(saveDevicePref(blocked, "theme", "dark"), false);
  assert.throws(() => saveDevicePref(phone, "theme", "neon"));
  assert.throws(() => readDevicePref(phone, "fontFamily"));

  // A reset clears one preference or all of them and leaves other keys alone.
  phone.setItem("parlor-room-draft-demo", "kept");
  saveDevicePref(phone, "theme", "light");
  resetDevicePrefs(phone, ["theme"]);
  assert.equal(readDevicePref(phone, "theme").source, "default");
  assert.equal(readDevicePref(phone, "textSize").source, "device");
  resetDevicePrefs(phone);
  assert.deepEqual([...phone.values.keys()], ["parlor-room-draft-demo"]);
  assert.throws(() => resetDevicePrefs(phone, ["fontFamily"]));
  resetDevicePrefs(blocked);

  // Typed chat and room drafts stay separate in browser storage, clear without touching device prefs, and ignore blocked storage.
  const drafts = memoryStorage([["parlor-room-text-size", "large"]]);
  saveDraft("desk", "Chat draft", false, drafts);
  saveDraft("desk", "Room draft", true, drafts);
  saveDraft("garden", "Garden draft", true, drafts);
  assert.equal(readDraft("desk", false, drafts), "Chat draft");
  assert.equal(readDraft("desk", true, drafts), "Room draft");
  saveDraft("desk", "", false, drafts);
  assert.equal(readDraft("desk", false, drafts), "");
  assert.equal(readDraft("desk", true, drafts), "Room draft");
  pruneRoomDrafts(new Set(["desk"]), drafts);
  assert.equal(readDraft("desk", true, drafts), "Room draft");
  assert.equal(readDraft("garden", true, drafts), "");
  saveDraft("rivet", "Rivet draft", false, drafts);
  clearDrafts(drafts);
  assert.equal(readDraft("rivet", false, drafts), "");
  assert.equal(readDraft("desk", true, drafts), "");
  assert.deepEqual([...drafts.values.keys()], ["parlor-room-text-size"]);
  assert.equal(readDraft("rivet", false, blocked), "");
  assert.equal(readDraft("rivet", false, null), "");
  saveDraft("rivet", "Blocked", false, blocked);
  clearDrafts(blocked);
  pruneRoomDrafts(new Set(), blocked);
  console.log("Device preferences fall back to the site, then the default, and reset one or all.");
}

async function checkSlot() {
  // Each entry of the slot is one section, by order, though the settings module starts before the entries exist.
  const tab = await openTab(memoryStorage(), {
    fill({ provide }, html) {
      provide("settings", { id: "quiet", order: 20, component: () => html`<h3>Quiet hours</h3>` });
      provide("settings", { id: "replies", order: 10, component: () => html`<h3>Reply pace</h3>` });
      provide("settings", { id: "stub", order: 30, component: () => null });
    },
  });
  const dialog = tab.node("settings-dialog");
  assert.equal(dialog.getAttribute("aria-labelledby"), "settings-title");
  assert.equal(tab.node("settings-title").textContent, "Settings");
  // The settings module has a section of its own, the colors.
  const all = dialog.all(node => node.getAttribute("class") === "settings-section");
  const sections = all.filter(section => !section.textContent.startsWith("Colors"));
  assert.equal(all.indexOf(sections[0]), 0);
  assert.equal(all.length, sections.length + 1);
  assert.deepEqual(sections.map(section => section.textContent), ["Reply pace", "Quiet hours", ""]);
  assert.equal(sections[0].firstChild.localName, "h3");

  // An entry that draws nothing leaves a section the stylesheet hides, and with no other section also the menu entry.
  assert.equal(sections[2].firstChild, null);
  assert.match(css(), /\.settings-section:empty \{ display: none; \}/);
  assert.match(css(), /body:not\(:has\(\.settings-section:not\(:empty\)\)\) #open-settings \{ display: none; \}/);

  // The menu entry opens the dialog.
  const [MenuItem, ...others] = tab.slots.useSlot("menu:all");
  assert.equal(others.length, 0);
  const menu = new FakeNode("div");
  tab.doc.body.append(menu);
  tab.draw(MenuItem, menu);
  assert.equal(menu.firstChild.getAttribute("role"), "menuitem");
  assert.equal(dialog.open, false);
  tab.press("open-settings");
  assert.equal(dialog.open, true);
  assert.equal(tab.node("theme-dialog").open, false);
  console.log("Each entry of the settings slot is a section of the Settings dialog.");
}

if (require.main === module) {
  checkPreferences().then(checkSlot).catch(error => {
    console.error(error);
    process.exitCode = 1;
  });
}
