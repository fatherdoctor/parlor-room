// Settings follows the visible list and only offers Take back for an allowed agent.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");
const load = name => import(pathToFileURL(path.join(web, name)).href);

async function main() {
  const doc = fakeDocument([]);
  Object.assign(globalThis, { document: doc, localStorage: memoryStorage(),
    window: { matchMedia: () => new FakeNode("media") },
    requestAnimationFrame: callback => setTimeout(callback, 0), cancelAnimationFrame: clearTimeout,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ agents: [
      { id: "one", label: "One", state: "allowed" }, { id: "two", label: "Two", state: "allowed" },
      { id: "three", label: "Three", state: "asks" },
    ] }) }),
  });
  const { createSlice } = await load("core/store.js"), { answerUpcalls } = await load("core/legacy-dom.js");
  const { html, render } = await load("vendor/preact-htm.js"), { loadAgents } = await load("onboard/join-card.js");
  const { useSlot } = await load("core/slots.js");
  (await load("onboard/index.js")).init();
  const AgentsSetting = useSlot("settings")[0];
  FakeNode.prototype.focus = function () {};
  const entries = [
    { id: "one", label: "Friendly one" },
    { id: "direct", kind: "room", form: "direct", label: "Friendly two", members: [{ id: "two" }] },
    { id: "three", label: "Friendly three" },
    { id: "unknown", kind: "room", form: "direct", label: "Unknown", members: [] },
    { id: "group", kind: "room", label: "Group", members: [{ id: "one" }] },
  ];
  const sessions = createSlice("sessions", entries), calls = [];
  answerUpcalls({ moveChat: (...args) => calls.push(args) });
  await loadAgents();
  const host = new FakeNode("div");
  render(html`<${AgentsSetting} />`, host); await settle();
  const rows = () => host.all(node => node.localName === "details");
  const buttons = row => row.all(node => node.localName === "button");
  assert.deepEqual(rows().map(row => row.firstChild.textContent), entries.slice(0, 4).map(row => row.label));
  assert.deepEqual(rows().map(row => buttons(row).slice(3).map(button => button.textContent)),
    [["Take back"], ["Take back"], [], []]);
  buttons(rows()[0])[3].fire("click"); buttons(rows()[1])[3].fire("click");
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
  sessions.update(() => []); await settle();
  assert.equal(host.firstChild, null);
}
main().catch(error => { console.error(error); process.exitCode = 1; });
