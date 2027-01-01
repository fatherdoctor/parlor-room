const assert = require("node:assert/strict");
const { test } = require("node:test");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");
const load = name => import(pathToFileURL(path.join(web, name)).href);

async function main() {
  const doc = fakeDocument([["dialog", "settings-dialog"]]);
  doc.getElementById("settings-dialog").open = true;
  const agents = ["Rivet", "Moss", "Kite", "Scout", "Juniper", "Pebble"].map(label => ({
    id: label.toLowerCase(), label, state: "allowed", program: "claude", handle: label.toLowerCase(),
  }));
  const preview = {
    version: 1, question: "Project instructions?", answers: ["Add", "Decline"],
    text: "/project/" + "folder".repeat(18) + "\n<!-- exact instructions -->\n",
  };
  const kept = new Map([["kite", "yes"], ["scout", "no"]]);
  const posts = [];
  let fail = false;
  const reply = (data, status = 200) => ({ ok: status === 200, status, json: async () => data });
  Object.assign(globalThis, {
    document: doc, localStorage: memoryStorage(), location: { hash: "" },
    window: { matchMedia: () => new FakeNode("media") },
    MutationObserver: class { observe() {} disconnect() {} },
    requestAnimationFrame: callback => setTimeout(callback, 0), cancelAnimationFrame: clearTimeout,
    fetch: async (url, options) => {
      if (url === "/api/agents") return reply({ agents: agents.map(agent => ({ ...agent })) });
      if (url === "/api/agents/allow" || url === "/api/agents/not-now") {
        const body = JSON.parse(options.body);
        const ids = body.agents?.map(row => row.agent) ?? [body.agent];
        const changed = agents.filter(agent => ids.includes(agent.id));
        changed.forEach(agent => { agent.state = url.endsWith("allow") ? "allowed" : "not_now"; });
        return reply(body.agents ? { agents: changed } : { agent: changed[0] });
      }
      if (url === "/api/sessions") return reply({ site: { hidden: [agents[1]] } });
      if (url.startsWith("/api/agents/rules?")) {
        const agent = new URLSearchParams(url.split("?")[1]).get("agent");
        if (agent === "juniper") return reply({ error: "owner_says_no" }, 403);
        return reply({ ...preview, agent, answer: kept.get(agent) ?? null });
      }
      if (url === "/api/agents/rules") {
        const body = JSON.parse(options.body);
        posts.push(body);
        if (fail) return reply({ error: "rules_unavailable" }, 503);
        kept.set(body.agent, body.answer);
        return reply({ agent: body.agent, answer: body.answer, attention: [] });
      }
      throw new Error(url);
    },
  });
  FakeNode.prototype.onsubmit = null;
  FakeNode.prototype.onclose = null;
  FakeNode.prototype.focus = function () { doc.activeElement = this; };
  FakeNode.prototype.contains = function (node) { return this === node || this.all(part => part === node).length > 0; };
  const { createSlice, getState } = await load("core/store.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { loadAgents, JoinCards } = await load("onboard/join-card.js");
  const { me, setMe } = await load("core/me.js");
  const { AgentsSetting } = await load("onboard/agents-setting.js");
  const listed = agents.filter(agent => agent.id !== "moss");
  const sessions = createSlice("sessions", listed.map(agent =>
    agent.id === "pebble" ? { ...agent, host: { id: "moss" } } : agent));
  await loadAgents();
  const host = new FakeNode("div");
  render(html`<${AgentsSetting} />`, host);
  await settle();
  const rows = () => host.all(node => /^(agents-setting-row|agents-setting-hidden)$/.test(node.getAttribute("class")));
  const buttons = row => row.all(node => node.localName === "button" && preview.answers.includes(node.textContent));
  for (const [index, offered] of [[0, true], [1, false], [2, false], [3, false], [4, false], [5, true]]) {
    const row = rows()[index];
    assert.equal(buttons(row).length, offered ? 2 : 0, row.textContent);
    assert.equal(row.textContent.includes(preview.text), offered);
    if (offered) {
      const block = row.all(node => node.localName === "pre")[0];
      assert.equal(block.textContent, preview.text);
      assert.equal(block.style.whiteSpace, "pre-wrap");
      assert.equal(block.style.overflowWrap, "anywhere");
    }
  }
  for (const index of [3, 4]) assert.match(rows()[index].textContent, /host computer/);
  const click = (node, type = "click", detail = 1) => {
    assert.ok(node);
    for (const callback of node.listeners[type] ?? []) {
      callback.call(node, { type, detail, currentTarget: node, target: node, preventDefault() {} });
    }
  };
  const select = (root, name) => root.all(node => node.localName === "button" && node.textContent === name)[0];
  kept.set("rivet", "yes");
  click(select(rows()[0], preview.answers[1]));
  await settle();
  assert.equal(posts.length, 0, "a saved answer from another browser wins over the open preview");
  assert.equal(buttons(rows()[0]).length, 0);

  fail = true;
  const yes = select(rows()[5], preview.answers[0]);
  click(yes);
  click(yes, "click", 2);
  click(yes);
  await settle();
  assert.equal(posts.length, 1);
  assert.equal(buttons(rows()[5]).length, 0);
  assert.ok(rows()[5].all(node => node.getAttribute("role") === "alert").some(node => node.textContent));
  fail = false;
  click(select(rows()[5], "Review instructions"));
  await settle();
  assert.equal(posts.length, 1);
  assert.equal(buttons(rows()[5]).length, 2);
  click(select(rows()[5], preview.answers[1]));
  await settle();
  assert.equal(kept.get("moss"), "no");
  render(null, host);
  render(html`<${AgentsSetting} />`, host);
  await settle();
  assert.equal(rows().flatMap(buttons).length, 0);

  FakeNode.prototype.remove = function () { this.parentNode?.removeChild(this); };
  FakeNode.prototype.close = function () { this.open = false; click(this, "close"); };
  setMe({ ...me(getState()), mode: "passkey" });
  const join = new FakeNode("div");
  render(html`<${JoinCards} />`, join);
  const modal = () => doc.all(node => node.localName === "dialog" && node.open &&
    node.getAttribute("aria-labelledby") === "join-rules-title")[0];
  for (const [id, action, choice, opens] of [
    ["rivet", "single", "no", true],
    ["kite", "single", "dismiss", true],
    ["scout", "not-now", null, false],
    ["scout", "bulk", null, false],
  ]) {
    location.hash = "";
    kept.delete(id);
    agents.find(agent => agent.id === id).state = "asks";
    if (action === "bulk") {
      agents.find(agent => agent.id === "pebble").state = "asks";
      kept.delete("pebble");
      sessions.update(() => listed.map(agent => ({ ...agent })));
    }
    await loadAgents();
    await settle();
    const count = posts.length;
    if (action === "single") {
      click(join.all(node => node.localName === "form")[0], "submit");
      await settle();
      const dialog = modal();
      assert.ok(dialog);
      assert.equal(dialog.all(node => node.localName === "pre")[0].textContent, preview.text);
      assert.ok(buttons(dialog).every(button => button !== document.activeElement));
      assert.equal(location.hash, "");
      if (choice === "dismiss") dialog.close();
      else click(select(dialog, preview.answers[1]));
    } else {
      click(select(join, action === "bulk" ? "Allow all 2" : "Not now"));
    }
    await settle();
    assert.equal(modal(), undefined);
    assert.equal(location.hash, opens ? `s=${id}` : "");
    assert.equal(posts.length, count + Number(choice === "no"));
    assert.equal(kept.get(id), choice === "no" ? "no" : undefined);
    const expectedState = action === "not-now" ? "not_now" : "allowed";
    assert.equal(agents.find(agent => agent.id === id).state, expectedState);
    if (action === "bulk") {
      assert.equal(agents.find(agent => agent.id === "pebble").state, "allowed");
      assert.equal(kept.get("pebble"), undefined);
      const bulkRows = rows().filter(row => ["Scout", "Pebble"].some(label => row.textContent.startsWith(label)));
      assert.equal(bulkRows.length, 2);
      assert.ok(bulkRows.every(row => buttons(row).length === 2));
    }
  }
}

test("join and Settings use the host’s answer for each agent", main);

const { agentOf, withPage } = require("./test_onboard_page.js");
const browserAvailable = (() => {
  try { require.resolve("playwright"); return true; } catch { return false; }
})();

test("the preview and choices fit on a phone", { skip: !browserAvailable }, async () => {
  const agent = agentOf("Rivet");
  const text = "/project/" + "pictures".repeat(28) + "/AGENTS.md\n<!-- exact instructions -->\n";
  await withPage(async ({ page, list, cardIn, showList, streamOf }) => {
    await page.route("**/api/agents/rules**", route => {
      if (route.request().method() === "POST") {
        const body = route.request().postDataJSON();
        return route.fulfill({ json: { agent: body.agent, answer: body.answer, attention: [] } });
      }
      return route.fulfill({ json: {
        agent: agent.id, version: 1, question: "Project instructions?", text, answers: ["Add", "Decline"], answer: null,
      } });
    });
    await showList();
    await cardIn(list, "Rivet").getByRole("button", { name: "Allow", exact: true }).click();
    const dialog = page.locator("dialog").filter({ has: page.getByRole("heading", { name: /project instructions for Rivet/i }) });
    const block = dialog.locator("pre");
    await block.waitFor();
    assert.equal(await block.textContent(), text);
    assert.ok(await block.evaluate(node => node.scrollWidth <= node.clientWidth));
    assert.ok(await dialog.getByRole("button", { name: "Add" }).isVisible());
    await dialog.getByRole("button", { name: "Decline" }).focus();
    await page.keyboard.press("Enter");
    await dialog.waitFor({ state: "hidden" });
    await streamOf(agent.id);
  }, { width: 360, agents: [agent] });
});
