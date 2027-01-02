// Settings follows the visible list and only offers Remove access for an allowed agent. A row of a chat of another
// computer offers no control that the server would refuse, and the open conversation of such a chat says offline while
// its computer is not connected.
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
  let repair = {};
  const repairs = [];
  let hidden = [], post = null, reads = [];
  const reply = data => ({ ok: true, status: 200, json: async () => data });
  Object.assign(globalThis, { document: doc, localStorage: memoryStorage(),
    window: { matchMedia: () => new FakeNode("media") },
    requestAnimationFrame: callback => setTimeout(callback, 0), cancelAnimationFrame: clearTimeout,
    fetch: async (url, options) => {
      if (url === "/api/agents/powers") {
        repairs.push(JSON.parse(options.body));
        return reply({});
      }
      if (url === "/api/settings/hidden") return post(JSON.parse(options.body));
      if (url === "/api/sessions") return reads.length ? reads.shift() : reply({ site: { hidden } });
      return reply({ agents: [
      { id: "one", label: "One", state: "allowed", can_wake: true, ...repair }, { id: "two", label: "Two", state: "allowed" },
      { id: "three", label: "Three", state: "asks" },
    ] }); },
  });
  const { createSlice } = await load("core/store.js"), { answerUpcalls } = await load("core/legacy-dom.js");
  const { html, render } = await load("vendor/preact-htm.js"), { loadAgents } = await load("onboard/join-card.js");
  const { JoinCard } = await load("onboard/join-card.js");
  const card = new FakeNode("div");
  for (const [state, guide, links] of [["asks", true, 1], ["asks", false, 0], ["taken_back", true, 0]]) {
    const agent = { id: "kite", label: "Kite", program: "agy", state, permission_guide: guide };
    render(html`<${JoinCard} agent=${agent} />`, card);
    const offered = card.all(node => node.localName === "a");
    assert.equal(offered.length, links);
    if (links) assert.match(offered[0].getAttribute("href"), /linking-agents\.md$/);
  }
  render(null, card);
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
  const actions = row => one(row, "agents-setting-actions").all(node => node.localName === "button");
  const hideButton = row => row.all(node => node.localName === "button" && node.textContent === "Hide")[0];

  // No triangle to press: every agent stands open, so no row is a details and none holds a summary.
  assert.equal(host.all(node => node.localName === "details").length, 0);
  assert.equal(host.all(node => node.localName === "summary").length, 0);
  assert.deepEqual(rows().map(nameOf), entries.slice(0, 4).map(row => row.label));
  // The words that a row offers: the text of each button, and the name of each arrow.
  const offered = row => ["Rename", "Hide", "Move up", "Move down", "Trophies"].filter(word =>
    row.all(node => node.localName === "button" && (node.textContent === word || node.getAttribute("aria-label") === word)).length);
  const here = ["Rename", "Hide", "Move up", "Move down", "Trophies"];
  // One table of like cases: the face, the name, the chat name under it, and the words on the buttons of each row. A row of
  // a chat of another computer offers nothing: the server does not hold that chat, so every one of those would fail.
  for (const [index, name, chat, faces, words] of [
    [0, "Friendly one", null, 1, here],
    [1, "Friendly two", "Moss at home", 1, here],
    [2, "Friendly three", null, 1, []],
    [3, "Unknown", null, 0, here],
  ]) {
    const row = rows()[index];
    assert.equal(nameOf(row), name);
    assert.equal(chatOf(row), chat, "the chat name stands below, and only when it is another one");
    assert.equal(part(row, "face").length, faces);
    assert.deepEqual(offered(row), words, "the words on the buttons of the row");
    // The two arrows keep their signs and take their words from their name and their tool tip.
    const [up, down] = arrows(row);
    if (up) assert.deepEqual([up.textContent, up.getAttribute("aria-label"), up.getAttribute("title")], ["↑", "Move up", "Move up"]);
    if (down) assert.deepEqual([down.textContent, down.getAttribute("aria-label"), down.getAttribute("title")], ["↓", "Move down", "Move down"]);
  }
  const note = () => host.all(node => node.getAttribute("class") === "dialog-note").at(-1);
  const said = note().textContent;
  assert.match(said, /Hiding.*list.*Remove access.*page.*rooms/);
  assert.equal(note().all(node => node.localName === "a").length, 0);
  assert.doesNotMatch(host.textContent, /host computer|parlor-room |configuration/i);
  assert.deepEqual(rows().map(row => row.all(node => node.getAttribute("role") === "switch").length), [1, 1, 0, 0]);
  const choices = ["Moss", "Kite"].map((folder, index) => ({ folder, started: 100 + index, pick: String(index) }));
  for (const [action, index] of [["open", 0], ["connect", 0], ["pick", 1], [null, 0]]) {
    repair = { repair: action, can_repair: !!action, choices };
    await loadAgents(); await settle();
    const controls = rows()[0].all(node => node.localName === "button" && !actions(rows()[0]).includes(node)
      && !arrows(rows()[0]).includes(node));
    assert.equal(controls.length, action === "pick" ? 2 : Number(!!action));
    if (!action) continue;
    if (index) assert(controls[index].textContent.includes(choices[index].folder));
    controls[index].fire("click");
    await settle();
    assert.deepEqual(repairs.splice(0), [{ agent: "one", repair: action, ...(index ? { pick: choices[index].pick } : {}) }]);
  }
  // Every button of a row is a plain button of the look, and the ones that open a window say so.
  for (const [index, row] of rows().entries()) {
    const buttons = row.all(node => node.localName === "button");
    assert(buttons.every(button => button.getAttribute("type") === "button"
      && (button.getAttribute("class") ?? "").split(" ").includes("secondary"))
      && (index === 2 || buttons.length > 0), index === 2 ? "a chat of another computer offers no button" : "the row has a button");
    assert.deepEqual(buttons.filter(button => button.getAttribute("aria-haspopup") === "dialog").map(button => button.textContent),
      index === 2 ? [] : ["Rename", "Trophies"]);
  }
  // The button of Trophies opens the window of its own agent on the list of its trophies, and the row of an agent of
  // another host has none. The gift form is one press from the list. The window of the trophies looks for one part of
  // itself by class, so a node answers for that here.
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
  const gift = text => trophyWindow.all(node => node.localName === "button" && node.textContent === text)[0];
  assert(trophyWindow.textContent.includes("Trophies of Friendly one"), "the window is of the agent of the row");
  assert(trophyWindow.textContent.includes("Friendly one has no trophy now"), "the window opens on the list");
  // The gift button stands below the list, and not above it: it is the last part of the window, after the line that
  // says the agent has none.
  const stood = trophyWindow.all(() => true);
  const line = stood.find(node => (node.getAttribute("class") ?? "").split(" ").includes("hint"));
  assert(line && stood.indexOf(gift("Give a trophy")) > stood.indexOf(line), "the gift button stands below the list");
  gift("Give a trophy").fire("click"); await settle();
  assert(trophyWindow.textContent.includes("Give Friendly one a trophy"), "one press reaches the gift form");
  delete FakeNode.prototype.querySelector;
  assert.deepEqual(rows().map(row => actions(row).slice(2).map(button => button.textContent)),
    [["Trophies", "Remove access"], ["Trophies", "Remove access"], [], ["Trophies"]]);
  actions(rows()[0]).at(-1).fire("click"); actions(rows()[1]).at(-1).fire("click");
  await settle();
  const descriptions = rows().slice(0, 2).map(row => actions(row).at(-1).getAttribute("aria-describedby"));
  assert(descriptions[0] && descriptions[1] && descriptions[0] !== descriptions[1]);
  // The arrows of a row move it among the local rows alone: the pair is [the row, the row before the one it goes to], and
  // `null` stands for the end of the group. A chat of another computer is never named, before or after.
  const cases = [[0, 0, "true", null], [0, 1, "false", ["one", "unknown"]],
    [1, 0, "false", ["direct", "one"]], [1, 1, "false", ["direct", null]],
    [3, 1, "true", null], [3, 0, "false", ["unknown", "direct"]]];
  for (const [index, buttonIndex, disabled, expected] of cases) {
    const button = arrows(rows()[index])[buttonIndex];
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
  // The note of a hidden row alone says the same, and holds no command.
  assert.equal(note().textContent, said);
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
  // Removing access gives focus to the Settings close button.
  sessions.update(() => entries); observe(); await settle();
  assert.equal(rows().length, 4);
  const close = new FakeNode("button");
  const asked = doc.querySelector;
  doc.querySelector = selector => (selector === "#settings-dialog .settings-close button" ? close : null);
  press(actions(rows()[0]).at(-1)); await settle();
  const [cancel, confirm] = actions(rows()[0]).slice(3);
  assert.equal(actions(rows()[0]).length, 5, "the first press turns the button into a pair");
  assert.equal(doc.activeElement, cancel);
  press(confirm);
  // The agent is out of the list now, so the page stops asking for it.
  sessions.update(() => entries.filter(entry => entry.id !== "one"));
  await settle();
  assert.equal(doc.activeElement, close);
  doc.querySelector = asked;
  FakeNode.prototype.fire = oldFire;
  // The same chat of another computer in the open conversation: the top bar and the row under the last message take the
  // word of parlor_room/remote/adapter.py for a computer that is not connected as offline, and keep it as their words,
  // while a computer that is connected waits for its session. The kind is what the dot and the row read.
  const { sessionStatus } = await load("messages/ui-messages.js");
  for (const [change, kind, text] of [
    [{ status: "Remote host disconnected", phase: null, send: false, pending: [], events: [] },
      "offline", "Remote host disconnected"],
    [{ status: "Waiting for remote session" }, "connecting", "Waiting for remote session"],
    [{ status: "Connected" }, "ready", "Connected"],
  ]) {
    assert.deepEqual(Array.from(sessionStatus({ connection: "connected", ...change }, "Kite")), [kind, text],
      JSON.stringify(change));
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
