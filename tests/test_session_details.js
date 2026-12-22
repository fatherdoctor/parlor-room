// The session details model behind the chips, the line of a phone and the Connection details dialog, and the menu.
// One test measures the page and runs only with Playwright and Chromium (CHROMIUM_PATH names a system browser).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");

const load = () => import(pathToFileURL(path.join(__dirname, "../parlor_room/web/menu/session-details.js")).href);

const full = {
  project: "demo-project", branch: "feature/example", model: "example-model-1", effort: "high",
  permission_mode: "ask every time",
};
const providers = ["claude", "codex", "gemini"];
const chipKeys = chips => chips.map(chip => chip.key);

test("every provider gets the same chips in the same order when it gives the same details", async () => {
  const { contextChips } = await load();
  const layouts = providers.map(provider => contextChips(
    { id: provider, label: provider, provider, send: true }, { connection: "connected", context: full }));
  for (const chips of layouts) {
    assert.deepEqual(chipKeys(chips), ["project", "connection", "branch", "model", "effort", "permission_mode"]);
    assert.deepEqual(chips.map(chip => chip.label), ["Project", "Connection", "Branch", "Model", "Effort", "Permissions"]);
  }
  assert.deepEqual(layouts[1], layouts[0]);
  assert.deepEqual(layouts[2], layouts[0]);
});

test("a detail appears only when the provider gives it; the connection always appears", async () => {
  const { contextChips } = await load();
  const session = { id: "s", label: "S", provider: "gemini", send: true };
  assert.deepEqual(contextChips(session, { connection: "connected" }),
    [{ key: "connection", label: "Connection", value: "Connected" }]);
  assert.deepEqual(chipKeys(contextChips(session, { connection: "connected", context: { model: "m", branch: "b" } })),
    ["connection", "branch", "model"]);
  assert.deepEqual(contextChips(null, null), []);
});

test("the connection chip follows the page's own state and says when a session is read only", async () => {
  const { contextChips } = await load();
  const value = (send, connection) =>
    contextChips({ id: "s", label: "S", send }, { connection }).find(chip => chip.key === "connection").value;
  assert.equal(value(true, "connected"), "Connected");
  assert.equal(value(true, "connecting"), "Connecting");
  assert.equal(value(true, "stalled"), "Waiting for updates");
  assert.equal(value(true, "disconnected"), "Offline");
  assert.equal(value(false, "connected"), "Connected, read only");
  assert.equal(value(true, "toString"), "Connecting");
  // A provider cannot claim a connection the page has not seen.
  const chips = contextChips({ id: "s", label: "S", send: true },
    { connection: "disconnected", context: { connection: "Connected" } });
  assert.equal(chips.find(chip => chip.key === "connection").value, "Offline");
});

test("the latest snapshot wins over the session's configured details", async () => {
  const { contextChips } = await load();
  const session = { id: "s", label: "S", send: true, context: { project: "configured", model: "old-model" } };
  const chips = contextChips(session, { connection: "connected", context: { model: "new-model" } });
  assert.deepEqual(chips.map(chip => [chip.key, chip.value]),
    [["project", "configured"], ["connection", "Connected"], ["model", "new-model"]]);
});

test("odd provider values are left out, never cut or rendered as markup", async () => {
  const { contextChips } = await load();
  const values = chips => Object.fromEntries(chips.map(chip => [chip.key, chip.value]));
  const session = { id: "s", label: "S", send: true };
  for (const context of [null, "text", ["model"], 42, { model: 42 }, { model: { name: "x" } }, { model: "  " },
    { model: "x".repeat(121) }]) {
    assert.deepEqual(Object.keys(values(contextChips(session, { connection: "connected", context }))), ["connection"],
      JSON.stringify(context));
  }
  const kept = values(contextChips(session, { connection: "connected",
    context: { model: "  two\n lines  ", branch: "<b>main</b>", effort: "x".repeat(120) } }));
  assert.equal(kept.model, "two lines");
  assert.equal(kept.branch, "<b>main</b>");
  assert.equal(kept.effort.length, 120);
});

test("the permission modes have words, and an unknown one stays as it is", async () => {
  const { contextChips } = await load();
  for (const [mode, word] of [["default", "Asks first"], ["acceptEdits", "Accepts edits"], ["plan", "Plan"],
    ["auto", "Auto"], ["bypassPermissions", "Bypasses permissions"], ["newMode", "newMode"], ["toString", "toString"]]) {
    const chips = contextChips({ id: "s", label: "S", send: true }, { context: { permission_mode: mode } });
    assert.equal(chips.find(chip => chip.key === "permission_mode").value, word);
  }
});

test("the line for a phone is short and holds only what the session gives", async () => {
  const { contextChips, phoneLine } = await load();
  for (const [context, line] of [
    [{ model: "claude-opus-5-6", effort: "high", permission_mode: "default", branch: "main" }, "Opus 5.6 · high · main"],
    [{ model: "claude-opus-5-20260101", permission_mode: "plan", branch: "main" }, "Opus 5 · Plan · main"],
    [{ model: "example-model-1" }, "example-model-1"],
    [{ project: "demo-project", permission_mode: "default" }, ""],
    [undefined, ""],
  ]) {
    assert.equal(phoneLine(contextChips({ id: "s", label: "S", send: true }, { connection: "connected", context })), line);
  }
});

// The rest of this file needs no browser, so a computer without Playwright skips only this test.
function chromiumOrNull() {
  try {
    return require("playwright").chromium;
  } catch (error) {
    if (error.code !== "MODULE_NOT_FOUND") throw error;
    return null;
  }
}
const chromium = chromiumOrNull();

test("a phone has the line in the message box beside the arrow, a wide page has the chips below it",
  { skip: chromium ? false : "Playwright is not installed" }, async () => {
    const { serveApp } = require("./web_source.js");
    const origin = "http://localhost";
    const branch = `feature/${"long-name-".repeat(9)}`;
    const context = { model: "claude-opus-5-6", effort: "high", permission_mode: "default", branch };
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      for (const width of [360, 390, 1280]) {
        const page = await browser.newPage({ viewport: { width, height: 740 } });
        await page.addInitScript(() => {
          window.EventSource = class extends EventTarget {
            constructor() {
              super();
              window.testStream = this;
            }

            close() {}
          };
        });
        await page.route(`${origin}/**`, route => {
          const file = new URL(route.request().url()).pathname;
          if (file !== "/api/sessions") return serveApp(route, file);
          return route.fulfill({ json: { sessions: [{ id: "demo", label: "Demo", provider: "claude", send: true }] } });
        });
        await page.goto(origin);
        await page.waitForFunction(() => window.testStream);
        const emit = extra => page.evaluate(data => window.testStream.dispatchEvent(
          new MessageEvent("snapshot", { data: JSON.stringify(data) })),
        { status: "Connected", send: true, generation: "demo-generation", events: [], pending: [], ...extra });
        const line = page.locator(".phone-context button");
        const form = page.locator("#composer");
        await emit({});
        const before = await form.boundingBox();
        assert.equal(await line.count(), 0, `${width} px: no value, no line`);
        await emit({ context });
        if (width === 1280) {
          assert.equal(await line.isVisible(), false);
          assert.equal(await page.locator("#composer-context").isVisible(), true);
          await page.close();
          continue;
        }
        assert.deepEqual(await form.boundingBox(), before, `${width} px: the line takes no space of its own`);
        for (const text of ["", "A text", "Line\n".repeat(8)]) {
          await page.locator("#message").fill(text);
          const [box, field, arrow, own] = await Promise.all(
            [form, page.locator("#message"), page.locator("#send"), line].map(item => item.boundingBox()));
          assert.ok(own.x >= box.x && own.y >= field.y + field.height && own.y + own.height <= box.y + box.height,
            `${width} px: the line is in the low row of the box`);
          assert.ok(Math.abs(own.y - arrow.y) <= 1 && own.x + own.width <= arrow.x, `${width} px: it ends before the arrow`);
          assert.ok(own.height >= 44, `${width} px: a finger can tap it`);
        }
        assert.ok(await line.evaluate(node => node.scrollWidth > node.clientWidth), "the long name is cut");
        await line.click();
        const details = await page.locator("#connection-details").innerText();
        for (const value of ["claude-opus-5-6", "high", "Asks first", branch]) assert.ok(details.includes(value), value);
        await page.locator("#details-dialog button").click();
        await emit({});
        assert.equal(await line.isVisible(), false, "the values are gone, and so is the line");
        await page.close();
      }
    } finally {
      await browser.close();
    }
  });

test("the details dialog lists the same provider details as the chips", async () => {
  const { detailRows } = await load();
  const rows = detailRows({ id: "s", label: "Chat A", provider: "codex", send: false, approvals: false },
    { connection: "connected", context: { branch: "main", model: "m1" } }, "Connected");
  assert.deepEqual(rows, [
    ["Chat", "Chat A"], ["Provider", "codex"], ["Status", "Connected"], ["Messages", "From the terminal only"],
    ["Approvals", "In the terminal"], ["Branch", "main"], ["Model", "m1"],
  ]);
  assert.equal(detailRows({ id: "s", label: "B", send: true, approvals: true }, {}, "Ready")[1][1], "Unknown");
});

const page = name => import(pathToFileURL(path.join(__dirname, "../parlor_room/web", name)).href);

test("a slot shows its components by order, and refuses a wrong name, a repeat and a non-component", async () => {
  const { provide, useSlot } = await page("core/slots.js");
  const [first, second, third] = [() => null, () => null, () => null];
  assert.deepEqual(useSlot("menu:session"), []);
  provide("menu:session", { id: "late", order: 20, component: third });
  provide("menu:session", { id: "b", order: 10, component: second });
  provide("menu:session", { id: "a", order: 10, component: first });
  assert.deepEqual(useSlot("menu:session"), [first, second, third]);
  assert.equal(useSlot("menu:session"), useSlot("menu:session"), "an unchanged slot answers with the same array");
  assert.throws(() => provide("menu:session", { id: "a", order: 1, component: first }), /"a"/);
  assert.throws(() => provide("menu:sesion", { id: "x", component: first }), /menu:sesion/);
  assert.throws(() => useSlot("menu:sesion"), /menu:sesion/);
  assert.throws(() => provide("menu:all", { id: "x", component: "text" }), TypeError);
  assert.throws(() => provide("menu:all", { component: first }), TypeError);
  assert.equal(useSlot("menu:session").length, 3);
});

test("the room module fills its slots, and what has no room draws nothing", async () => {
  const { useSlot } = await page("core/slots.js");
  (await page("room-feed/index.js")).init();
  const filled = { "view:room": 1, "list-row:room": 1, "composer-extra:room": 1, "menu:room": 2, settings: 1, banner: 0 };
  for (const [slot, count] of Object.entries(filled)) {
    assert.equal(useSlot(slot).length, count, slot);
    // The picker is built and needs a page to draw in: tests/test_room_mentions.js.
    if (slot === "composer-extra:room") continue;
    for (const component of useSlot(slot)) {
      // The person's own icon needs a page as well: tests/test_room_menu.js.
      if (component.name !== "PersonSetting") assert.equal(component({}), null, slot);
    }
  }
});

test("a refused request carries its status, word and wait; only a 422 brings its own message", async t => {
  const { request } = await page("core/api.js");
  const { fetch } = globalThis;
  t.after(() => { globalThis.fetch = fetch; });
  const answer = (status, json) => { globalThis.fetch = async () => ({ ok: false, status, json }); };
  answer(429, async () => ({ error: "rate_limited", retry_after: 12 }));
  await assert.rejects(request("/api/room/send", {}), { message: "Parlor Room request failed", status: 429,
    error: "rate_limited", retry_after: 12 });
  answer(422, async () => ({ error: "Use one line." }));
  await assert.rejects(request("/api/send", {}), { message: "Use one line.", status: 422 });
  answer(502, async () => { throw new SyntaxError("not JSON"); });
  await assert.rejects(request("/api/sessions"), { message: "Parlor Room request failed", status: 502 });
});

// A small stand-in for the DOM: enough for the chip list to build its items.
function fakeList() {
  const node = tag => ({ tag, dataset: {}, children: [], append(...items) { this.children.push(...items); } });
  const list = node("ul");
  list.hidden = true;
  list.builds = 0;
  list.ownerDocument = { createElement: node };
  list.replaceChildren = (...items) => { list.children = items; list.builds += 1; };
  return list;
}

test("the chip list is rebuilt only when a chip changes, and hides with no session", async () => {
  const { renderContextChips } = await load();
  const list = fakeList();
  const session = { id: "s", label: "S", send: true };
  const state = { connection: "connected", context: { model: "m1" } };
  renderContextChips(list, session, state);
  assert.equal(list.hidden, false);
  assert.equal(list.builds, 1);
  const [connection, model] = list.children;
  assert.equal(connection.dataset.key, "connection");
  assert.equal(model.title, "Model: m1");
  assert.deepEqual(model.children.map(part => [part.className, part.textContent]),
    [["chip-label", "Model"], ["chip-value", "m1"]]);

  renderContextChips(list, session, { connection: "connected", context: { model: "m1" } });
  assert.equal(list.builds, 1, "an unchanged snapshot keeps the same items");
  renderContextChips(list, session, { connection: "connected", context: { model: "m2" } });
  assert.equal(list.builds, 2);
  renderContextChips(list, null, null);
  assert.equal(list.hidden, true);
  assert.deepEqual(list.children, []);
});

// A small DOM for the menu: the nodes, attributes and bubbling events that Preact and the menu use, and no layout.
class PageNode {
  constructor(localName, data) {
    Object.assign(this, { localName, data, nodeType: localName ? 1 : 3, parentNode: null, childNodes: [], onclick: null });
    this.attrs = new Map();
    this.listeners = [];
  }

  get attributes() { return Array.from(this.attrs, ([name, value]) => ({ name, value })); }
  getAttribute(name) { return this.attrs.get(name) ?? null; }
  setAttribute(name, value) { this.attrs.set(name, String(value)); }
  removeAttribute(name) { this.attrs.delete(name); }
  get hidden() { return this.attrs.has("hidden"); }
  set hidden(value) { if (value) this.attrs.set("hidden", ""); else this.attrs.delete("hidden"); }

  get firstChild() { return this.childNodes[0] ?? null; }
  get nextSibling() {
    const siblings = this.parentNode?.childNodes ?? [];
    return siblings[siblings.indexOf(this) + 1] ?? null;
  }
  insertBefore(node, next) {
    node.parentNode?.removeChild(node);
    this.childNodes.splice(next ? this.childNodes.indexOf(next) : this.childNodes.length, 0, node);
    node.parentNode = this;
    return node;
  }
  appendChild(node) { return this.insertBefore(node, null); }
  removeChild(node) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
    return node;
  }
  replaceChildren(...nodes) {
    for (const node of [...this.childNodes]) this.removeChild(node);
    for (const node of nodes) this.appendChild(node);
  }
  get textContent() { return this.data ?? this.childNodes.map(node => node.textContent).join(""); }
  set textContent(text) { this.replaceChildren(new PageNode(null, text)); }

  all() { return this.childNodes.flatMap(node => [node, ...node.all()]); }
  matches(selector) {
    return selector.startsWith(".") ? (this.getAttribute("class") ?? "").split(" ").includes(selector.slice(1))
      : this.localName === selector;
  }
  closest(selector) { return this.matches(selector) ? this : this.parentNode?.closest(selector) ?? null; }
  querySelector(selector) { return this.all().find(node => node.matches(selector)) ?? null; }

  addEventListener(type, fn) { this.listeners.push({ type, fn }); }
  removeEventListener(type, fn) {
    this.listeners = this.listeners.filter(item => item.type !== type || item.fn !== fn);
  }
  fire(type, detail = {}) {
    const event = { ...detail, type, target: this, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; } };
    for (let node = this; node; node = node.parentNode) {
      for (const item of [...node.listeners]) if (item.type === type) item.fn.call(node, event);
    }
    return event;
  }
  focus() { globalThis.document.activeElement = this; }
  showModal() { this.open = true; }
}

// The body of the real index.html, so the menu meets the markup it takes over.
function pageDocument() {
  const markup = fs.readFileSync(path.join(__dirname, "../parlor_room/web/index.html"), "utf8")
    .match(/<body>([\s\S]*)<\/body>/)[1];
  const doc = new PageNode("#document");
  let parent = doc;
  for (const [, close, tag, attributes, text] of markup.matchAll(/<(\/?)([a-z0-9]+)([^>]*)>|([^<]+)/g)) {
    if (text !== undefined) parent.appendChild(new PageNode(null, text));
    else if (close) parent = parent.parentNode;
    else {
      parent = parent.appendChild(new PageNode(tag));
      for (const [, name, value = ""] of attributes.matchAll(/([a-z-]+)(?:="([^"]*)")?/g)) parent.setAttribute(name, value);
    }
  }
  doc.createElement = tag => new PageNode(tag);
  doc.createTextNode = text => new PageNode(null, text);
  doc.getElementById = id => doc.all().find(node => node.getAttribute("id") === id) ?? null;
  return doc;
}

// Preact draws a change a moment after the event.
async function until(check) {
  for (let turn = 0; turn < 300 && !check(); turn++) await new Promise(resolve => setTimeout(resolve, 10));
  assert.ok(check(), `never true: ${check}`);
}

// One page for the menu tests: a module, its slice and its slots exist once in a process.
let startedMenu;
const startMenu = () => startedMenu ??= (async () => {
  const doc = globalThis.document = pageDocument();
  const { createSlice } = await page("core/store.js");
  createSlice("sessions", [
    { id: "demo", label: "Demo session", provider: "codex", kind: "session", send: true, approvals: true },
    { id: "table", label: "Demo table", kind: "room" },
  ]);
  createSlice("chats", { demo: { connection: "connected", status: "Connected", canSend: true, context: { model: "m1" } } });
  const activeId = createSlice("activeId", null);
  // The settings module starts before the menu and listens on two of its buttons.
  const themePresses = [];
  doc.getElementById("open-theme").addEventListener("click", event => themePresses.push(event));
  (await page("menu/index.js")).init();
  const panel = doc.getElementById("app-menu");
  const toggle = doc.getElementById("open-menu");
  const open = async () => {
    toggle.fire("click");
    await until(() => !panel.hidden);
  };
  return { doc, panel, toggle, open, activeId, themePresses };
})();

test("the menu opens on its first entry and closes on a choice, an outside click and Escape", async () => {
  const { doc, panel, toggle, open, themePresses } = await startMenu();
  const closed = () => until(() => panel.hidden && toggle.getAttribute("aria-expanded") === "false");
  assert.equal(panel.hidden, true);
  await open();
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  assert.equal(doc.activeElement?.getAttribute("id"), "open-text-size");
  toggle.fire("click");
  await closed();

  await open();
  panel.fire("click");
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(panel.hidden, false, "a click beside the entries keeps the menu open");
  doc.getElementById("open-theme").fire("click");
  assert.equal(themePresses.length, 1, "a listener added before the menu started still hears its button");
  await closed();

  await open();
  doc.getElementById("history").fire("click");
  await closed();

  await open();
  assert.equal(doc.getElementById("history").fire("keydown", { key: "Escape" }).defaultPrevented, true);
  assert.equal(doc.activeElement?.getAttribute("id"), "open-menu");
  await closed();
  assert.equal(doc.getElementById("history").fire("keydown", { key: "Escape" }).defaultPrevented, false,
    "with the menu closed, Escape is left to the shell");
});

test("Connection details lists the selected session, or only the status with none", async () => {
  const { doc, panel, open, activeId } = await startMenu();
  const rows = () => doc.getElementById("connection-details").all().filter(node => node.localName)
    .map(node => [node.localName, node.textContent]);
  activeId.update(() => null);
  await open();
  doc.getElementById("open-details").fire("click");
  assert.deepEqual(rows(), [["dt", "Status"], ["dd", "Connecting…"]]);
  assert.equal(doc.getElementById("details-dialog").open, true);
  await until(() => panel.hidden);

  activeId.update(() => "demo");
  await open();
  doc.getElementById("open-details").fire("click");
  assert.deepEqual(rows(), [
    ["dt", "Chat"], ["dd", "Demo session"], ["dt", "Provider"], ["dd", "codex"],
    ["dt", "Status"], ["dd", "Ready for a message"], ["dt", "Messages"], ["dd", "From this page"],
    ["dt", "Approvals"], ["dd", "On this page"], ["dt", "Model"], ["dd", "m1"],
  ]);
  await until(() => panel.hidden);
});

globalThis.matchMedia ??= () => ({ matches: false }); // A wide page.
test("a slot entry renders in the menu: menu:all always, menu:session and menu:room by the selected kind", async () => {
  const { panel, open, activeId } = await startMenu();
  const { provide } = await page("core/slots.js");
  const { html } = await page("vendor/preact-htm.js");
  const pressed = [];
  const entry = label => () => html`<button type="button" role="menuitem" onClick=${() => pressed.push(label)}>${label}</button>`;
  // Filled after the menu started, as the room modules do.
  provide("menu:all", { id: "demo-all", component: entry("Everywhere") });
  provide("menu:session", { id: "demo-session", order: 30, component: entry("Session entry") });
  provide("menu:room", { id: "demo-room", order: 30, component: entry("Room entry") });
  const own = ["Text size", "Theme", "Connection details"];
  const labels = () => panel.all().filter(node => node.localName === "button").map(node => node.textContent);

  activeId.update(() => "demo");
  await open();
  assert.deepEqual(labels(), [...own, "Session entry", "Everywhere"]);
  panel.all().find(node => node.localName === "button" && node.textContent === "Everywhere").fire("click");
  assert.deepEqual(pressed, ["Everywhere"]);
  await until(() => panel.hidden);

  activeId.update(() => "table");
  await open();
  assert.deepEqual(labels(), [...own, "Room entry", "Everywhere"]);
});
