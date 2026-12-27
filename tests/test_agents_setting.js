// Settings follows the visible list and only offers Take back for an allowed agent.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");
const load = name => import(pathToFileURL(path.join(web, name)).href);

async function main() {
  const doc = fakeDocument([["dialog", "settings-dialog"]]);
  const dialog = doc.getElementById("settings-dialog");
  let observe;
  globalThis.MutationObserver = class { constructor(callback) { observe = callback; } observe() {} disconnect() {} };
  let hidden = [], post = null, reads = [];
  const reply = data => ({ ok: true, status: 200, json: async () => data });
  Object.assign(globalThis, { document: doc, localStorage: memoryStorage(),
    window: { matchMedia: () => new FakeNode("media") },
    requestAnimationFrame: callback => setTimeout(callback, 0), cancelAnimationFrame: clearTimeout,
    fetch: async (url, options) => {
      if (url === "/api/settings/hidden") return post(JSON.parse(options.body));
      if (url === "/api/sessions") return reads.length ? reads.shift() : reply({ site: { hidden } });
      return reply({ agents: [
      { id: "one", label: "One", state: "allowed" }, { id: "two", label: "Two", state: "allowed" },
      { id: "three", label: "Three", state: "asks" },
    ] }); },
  });
  const { createSlice } = await load("core/store.js"), { answerUpcalls } = await load("core/legacy-dom.js");
  const { html, render } = await load("vendor/preact-htm.js"), { loadAgents } = await load("onboard/join-card.js");
  const { useSlot } = await load("core/slots.js");
  (await load("onboard/index.js")).init();
  const AgentsSetting = useSlot("settings")[0];
  FakeNode.prototype.focus = function () { doc.activeElement = this; };
  const oldFire = FakeNode.prototype.fire;
  FakeNode.prototype.fire = function (type) {
    const event = { type, target: this, currentTarget: this };
    for (const callback of this.listeners[type] ?? []) callback.call(this, event);
  };
  const entries = [
    { id: "one", label: "Friendly one" },
    { id: "direct", kind: "room", form: "direct", label: "Friendly two", members: [{ id: "two" }] },
    { id: "three", label: "Friendly three", host: { id: "h1", label: "Bench", state: "connected" } },
    { id: "unknown", kind: "room", form: "direct", label: "Unknown", members: [] },
    { id: "group", kind: "room", label: "Group", members: [{ id: "one" }] },
  ];
  const sessions = createSlice("sessions", entries), calls = [];
  answerUpcalls({ moveChat: (...args) => calls.push(args) });
  await loadAgents();
  const host = new FakeNode("div");
  render(html`<${AgentsSetting} />`, host); await settle();
  const rows = () => host.all(node => node.localName === "details");
  const buttons = row => row.all(node => node.localName === "button" && node.textContent !== "Hide from the list");
  const hideButton = row => row.all(node => node.localName === "button" && node.textContent === "Hide from the list")[0];
  assert.deepEqual(rows().map(row => row.firstChild.textContent), entries.slice(0, 4).map(row => row.label));
  assert.deepEqual(rows().map(row => buttons(row).slice(4).map(button => button.textContent)),
    [["Take back"], ["Take back"], [], []]);
  assert.deepEqual(rows().map(row => buttons(row).some(button => button.textContent === "Trophies")), [true, true, false, true],
    "no trophies for an agent of another host");
  buttons(rows()[0])[4].fire("click"); buttons(rows()[1])[4].fire("click");
  await settle();
  const descriptions = rows().slice(0, 2).map(row => buttons(row).at(-1).getAttribute("aria-describedby"));
  assert(descriptions[0] && descriptions[1] && descriptions[0] !== descriptions[1]);
  const cases = [[0, 1, "true", null], [0, 2, "false", ["one", "three"]],
    [1, 1, "false", ["direct", "one"]], [3, 2, "true", null], [3, 1, "false", ["unknown", "three"]]];
  for (const [index, buttonIndex, disabled, expected] of cases) {
    const button = buttons(rows()[index])[buttonIndex];
    assert.equal(button.getAttribute("aria-disabled"), disabled);
    button.fire("click");
    assert.deepEqual(calls.splice(0), expected ? [expected] : []);
  }
  const { connectList } = await load("rooms/new-room.js");
  let refreshes = 0;
  connectList(async () => {
    refreshes++;
    if (refreshes > 1) sessions.update(() => entries.filter(row => !hidden.some(item => item.id === row.id)));
  }, () => {});
  dialog.open = true; observe(); await settle();
  const press = (node) => { node.focus(); node.fire("click"); };
  const show = () => host.all(node => node.localName === "button" && node.textContent === "Show in the list")[0];
  const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
  const old = deferred(), pending = deferred(), callsPost = [];
  reads.push(old.promise); observe();
  post = body => { callsPost.push(body); return pending.promise; };
  press(hideButton(rows()[0])); press(hideButton(rows()[0]));
  assert.deepEqual(callsPost, [{ chat: "one", hidden: true }]);
  await settle();
  assert.equal(hideButton(rows()[0]).getAttribute("aria-disabled"), "true");
  hidden = [{ id: "one", label: "Friendly one" }];
  pending.resolve(reply({})); await settle();
  old.resolve(reply({ site: { hidden: [] } })); await settle();
  assert(show()); assert.equal(doc.activeElement, show());
  assert(host.textContent.includes("Friendly one is hidden from the list. It stays in its rooms."));
  await new Promise(resolve => setTimeout(resolve, 280)); await settle();
  assert(refreshes >= 2); assert.equal(rows().length, 3);
  post = body => { callsPost.push(body); hidden = []; return reply({}); };
  refreshes = 1; press(show()); await settle();
  assert.deepEqual(callsPost.at(-1), { chat: "one", hidden: false });
  assert.equal(doc.activeElement.textContent, "Friendly one");
  // A show that outlasts the summary keeps no invented row; a later refresh restores focus.
  hidden = [{ id: "one", label: "Friendly one" }];
  sessions.update(() => entries.filter(row => row.id !== "one")); observe(); await settle();
  connectList(async () => {}, () => {});
  const realTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (fn, ms, ...args) => realTimeout(fn, ms === 250 ? 0 : ms, ...args);
  post = () => { hidden = []; return reply({}); };
  press(show()); await new Promise(resolve => realTimeout(resolve, 100)); await settle();
  assert(!rows().some(row => row.firstChild.textContent === "Friendly one"));
  assert.equal(doc.activeElement, dialog);
  sessions.update(() => entries); await settle();
  assert.equal(doc.activeElement.textContent, "Friendly one");
  globalThis.setTimeout = realTimeout;
  post = () => ({ ok: false, status: 403, json: async () => ({}) });
  press(hideButton(rows()[0])); await settle();
  assert(host.textContent.includes("Could not save. Try again."));
  assert.equal(rows().length, 4);
  hidden = [{ id: "only", label: "Only hidden" }];
  sessions.update(() => []); observe(); await settle();
  assert.equal(rows().length, 0); assert(show());
  const older = deferred(), newer = deferred();
  reads.push(older.promise, newer.promise); observe(); observe();
  newer.resolve(reply({ site: { hidden: [{ id: "new", label: "Newest" }] } })); await settle();
  older.resolve(reply({ site: { hidden: [{ id: "old", label: "Older" }] } })); await settle();
  assert(host.textContent.includes("Newest")); assert(!host.textContent.includes("Older"));
  reads.push(Promise.reject(new Error("offline"))); observe(); await settle();
  assert(host.textContent.includes("Newest"));
  reads.push({ ok: false, status: 403, json: async () => ({}) }); observe(); await settle();
  assert.equal(host.firstChild, null);
  hidden = []; observe(); await settle();
  assert.equal(host.firstChild, null);
  FakeNode.prototype.fire = oldFire;
}
main().catch(error => { console.error(error); process.exitCode = 1; });
