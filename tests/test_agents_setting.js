// Settings follows the visible list and only offers Take back for an allowed agent. Each agent is one row that stands open:
// the face and the name on the left, and buttons that carry their words on the right.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { css, web } = require("./web_source.js");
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
  FakeNode.prototype.fire = function (type, detail = 1) {
    const event = { type, detail, target: this, currentTarget: this };
    for (const callback of this.listeners[type] ?? []) callback.call(this, event);
  };
  const entries = [
    { id: "one", label: "Friendly one" },
    { id: "direct", kind: "room", form: "direct", label: "Friendly two", members: [{ id: "two" }],
      given: { room_name: "Moss at home" } },
    { id: "three", label: "Friendly three", host: { id: "h1", label: "Bench", state: "connected" } },
    { id: "unknown", kind: "room", form: "direct", label: "Unknown", members: [] },
    { id: "group", kind: "room", label: "Group", members: [{ id: "one" }] },
  ];
  const sessions = createSlice("sessions", entries), calls = [];
  answerUpcalls({ moveChat: (...args) => calls.push(args) });
  await loadAgents();
  const host = new FakeNode("div");
  render(html`<${AgentsSetting} />`, host); await settle();
  // One row of the list holds an agent, and every part of it is read by its class or its words.
  const rows = () => host.all(node => node.getAttribute("class") === "agents-setting-row");
  const part = (row, name) => row.all(node => (node.getAttribute("class") ?? "").split(" ").includes(name));
  const one = (row, name) => part(row, name)[0] ?? null;
  const nameOf = row => one(row, "agents-setting-name")?.textContent ?? null;
  const chatOf = row => one(row, "agents-setting-chat")?.textContent ?? null;
  const arrows = row => part(row, "agent-move");
  const buttons = row => row.all(node => node.localName === "button" && node.textContent !== "Hide");
  const hideButton = row => row.all(node => node.localName === "button" && node.textContent === "Hide")[0];

  // No triangle to press: every agent stands open, so no row is a details and none holds a summary.
  assert.equal(host.all(node => node.localName === "details").length, 0);
  assert.equal(host.all(node => node.localName === "summary").length, 0);
  assert.deepEqual(rows().map(nameOf), entries.slice(0, 4).map(row => row.label));
  // One table of like cases: the face, the name, the chat name under it, and the words on the buttons of each row.
  for (const [index, name, chat, faces, words] of [
    [0, "Friendly one", null, 1, ["Rename", "Hide", "↑", "↓", "Trophies", "Take back"]],
    [1, "Friendly two", "Moss at home", 1, ["Rename", "Hide", "↑", "↓", "Trophies", "Take back"]],
    [2, "Friendly three", null, 1, ["Rename", "Hide", "↑", "↓"]],
    [3, "Unknown", null, 0, ["Rename", "Hide", "↑", "↓", "Trophies"]],
  ]) {
    const row = rows()[index];
    assert.equal(nameOf(row), name);
    assert.equal(chatOf(row), chat, "the chat name stands below, and only when it is another one");
    assert.equal(part(row, "face").length, faces);
    assert.deepEqual(row.all(node => node.localName === "button").map(button => button.textContent), words);
    // The two arrows keep their signs and take their words from their name and their tool tip.
    const [up, down] = arrows(row);
    assert.deepEqual([up.textContent, up.getAttribute("aria-label"), up.getAttribute("title")], ["↑", "Move up", "Move up"]);
    assert.deepEqual([down.textContent, down.getAttribute("aria-label"), down.getAttribute("title")], ["↓", "Move down", "Move down"]);
  }
  // Every button of a row is a plain button of the look, and the two that open a window say so.
  for (const [index, row] of rows().entries()) {
    const buttons = row.all(node => node.localName === "button");
    assert(buttons.length > 0 && buttons.every(button => button.getAttribute("type") === "button"
      && (button.getAttribute("class") ?? "").split(" ").includes("secondary")));
    assert.deepEqual(buttons.filter(button => button.getAttribute("aria-haspopup") === "dialog").map(button => button.textContent),
      index === 2 ? ["Rename"] : ["Rename", "Trophies"]);
    // The part of Take back stands in its own place in the row, below the buttons of the agent that is allowed.
    const take = one(row, "agents-setting-take");
    assert.equal(take ? take.parentNode === row : index >= 2, true, "the part of Take back stands in the row of its agent");
    assert.equal(one(row, "agents-setting-actions").parentNode, row);
  }
  // The button of Trophies opens the window of its own agent, and the row of an agent of another host has none.
  // The window of the trophies looks for one part of itself by class, so a node answers for that here.
  FakeNode.prototype.querySelector = function (selector) {
    return selector.startsWith(".")
      ? this.all(node => (node.getAttribute("class") ?? "").split(" ").includes(selector.slice(1)))[0] ?? null
      : null;
  };
  const trophies = row => row.all(node => node.localName === "button" && node.textContent === "Trophies")[0] ?? null;
  assert.equal(trophies(rows()[2]), null, "an agent of another host has no button of its own");
  assert(trophies(rows()[0]), "the row of an agent of its own host has a button of Trophies");
  trophies(rows()[0]).focus(); trophies(rows()[0]).fire("click"); await settle();
  const trophyWindow = doc.body.all(node => node.localName === "dialog"
    && (node.getAttribute("class") ?? "").split(" ").includes("trophy-window"))[0];
  assert(trophyWindow.textContent.includes("Trophies of Friendly one"), "the window is of the agent of the row");
  assert(trophyWindow.textContent.includes("Give Friendly one a trophy"));
  delete FakeNode.prototype.querySelector;
  // The one gray line below the title, and the last line of the part.
  assert.deepEqual(host.all(node => (node.getAttribute("class") ?? "").split(" ").includes("dialog-note"))
    .map(node => node.textContent),
  ["The order here is the order in the side menu. A hidden agent keeps its chat.",
    "Hide only takes an agent off your list. To remove it for good, use parlor-room leave at the computer. "
      + "For an agent linked by hand, use parlor-room unlink FOLDER ID or take its row out of the configuration."]);
  // The styles: no sign stands for a word, a wide page keeps the name and the buttons on one line, and a phone stacks
  // them, with the chat name in the gray of the side menu.
  const sheet = css();
  assert(!/\.agents-setting[^{}]*\{[^{}]*font-size:\s*0\b/.test(sheet), "no sign stands for a word");
  assert(/\.agents-setting-row \{\s*display: grid;\s*grid-template-columns: minmax\(0, 1fr\);/.test(sheet),
    "on a phone the buttons stand below the name");
  assert(/@media \(min-width: 44\.0625rem\) \{\s*\.agents-setting-row \{ grid-template-columns: minmax\(0, 1fr\) auto;/.test(sheet),
    "on a wide page the buttons stand beside the name");
  assert(/\.agents-setting-chat \{[^}]*var\(--muted\)/.test(sheet), "the chat name is gray");
  assert(/\.agents-setting-take \{ grid-column: 1 \/ -1; \}/.test(sheet), "the part of Take back stands on a line of its own");
  assert(/\.agents-setting-actions \{ justify-content: end; \}/.test(sheet), "on a wide page the buttons stand at the right");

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
  const show = () => host.all(node => node.localName === "button" && node.textContent === "Show")[0];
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
  // The row is back, and the focus stands on the first button of it, because the row itself cannot take the focus.
  assert(rows().some(row => nameOf(row) === "Friendly one"));
  assert.equal(doc.activeElement.textContent, "Rename");
  assert(rows()[0].all(node => node === doc.activeElement).length, "the button of the focus is in the row of its name");
  // A show that outlasts the row keeps no invented row; a later refresh restores focus.
  hidden = [{ id: "one", label: "Friendly one" }];
  sessions.update(() => entries.filter(row => row.id !== "one")); observe(); await settle();
  connectList(async () => {}, () => {});
  const realTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (fn, ms, ...args) => realTimeout(fn, ms === 250 ? 0 : ms, ...args);
  post = () => { hidden = []; return reply({}); };
  press(show()); await new Promise(resolve => realTimeout(resolve, 100)); await settle();
  assert(!rows().some(row => nameOf(row) === "Friendly one"));
  assert.equal(doc.activeElement, dialog);
  sessions.update(() => entries); await settle();
  assert.equal(doc.activeElement.textContent, "Rename");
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
  // A take back that is done gives the focus to the close button of the dialog. The window of the desktop has none here,
  // so the second one of the dialog takes it, and the part of Take back stands in the row of its agent.
  sessions.update(() => entries); observe(); await settle();
  assert.equal(rows().length, 4);
  const close = new FakeNode("button");
  const asked = doc.querySelector;
  doc.querySelector = selector => (selector === "#settings-dialog .settings-close button" ? close : null);
  const takes = () => rows()[0].all(node => node.localName === "button" && node.textContent === "Take back");
  press(takes()[0]); await settle();
  assert.equal(takes().length, 1, "the first press turns the button into a pair");
  assert.equal(rows()[0].all(node => node.localName === "button" && node.textContent === "Cancel").length, 1);
  press(takes()[0]);
  // The agent is out of the list now, so the page stops asking for it.
  sessions.update(() => entries.filter(entry => entry.id !== "one"));
  await settle();
  assert.equal(doc.activeElement, close);
  doc.querySelector = asked;
  FakeNode.prototype.fire = oldFire;
}
main().catch(error => { console.error(error); process.exitCode = 1; });
