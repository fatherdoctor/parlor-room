// Browser-free: the session details model behind the desktop chips and the Connection details dialog.
const assert = require("node:assert/strict");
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

test("the details dialog lists the same provider details as the chips", async () => {
  const { detailRows } = await load();
  const rows = detailRows({ id: "s", label: "Chat A", provider: "codex", send: false, approvals: false },
    { connection: "connected", context: { branch: "main", model: "m1" } }, "Connected");
  assert.deepEqual(rows, [
    ["Chat", "Chat A"], ["Provider", "codex"], ["Status", "Connected"], ["Sending", "From the terminal only"],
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

test("the room stubs fill their slots and draw nothing", async () => {
  const { useSlot } = await page("core/slots.js");
  for (const name of ["room-feed", "room-controls", "room-mute"]) (await page(`${name}/index.js`)).init();
  const filled = { "view:room": 1, "list-row:room": 1, "composer-extra:room": 1, "menu:room": 2, settings: 2, banner: 1 };
  for (const [slot, count] of Object.entries(filled)) {
    assert.equal(useSlot(slot).length, count, slot);
    for (const component of useSlot(slot)) assert.equal(component({}), null, slot);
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
