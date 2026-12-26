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
  let beforeList = async () => {}; // Holds or breaks the answer with the latest list.
  // The clock of the page can jump, and a long limit ends only when a test calls it.
  const limits = [];
  const realTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (callback, ms, ...rest) => {
    if (!(ms >= 5000)) return realTimeout(callback, ms, ...rest);
    limits.push(callback);
    return undefined;
  };
  const realNow = performance.now.bind(performance);
  let jumped = 0;
  Object.defineProperty(performance, "now", { configurable: true, value: () => realNow() + jumped });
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
        return beforeList().then(() => ({ status: 200, ok: true, json: async () => ({ site: { quickLinks: latest } }) }));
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
  let looks = 0; // The session list asks the server, and asks for a sign-in when it is refused.
  answerUpcalls({ renderSessions: () => { redraws += 1; }, refreshSessionSummaries: async () => { looks += 1; } });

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
  const start = async links => {
    jumped += 5000;
    applySiteLinks({ quickLinks: links });
    await settle();
  };
  const press = async label => {
    fire(button(label), "click");
    await settle();
  };
  const answerLast = async status => {
    saves.at(-1).reply(status);
    await settle();
  };

  // A double press removes one link, and a later press the next one.
  await start([handbook, builds, news]);
  await press("Remove Handbook");
  await press("Remove Builds");
  assert.deepEqual(labels(), ["Builds", "News"], "the second press does nothing");
  await answerLast();
  jumped += 5000;
  await press("Remove Builds");
  assert.deepEqual(labels(), ["News"]);
  await answerLast();

  // Each failed save brings the row back and says why.
  for (const [why, fail, words] of [
    ["the server failed", () => answerLast(500), /try again/i],
    ["signed out", () => answerLast(401), /sign in/i],
    ["no answer in time", async () => { limits.at(-1)(); await settle(); }, /no answer/i],
  ]) {
    await start([handbook, builds]);
    looks = 0;
    await press("Remove Builds");
    await fail();
    assert.deepEqual(labels(), ["Handbook", "Builds"], why);
    assert.match(state().note, words, why);
    assert.equal(looks, 1, `${why}: the session list asks the server`);
  }

  // After a 409 the next change is made on the latest list, also when that list is slow or fails at first.
  let open;
  const gate = new Promise(resolve => { open = resolve; });
  for (const [why, first] of [["slow", () => gate], ["broken", () => Promise.reject(new TypeError("Offline"))]]) {
    await start([handbook, builds]);
    latest = [news, handbook, builds];
    beforeList = first;
    await press("Remove Builds");
    await answerLast(409);
    beforeList = async () => {};
    jumped += 5000;
    const sent = saves.length;
    await press("Remove Handbook");
    open();
    await settle();
    assert.equal(saves.length, sent + 1, why);
    assert.deepEqual(saves.at(-1).body, { base: latest, links: [news, builds] }, why);
    await answerLast();
  }

  // Trying again cannot help here, whether the page knows the latest list already or a 409 brings it.
  for (const [why, change, before, after] of [
    ["the row is gone", "Change Handbook", [handbook, builds], [builds]],
    ["the list is full", "", full.slice(1), full],
  ]) {
    for (const refused of [false, true]) {
      await start(before);
      if (change) await press(change);
      const type = async (form, values) => {
        inputs(form).forEach((input, index) => { input.value = values[index]; fire(input, "input"); });
        await settle();
      };
      await type(forms()[0], ["Draft", "https://draft.example.com/"]);
      const typedForm = () => forms().find(form => inputs(form)[0].value === "Draft");
      latest = after;
      if (!refused) await start(after);
      const sent = saves.length;
      fire(typedForm(), "submit");
      await settle();
      if (refused) await answerLast(409);
      assert.equal(saves.length, sent + Number(refused), why);
      assert.ok(alert(typedForm()), why);
      assert.doesNotMatch(alert(typedForm()), /again/i, why);
      if (change) fire(typedForm().all(node => node.localName === "button" && node.textContent === "Cancel")[0], "click");
      else await type(typedForm(), ["", ""]);
      await settle();
    }
  }
}

checkLinks().catch(error => {
  console.error(error);
  process.exitCode = 1;
});