// The quick links of Settings, with no browser: the saves in their order, a refused one, and an old answer.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

const load = name => import(pathToFileURL(path.join(web, name)).href);
const handbook = { label: "Handbook", url: "https://handbook.example.com/" };
const builds = { label: "Builds", url: "https://builds.example.com/" };

async function checkLinks() {
  const doc = fakeDocument([]);
  const saves = [];
  FakeNode.prototype.focus = function focus() { doc.activeElement = this; };
  FakeNode.prototype.contains = function contains(node) {
    return node === this || this.all(child => child === node).length > 0;
  };
  // As in a browser, a node that is put in another place loses the focus.
  const { insertBefore } = FakeNode.prototype;
  FakeNode.prototype.insertBefore = function insert(node, before) {
    if (node.parentNode && node.contains(doc.activeElement)) doc.activeElement = doc.body;
    return insertBefore.call(this, node, before);
  };
  // Only the form "[a="1"] [b="2"]", which the setting uses to find a button of a row.
  FakeNode.prototype.querySelector = function querySelector(selector) {
    return [...selector.matchAll(/\[([a-z-]+)="([^"]*)"\]/g)].reduce((node, [, name, value]) =>
      node?.all(child => child.getAttribute(name) === value)[0], this) ?? null;
  };
  Object.assign(globalThis, {
    document: doc,
    requestAnimationFrame: callback => setTimeout(callback, 0),
    cancelAnimationFrame: clearTimeout,
    fetch(url, options) {
      assert.equal(url, "/api/settings/links");
      assert.equal(options.method, "POST");
      const body = JSON.parse(options.body);
      return new Promise(resolve => saves.push({
        body,
        reply(status = 200) { resolve({ status, ok: status === 200, json: async () => body }); },
      }));
    },
  });

  const { answerUpcalls } = await load("core/legacy-dom.js");
  const { getState } = await load("core/store.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { LinksSetting, applySiteLinks, clearLinks, ownLinks } = await load("sessions/links.js");
  let redraws = 0;
  answerUpcalls({ renderSessions: () => { redraws += 1; } });

  const host = new FakeNode("div");
  doc.body.append(host);
  applySiteLinks({ quickLinks: [handbook, builds] });
  render(html`<${LinksSetting} />`, host);
  await settle();

  const state = () => getState()["ui.quickLinks"];
  const forms = () => host.all(node => node.localName === "form");
  const inputs = form => form.all(node => node.localName === "input");
  const button = label => host.all(node => node.getAttribute("aria-label") === label)[0];
  // Preact keeps the capital of an event that the stand-in has no "on..." property for.
  const fire = (node, name, extra = {}) => {
    const type = [name, `${name[0].toUpperCase()}${name.slice(1)}`].find(word => node.listeners[word]);
    const event = { type, target: node, currentTarget: node, preventDefault() {}, ...extra };
    for (const callback of node.listeners[type]) callback.call(node, event);
  };

  const original = state();
  fire(button("Change Handbook"), "click");
  await settle();
  const edit = forms()[0];
  const [name] = inputs(edit);
  assert.equal(doc.activeElement, name);
  name.value = " <b>Guide</b> ";
  fire(name, "input");
  await settle();
  applySiteLinks({ quickLinks: [handbook, builds] });
  assert.equal(state(), original);
  assert.equal(inputs(forms()[0])[0], name);
  assert.equal(doc.activeElement, name);

  const edited = { ...handbook, label: "<b>Guide</b>" };
  const askedAt = performance.now();
  fire(edit, "submit");
  fire(edit, "submit");
  await settle();
  fire(button("Move Builds up"), "click");
  await settle();
  assert.deepEqual(ownLinks().map(row => row.label), ["Builds", "Handbook"], "typed text waits for the server");
  assert.deepEqual(saves.map(save => save.body), [{ links: [edited, builds] }]);
  applySiteLinks({ quickLinks: [] });
  assert.equal(ownLinks().length, 2);

  saves[0].reply(422);
  await settle();
  assert.deepEqual(saves[1].body, { links: [builds, handbook] });
  assert.match(edit.all(node => node.getAttribute("role") === "alert")[0].textContent, /^A link needs a name/);
  assert.equal(name.value, " <b>Guide</b> ");
  saves[1].reply();
  await settle();
  applySiteLinks({ quickLinks: [] }, askedAt);
  assert.deepEqual(ownLinks().map(row => row.id), [original.links[1].id, original.links[0].id]);

  // Accepted now. The click right after it keeps the edit, and the focus stays where the user went meanwhile.
  fire(edit, "submit");
  await settle();
  const cancel = edit.all(node => node.localName === "button" && node.textContent === "Cancel")[0];
  fire(cancel, "click");
  const down = button("Move Builds down");
  down.focus();
  fire(down, "click");
  await settle();
  assert.equal(doc.activeElement, down);
  assert.equal(forms().length, 2, "Cancel cannot take back a change that is on its way");
  assert.deepEqual(saves[2].body, { links: [builds, edited] });
  saves[2].reply();
  await settle();
  assert.deepEqual(saves[3].body, { links: [edited, builds] });
  saves[3].reply();
  await settle();
  assert.equal(doc.activeElement, down);
  assert.equal(forms().length, 1);
  assert.equal(host.all(node => node.localName === "b").length, 0);
  assert.equal(host.all(node => node.localName === "strong")[0].textContent, edited.label);

  fire(button("Remove Builds"), "click");
  assert.deepEqual(saves[4].body, { links: [edited] });
  const [typed] = inputs(forms()[0]);
  typed.value = "Private";
  fire(typed, "input");
  await settle();
  clearLinks();
  const cleared = state();
  const drawn = redraws;
  saves[4].reply();
  await settle();
  assert.equal(state(), cleared);
  assert.equal(inputs(forms()[0])[0].value, "", "the next person finds an empty form");
  assert.deepEqual(ownLinks(), []);
  assert.equal(redraws, drawn);
}

checkLinks().catch(error => {
  console.error(error);
  process.exitCode = 1;
});