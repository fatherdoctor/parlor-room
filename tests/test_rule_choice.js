// The browser cases need Playwright and Chromium; without them they are skipped. Set CHROMIUM_PATH to use a system browser.
// Set SHOTS to an existing folder to save the review pictures of the choice after Allow and of the rows in Settings.
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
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
    version: 1, program: "claude", question: "Project instructions?", answers: ["Add", "Decline"],
    text: "/project/" + "folder".repeat(18) + "\n<!-- exact instructions -->\n",
  };
  const kept = new Map([["kite", "yes"], ["scout", "no"]]);
  const posts = [];
  let fail = false;
  let refused = [];
  let attention = [];
  const changedText = preview.text + "Changed on the host.\n";
  let changed = false;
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
        return reply({ ...preview, agent, attention: agent === "moss" ? attention : [], answer: kept.get(agent) ?? null,
          text: changed && agent === "scout" ? changedText : preview.text });
      }
      if (url === "/api/agents/rules") {
        const body = JSON.parse(options.body);
        posts.push(body);
        if (fail) return reply({ error: "rules_unavailable" }, 503);
        if (body.agent === "moss") {
          attention = refused;
          if (attention.length) return reply({ agent: body.agent, answer: null, attention });
        }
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
  doc.body.append(host);
  render(html`<${AgentsSetting} />`, host);
  await settle();
  const rows = () => host.all(node => /^(agents-setting-row|agents-setting-hidden)$/.test(node.getAttribute("class")));
  const click = (node, type = "click", detail = 1) => {
    assert.ok(node);
    for (const callback of node.listeners[type] ?? []) {
      callback.call(node, { type, detail, currentTarget: node, target: node, preventDefault() {} });
    }
  };
  FakeNode.prototype.remove = function () { this.parentNode?.removeChild(this); };
  FakeNode.prototype.close = function () { this.open = false; click(this, "close"); };
  const modal = () => doc.all(node => node.localName === "dialog" && node.open &&
    node !== doc.getElementById("settings-dialog"))[0];
  const select = (root, name) => root.all(node => node.localName === "button" && node.textContent === name)[0];
  const add = root => select(root, "Add note");
  for (const [index, offered, remote] of [
    [0, true, false], [1, false, false], [2, false, false],
    [3, false, true], [4, false, true], [5, true, false],
  ]) {
    const row = rows()[index];
    assert.equal(Boolean(add(row)), offered, row.textContent);
    assert.equal(row.textContent.includes(preview.text), false);
    assert.equal(row.textContent.includes("host computer"), remote);
  }

  for (const [index, change, needsReview] of [
    [0, () => kept.set("rivet", "yes"), false],
    [2, () => { changed = true; }, true],
  ]) {
    click(add(rows()[index]) ?? select(rows()[index], "Review instructions"));
    await settle();
    change();
    click(add(modal()));
    await settle();
    assert.equal(posts.length, 0, "a stale preview cannot write");
    if (needsReview) {
      click(select(modal(), "Review instructions"));
      await settle();
      assert.equal(modal().all(node => node.localName === "pre")[0].textContent, changedText);
      click(select(modal(), "Close"));
      await settle();
    } else {
      assert.equal(modal(), undefined);
      assert.equal(add(rows()[index]), undefined);
    }
  }

  fail = true;
  click(add(rows()[5]));
  await settle();
  const yes = add(modal());
  click(yes);
  click(yes, "click", 2);
  click(yes);
  await settle();
  assert.equal(posts.length, 1);
  assert.ok(modal().all(node => node.getAttribute("role") === "alert").some(node => node.textContent));
  click(select(modal(), "Close"));
  await settle();
  assert.ok(rows()[5].all(node => node.getAttribute("role") === "alert").some(node => node.textContent));
  fail = false;
  click(select(rows()[5], "Review instructions"));
  await settle();
  assert.equal(posts.length, 1);
  const cases = [
    ["/project/notes", "occupied", /exist/i],
    ["/project/settings", "link", /link/i],
  ];
  refused = cases.map(([path, code]) => ({ path, code }));
  click(add(modal()));
  await settle();
  for (const place of ["dialog", "settings"]) {
    if (place === "settings") {
      click(select(modal(), "Close"));
      await settle();
      render(null, host);
      render(html`<${AgentsSetting} />`, host);
      await settle();
    }
    const root = place === "dialog" ? modal() : rows()[5];
    assert.match(root.textContent, /not added/i);
    for (const [path, , reason] of cases) {
      const item = root.all(node => node.localName === "li" && node.textContent.includes(path))[0];
      assert.match(item.textContent, reason);
    }
    assert.ok(add(root));
  }
  click(add(rows()[5]));
  await settle();
  kept.set("moss", "yes");
  attention = [];
  click(add(modal()));
  await settle();
  assert.equal(modal(), undefined);
  assert.equal(add(rows()[5]), undefined);
  assert.doesNotMatch(rows()[5].textContent, /not added/i);
  kept.delete("moss");
  render(null, host);
  render(html`<${AgentsSetting} />`, host);
  await settle();
  refused = [];
  click(add(rows()[5]));
  await settle();
  click(add(modal()));
  await settle();
  assert.equal(kept.get("moss"), "yes");
  assert.match(modal().all(node => node.getAttribute("role") === "status")[0].textContent, /new session/i);
  click(select(modal(), "Close"));
  await settle();
  render(null, host);
  render(html`<${AgentsSetting} />`, host);
  await settle();
  assert.equal(add(rows()[5]), undefined);
  assert.ok(select(rows()[2], "Review instructions"));

  setMe({ ...me(getState()), mode: "passkey" });
  const join = new FakeNode("div");
  render(html`<${JoinCards} />`, join);
  for (const [id, action, choice, opens] of [
    ["rivet", "single", "Not now", true],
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
      assert.equal(location.hash, "");
      assert.notEqual(add(dialog), document.activeElement);
      if (choice === "dismiss") dialog.close();
      else click(select(dialog, choice));
    } else {
      click(select(join, action === "bulk" ? "Allow all 2" : "Not now"));
    }
    await settle();
    assert.equal(modal(), undefined);
    assert.equal(location.hash, opens ? `s=${id}` : "");
    const declined = choice === "Not now";
    assert.equal(posts.length, count + Number(declined));
    assert.equal(kept.get(id), declined ? "no" : undefined);
    assert.equal(agents.find(agent => agent.id === id).state, action === "not-now" ? "not_now" : "allowed");
    if (opens || action === "bulk") {
      const labels = action === "bulk" ? ["Scout", "Pebble"] : [agents.find(agent => agent.id === id).label];
      for (const label of labels) {
        const row = rows().find(row => row.textContent.startsWith(label));
        assert.equal(Boolean(add(row)), !declined);
      }
    }
  }
}

test("join and Settings use the host’s answer for each agent", main);

const { agentOf, allowedOf, withPage } = require("./test_onboard_page.js");
// Loaded before the first test puts its stand-ins on the globals.
const browserAvailable = (() => {
  try { require("playwright"); return true; } catch { return false; }
})();

// The words that the server sends, for an invented folder with a long path.
function serverPreviews(folder, programs) {
  return JSON.parse(execFileSync("python3", ["-I", "-B", "-c", [
    "import json, os, sys, tempfile",
    "from dataclasses import asdict",
    "sys.path.insert(0, sys.argv[1])",
    "from parlor_room.onboard import agent_rules",
    "with tempfile.TemporaryDirectory() as made:",
    "    real = os.path.realpath(made)",
    "    found = {name: asdict(agent_rules.preview(name, real)) for name in sys.argv[3:]}",
    "print(json.dumps(found).replace(real, sys.argv[2]))",
  ].join("\n"), path.join(__dirname, ".."), folder, ...programs], { encoding: "utf8" }));
}

for (const [view, width] of [["phone", 360], ["desktop", 1280]]) {
  test(`the choice after Allow and in Settings on a ${view}`, { skip: !browserAvailable }, async () => {
    const previews = serverPreviews(`/project/${"pictures".repeat(14)}`, ["claude", "codex"]);
    const agents = [agentOf("Rivet"), allowedOf("Moss", { program: "codex" }), allowedOf("Kite")];
    const programs = new Map(agents.map(({ id, program }) => [id, program]));
    const answers = new Map();
    await withPage(async ({ page, list, cardIn, showList, streamOf, hasFocus }) => {
      await page.route("**/api/agents/rules**", async route => {
        if (route.request().method() === "POST") {
          const body = route.request().postDataJSON();
          // A real answer takes a moment; the page has to wait for it.
          await new Promise(done => setTimeout(done, 300));
          answers.set(body.agent, body.answer);
          return route.fulfill({ json: { agent: body.agent, answer: body.answer, attention: [] } });
        }
        const id = new URL(route.request().url()).searchParams.get("agent");
        return route.fulfill({ json: { agent: id, ...previews[programs.get(id)], answer: answers.get(id) ?? null } });
      });
      const shot = (name, target = page) => process.env.SHOTS &&
        target.screenshot({ path: path.join(process.env.SHOTS, `rule-choice-${name}-${view}.png`) });
      // By its own title: in Settings this dialog stands inside the open dialog of the settings.
      const dialog = page.getByRole("dialog", { name: /^Tell .+ about Parlor\?$/ });
      const addNote = place => place.getByRole("button", { name: "Add note", exact: true });
      const inspect = async ({ text, additions }) => {
        const disclosure = dialog.locator("summary");
        const block = dialog.locator("pre");
        assert.equal(await block.isVisible(), false);
        assert.equal(await hasFocus(addNote(dialog)), false);
        await disclosure.focus();
        await page.keyboard.press("Enter");
        await block.waitFor();
        assert.equal(await block.textContent(), text);
        for (const { path: destination } of additions) assert.ok(text.includes(destination));
        assert.ok(await block.evaluate(node => node.scrollWidth <= node.clientWidth));
        assert.ok((await dialog.boundingBox()).width <= Math.min(480, width - 32));
      };

      await showList();
      await cardIn(list, "Rivet").getByRole("button", { name: "Allow", exact: true }).click();
      await dialog.waitFor();
      await shot("after-allow-collapsed");
      assert.equal(previews.claude.additions.length, 2);
      await inspect(previews.claude);
      const { height } = page.viewportSize();
      if (process.env.SHOTS) {
        await page.setViewportSize({ width, height: 1500 });
        await shot("after-allow-expanded", dialog);
        await page.setViewportSize({ width, height });
      }
      await dialog.getByRole("button", { name: "Not now", exact: true }).focus();
      await page.keyboard.press("Enter");
      await dialog.waitFor({ state: "hidden" });
      await streamOf("claude-rivet");
      assert.deepEqual([...answers.values()], ["no"]);

      const openSettings = async () => {
        if (!await page.locator("#rail-settings").isVisible()) await page.locator("#open-sessions").click();
        await page.locator("#rail-settings").click();
        const settings = page.locator("#settings-dialog");
        if (view === "desktop") await settings.getByRole("button", { name: "Agents", exact: true }).click();
        return label => settings.locator(".agents-setting-row").filter({ hasText: label });
      };
      await page.reload();
      await page.waitForFunction(() => document.documentElement.dataset.look);
      await list.getByText("Kite").first().waitFor({ state: "attached" });
      const row = await openSettings();
      await row("Rivet").getByRole("button", { name: "Review instructions" }).waitFor();
      assert.equal(await addNote(row("Rivet")).count(), 0);
      assert.equal(await row("Rivet").locator("pre").count(), 0);
      await addNote(row("Moss")).scrollIntoViewIfNeeded();
      await shot("settings");
      await addNote(row("Moss")).click();
      await dialog.waitFor();
      await inspect(previews.codex);
      await shot("short-block", dialog);
      await page.keyboard.press("Escape");
      await dialog.waitFor({ state: "hidden" });
      assert.equal(await hasFocus(addNote(row("Moss"))), true);
      assert.deepEqual([...answers.values()], ["no"]);
      await addNote(row("Moss")).click();
      await addNote(dialog).click();
      const result = page.getByRole("dialog").filter({ has: page.getByRole("status").filter({ hasText: /new session/i }) });
      await result.last().getByRole("button", { name: "Close", exact: true }).click();
      await dialog.waitFor({ state: "hidden" });
      assert.deepEqual([...answers.values()], ["no", "yes"]);
      await page.reload();
      await page.waitForFunction(() => document.documentElement.dataset.look);
      await list.getByText("Kite").first().waitFor({ state: "attached" });
      const reloaded = await openSettings();
      await reloaded("Rivet").getByRole("button", { name: "Review instructions" }).waitFor();
      assert.equal(await addNote(reloaded("Rivet")).count(), 0);
      assert.equal(await addNote(reloaded("Moss")).count(), 0);
    // With a chat open, as a phone with more than one chat otherwise starts on its list.
    }, { width, agents, start: "#s=demo" });
  });
}
