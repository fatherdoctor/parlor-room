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
  let latest = []; // What another device left on the server.
  let holdLists = false; // Whether an answer with the latest list waits in `heldLists`.
  const heldLists = [];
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
      if (url === "/api/sessions") {
        const answer = { status: 200, ok: true, json: async () => ({ site: { quickLinks: latest } }) };
        return holdLists ? new Promise(resolve => heldLists.push(() => resolve(answer))) : Promise.resolve(answer);
      }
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
  let signIns = 0;
  answerUpcalls({
    renderSessions: () => { redraws += 1; },
    // As in the page, the way to the sign-in empties the links.
    accessRequired: () => {
      signIns += 1;
      clearLinks();
    },
  });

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
  assert.deepEqual(saves.map(save => save.body), [{ base: [handbook, builds], links: [edited, builds] }]);
  applySiteLinks({ quickLinks: [] });
  assert.equal(ownLinks().length, 2);

  saves[0].reply(422);
  await settle();
  assert.deepEqual(saves[1].body, { base: [handbook, builds], links: [builds, handbook] });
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
  assert.deepEqual(saves[2].body, { base: [builds, handbook], links: [builds, edited] });
  saves[2].reply();
  await settle();
  assert.deepEqual(saves[3].body, { base: [builds, edited], links: [edited, builds] });
  saves[3].reply();
  await settle();
  assert.equal(doc.activeElement, down);
  assert.equal(forms().length, 1);
  assert.equal(host.all(node => node.localName === "b").length, 0);
  assert.equal(host.all(node => node.localName === "strong")[0].textContent, edited.label);

  fire(button("Remove Builds"), "click");
  assert.deepEqual(saves[4].body, { base: [edited, builds], links: [edited] });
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

  // Another device changed the list first: the server refuses, the newest list comes, and the typed text stays.
  const news = { label: "News", url: "https://news.example.com/" };
  const typeInto = async (form, values) => {
    inputs(form).forEach((input, index) => { input.value = values[index]; fire(input, "input"); });
    await settle();
    fire(form, "submit");
    await settle();
  };
  const alert = form => form.all(node => node.getAttribute("role") === "alert")[0].textContent;
  applySiteLinks({ quickLinks: [handbook, builds] });
  await settle();
  latest = [handbook, builds, news];
  await typeInto(forms()[0], ["Wiki", "https://wiki.example.com/"]);
  fire(button("Remove Builds"), "click");
  assert.deepEqual(saves[5].body.base, [handbook, builds]);
  saves[5].reply(409);
  await settle();
  assert.equal(saves.length, 6, "a change made on the old list is not sent again");
  assert.deepEqual(ownLinks().map(row => row.label), ["Handbook", "Builds", "News"]);
  assert.match(alert(forms()[0]), /changed on another device/);
  assert.deepEqual(inputs(forms()[0]).map(input => input.value), ["Wiki", "https://wiki.example.com/"]);
  fire(forms()[0], "submit");
  await settle();
  assert.deepEqual(saves[6].body.links.map(row => row.label), ["Handbook", "Builds", "News", "Wiki"]);
  saves[6].reply();
  await settle();

  // The row that is being changed is gone on the server.
  fire(button("Change Handbook"), "click");
  await settle();
  latest = [builds];
  await typeInto(forms()[0], ["My handbook", handbook.url]);
  saves[7].reply(409);
  await settle();
  assert.deepEqual(ownLinks().map(row => row.label), ["Builds"]);
  const draft = forms().find(form => inputs(form)[0].value === "My handbook");
  assert.ok(draft, "the typed text stays");
  const leave = draft.all(node => node.localName === "button" && node.textContent === "Cancel")[0];
  leave.focus();
  fire(leave, "click");
  await settle();
  assert.equal(doc.activeElement, inputs(forms()[0])[0], "the focus goes to the new link");

  // The same with a full list, which has no form for a new link.
  const full = Array.from({ length: 20 }, (_, index) => ({ label: `Link ${index}`, url: `https://example.com/${index}` }));
  applySiteLinks({ quickLinks: [handbook, ...full.slice(1)] });
  await settle();
  fire(button("Change Handbook"), "click");
  await settle();
  applySiteLinks({ quickLinks: full });
  await settle();
  const last = host.all(node => node.localName === "button" && node.textContent === "Cancel")[0];
  last.focus();
  fire(last, "click");
  await settle();
  assert.equal(doc.activeElement, button("Change Link 0"), "the focus stays in the list");

  // Two answers that come in the wrong order: the one that was asked for last stays.
  const early = performance.now();
  await settle();
  applySiteLinks({ quickLinks: [builds, news] }, performance.now());
  applySiteLinks({ quickLinks: [builds] }, early);
  assert.deepEqual(ownLinks().map(row => row.label), ["Builds", "News"]);

  const labels = () => ownLinks().map(row => row.label);
  const press = async label => {
    fire(button(label), "click");
    await settle();
  };

  // The second press of a double one lands on the next row. A later press there counts.
  const clock = performance.now.bind(performance);
  let ahead = 0;
  Object.defineProperty(performance, "now", { configurable: true, value: () => clock() + ahead });
  applySiteLinks({ quickLinks: [handbook, builds, news] });
  await settle();
  await press("Remove Handbook");
  await press("Remove Builds");
  assert.deepEqual(labels(), ["Builds", "News"], "a double press removes one link");
  ahead = 5000;
  await press("Remove Builds");
  assert.deepEqual(labels(), ["News"]);
  saves.at(-1).reply();
  await settle();
  assert.deepEqual(saves.at(-1).body, { base: [builds, news], links: [news] });
  saves.at(-1).reply();
  await settle();

  // A refusal offers another try only where one can help.
  const note = () => state().note;
  const changeHandbook = async () => {
    await press("Change Handbook");
    await typeInto(forms()[0], ["My handbook", handbook.url]);
  };
  const cancelChange = async () => {
    fire(host.all(node => node.localName === "button" && node.textContent === "Cancel")[0], "click");
    await settle();
  };
  for (const [name, start, fresh, status, act, words, again, leave] of [
    ["the server failed", [handbook, builds], [handbook, builds], 500, () => press("Remove Handbook"), note, true],
    ["the list changed", [handbook, builds], [handbook, builds, news], 409, () => press("Remove Handbook"), note, true],
    ["the removed row is gone", [handbook, builds], [builds], 409, () => press("Remove Handbook"), note, false],
    ["the moved row is gone", [handbook, builds], [builds], 409, () => press("Move Handbook down"), note, false],
    ["the moved row is last by now", [handbook, builds], [builds, handbook], 409, () => press("Move Handbook down"), note, false],
    ["the changed row is gone",[handbook, builds], [builds], 409, changeHandbook, () => alert(forms()[0]), false, cancelChange],
    ["the list is full", full.slice(1), full, 409, () => typeInto(forms()[0], ["Wiki", "https://wiki.example.com/"]),
      () => alert(forms()[0]), false],
  ]) {
    applySiteLinks({ quickLinks: start });
    await settle();
    latest = fresh;
    const before = saves.length;
    await act();
    assert.equal(saves.length, before + 1, name);
    saves.at(-1).reply(status);
    await settle();
    assert.ok(words(), name);
    assert.equal(/again/i.test(words()), again, `${name}: ${words()}`);
    assert.deepEqual(labels(), fresh.map(row => row.label), name);
    await leave?.();
  }

  // After a refused save, a new change waits for the fresh list and is made on it.
  clearLinks();
  applySiteLinks({ quickLinks: [handbook, builds] });
  await settle();
  latest = [handbook, builds, news];
  holdLists = true;
  await press("Remove Handbook");
  saves.at(-1).reply(409);
  await settle();
  const refused = saves.length;
  await press("Move Builds up");
  assert.equal(saves.length, refused, "nothing is sent on the old list");
  holdLists = false;
  heldLists[0]();
  await settle();
  assert.deepEqual(saves.at(-1).body, { base: latest, links: [builds, handbook, news] });
  saves.at(-1).reply();
  await settle();

  // A save without an answer ends. It can have arrived, so the next change also takes the fresh list first.
  const limits = [];
  const startTimer = globalThis.setTimeout;
  globalThis.setTimeout = (callback, ms, ...rest) => ms >= 1000 ? limits.push(callback) : startTimer(callback, ms, ...rest);
  await press("Move Builds down");
  assert.equal(limits.length, 1, "a save has a time limit");
  limits[0]();
  await settle();
  assert.deepEqual(labels(), ["Builds", "Handbook", "News"]);
  await press("Remove News");
  assert.deepEqual(saves.at(-1).body, { base: latest, links: [handbook, builds] });
  saves.at(-1).reply();
  await settle();
  globalThis.setTimeout = startTimer;

  // Signed out: the page asks for the sign-in, and the general failure is not said.
  assert.equal(signIns, 0);
  ahead += 5000; // The removal of News put the focus on this row: a press right after it would not count.
  const answeredSaves = saves.length;
  await press("Remove Handbook");
  assert.equal(saves.length, answeredSaves + 1);
  saves.at(-1).reply(401);
  await settle();
  assert.equal(signIns, 1);
  assert.equal(note(), "");
  assert.deepEqual(ownLinks(), []);
}

checkLinks().catch(error => {
  console.error(error);
  process.exitCode = 1;
});