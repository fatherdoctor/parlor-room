// What the trophies window shows first, from both of its entry points: the entry of the three-dot menu of the chat, and
// the button of the row of the agent under Settings. An agent with two trophies opens on the list of its trophies, an
// agent with none on the line that it has none, both with the gift button below them, the focus stays on Close, and the
// gift form is one press away from both. Nothing here is new: the same window and the same two acts. No browser; the
// page files run on the stand-in of tests/test_device_prefs.js.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");
const load = name => import(pathToFileURL(path.join(web, name)).href);

async function main() {
  const doc = fakeDocument([["div", "open-menu"], ["dialog", "settings-dialog"]]);
  globalThis.MutationObserver = class { constructor() {} observe() {} disconnect() {} };
  const reply = data => ({ ok: true, status: 200, json: async () => data });
  Object.assign(globalThis, {
    document: doc, localStorage: memoryStorage(),
    window: { matchMedia: () => new FakeNode("media") },
    requestAnimationFrame: callback => setTimeout(callback, 0), cancelAnimationFrame: clearTimeout,
    fetch: async () => reply({ site: { hidden: [] } }),
  });
  // A press reaches the row the way a click does, with the node it was pressed on. The window looks for one part of
  // itself by class, so a node answers for that here.
  FakeNode.prototype.fire = function (type) {
    const event = { type, detail: 1, target: this, currentTarget: this };
    for (const callback of this.listeners[type] ?? []) callback.call(this, event);
  };
  FakeNode.prototype.querySelector = function (selector) {
    return selector.startsWith(".")
      ? this.all(node => (node.getAttribute("class") ?? "").split(" ").includes(selector.slice(1)))[0] ?? null
      : null;
  };
  const { createSlice } = await load("core/store.js");
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { TrophyEntry } = await load("trophies/window.js");
  const { AgentsSetting } = await load("onboard/agents-setting.js");

  // Two invented agents: Kite has two trophies, and Moss has none.
  const given = (kinds, id) => kinds.map(kind => ({ id: `${id}-${kind}`, kind, why: "Good work.", at: 1797724800 }));
  const agents = [
    { id: "kite", label: "Kite", provider: "claude", trophies: { now: given(["cup", "bug"], "kite"), wins: {} } },
    { id: "moss", label: "Moss", provider: "codex" },
  ];
  createSlice("sessions", agents);
  const openChat = createSlice("activeId", "kite");

  const setting = new FakeNode("div");
  render(html`<${AgentsSetting} />`, setting); await settle();

  const of = (node, word) => node.all(one => (one.getAttribute("class") ?? "").split(" ").includes(word));
  const button = (node, word) => node.all(one => one.localName === "button" && one.textContent === word)[0] ?? null;
  const windowOf = () => doc.body.all(node => node.localName === "dialog"
    && (node.getAttribute("class") ?? "").split(" ").includes("trophy-window"))[0];
  // The two entry points, each of the chat of one agent: the menu of its chat, and its row under Settings.
  const openFrom = async (entry, agent) => {
    if (entry === "menu") {
      openChat.update(() => agent.id);
      const menu = new FakeNode("div");
      render(html`<${TrophyEntry} key=${agent.id} />`, menu);
      button(menu, "Trophies").focus();
      button(menu, "Trophies").fire("click");
    } else {
      const row = setting.all(node => node.getAttribute("class") === "agents-setting-row")
        .find(one => of(one, "agents-setting-name")[0]?.textContent === agent.label);
      assert(row, `${agent.label} has a row under Settings`);
      button(row, "Trophies").fire("click");
    }
    await settle();
    return windowOf();
  };

  // One table of like cases: each entry point with an agent that has two trophies and an agent that has none.
  for (const [entry, agent, held] of [
    ["menu", agents[0], ["Gold Cup", "Bug Catcher"]],
    ["menu", agents[1], []],
    ["settings", agents[0], ["Gold Cup", "Bug Catcher"]],
    ["settings", agents[1], []],
  ]) {
    const [what, win] = [`${entry} on ${agent.label}`, await openFrom(entry, agent)];
    assert(win, `${what}: the window is there`);
    assert(win.textContent.includes(`Trophies of ${agent.label}`), `${what}: the window is of this agent`);
    assert.deepEqual(win.all(node => node.localName === "strong").map(node => node.textContent), held,
      `${what}: it opens on the list of its trophies`);
    if (!held.length) assert(win.textContent.includes(`${agent.label} has no trophy now.`), `${what}: the line that it has none`);
    assert.equal(win.all(node => node.localName === "form").length, 0, `${what}: the gift form is not there first`);
    assert.equal(doc.activeElement, of(win, "trophy-close")[0], `${what}: the focus stays on Close`);
    const gift = button(win, "Give a trophy");
    assert(gift, `${what}: the gift button is there`);
    // It stands below the list, and not above it: the last part of the window, after the list or after the line that
    // says there is none.
    const stood = win.all(() => true);
    assert(stood.indexOf(gift) > stood.indexOf(of(win, held.length ? "trophy-list" : "hint")[0]),
      `${what}: the gift button stands below the list`);
    gift.fire("click"); await settle();
    assert.equal(win.all(node => node.localName === "form").length, 1, `${what}: one press reaches the gift form`);
    assert(win.textContent.includes(`Give ${agent.label} a trophy`), `${what}: the form is of this agent`);
  }

  // The right to give can go away while the window is open: the page asks who is there again when this tab gets the
  // focus (core/me.js). The window then shows the list of this agent, and no gift button and no gift form.
  const win = await openFrom("menu", agents[0]);
  assert(win.textContent.includes("Trophies of Kite"), "the window is of the agent");
  button(win, "Give a trophy").fire("click"); await settle();
  assert.equal(win.all(node => node.localName === "form").length, 1, "an owner has the gift form");
  setMe({ account: "a1", label: "Scout", role: "viewer", capabilities: ["read", "write"], mail: [], devices: [] });
  await settle();
  assert.equal(win.all(node => node.localName === "form").length, 0, "the right gone: no gift form");
  assert.equal(button(win, "Give a trophy"), null, "the right gone: no gift button");
  assert.deepEqual(win.all(node => node.localName === "strong").map(node => node.textContent), ["Gold Cup", "Bug Catcher"],
    "the right gone: the list of the agent stays");
}
main().catch(error => { console.error(error); process.exitCode = 1; });