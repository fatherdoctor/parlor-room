// A change of a setting that no report confirmed in time, or whose request got no answer: the page shows the value of the last snapshot and offers
// "Try again", which takes the choices of now. Made-up offers and no browser. The other answers to a change are in
// tests/test_live_settings.js.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

const load = name => import(pathToFileURL(path.join(web, name)).href);
const old = { id: "old", label: "Old" };
const next = { id: "new", label: "New" };
const plan = { id: "plan", label: "Plan", full_access: false };
const edits = { id: "acceptEdits", label: "Accepts edits", full_access: false };
const MODEL = { model: { id: "models", choices: [old, next] } };
const MODES = { permission_mode: { id: "modes", choices: [plan, edits] } };

test("a change that nobody confirmed shows what is known, and only a press tries it again", async t => {
  const held = { document: globalThis.document, requestAnimationFrame: globalThis.requestAnimationFrame,
    cancelAnimationFrame: globalThis.cancelAnimationFrame, setTimeout: globalThis.setTimeout };
  const doc = fakeDocument([["div", "host"]]);
  doc.activeElement = doc.body;
  let expire;
  Object.assign(globalThis, {
    document: doc, requestAnimationFrame: callback => held.setTimeout(callback, 0), cancelAnimationFrame: clearTimeout,
    // The wait for a report is run by hand.
    setTimeout(callback, delay, ...args) {
      if (delay !== 15000) return held.setTimeout(callback, delay, ...args);
      expire = callback;
      return null;
    },
  });
  FakeNode.prototype.contains = function (node) { return this === node || this.all(child => child === node).length > 0; };
  t.after(() => {
    Object.assign(globalThis, held);
    delete FakeNode.prototype.contains;
  });
  const { html, render } = await load("vendor/preact-htm.js");
  const live = await load("menu/live-settings.js");
  const { getState } = await load("core/store.js");
  const host = doc.getElementById("host");
  const calls = [];
  let respond = async () => "sent";
  live.connectSettings(call => { calls.push(call); return respond(); });

  const ui = () => live.settingsState(getState());
  const line = () => host.all(node => node.getAttribute?.("role") === "status")[0]?.textContent;
  const again = () => host.all(node => node.localName === "button" && node.textContent === "Try again")[0];

  // Draws the page for a new chat, asks for the second choice of `field`, and returns how the chat goes on.
  let chats = 0;
  async function asked(field, value, settingOffers) {
    const session = { id: `chat-${chats += 1}`, context: {} };
    const state = { connection: "connected", context: { [field]: value }, settingOffers };
    const see = async change => {
      Object.assign(state, change);
      live.followSettings(session, state);
      await settle();
    };
    live.startSettingsDetails(session, state, field);
    render(html`<${live.SettingValue} key=${session.id} session=${session.id} field=${field} value="Fallback" />`, host);
    const { id, choices } = live.offerOf(state, field);
    for (const confirmed of field === "permission_mode" ? [false, true] : [false]) {
      live.choose(session.id, field, id, choices[1], confirmed, { detail: 1 });
    }
    await settle();
    assert.equal(calls.length, 1, "the change went out once");
    return see;
  }

  // One table. Each row: the field, its value, the offers, the snapshots before and after the end of the wait, the
  // words of the line, and whether the page offers to try again.
  for (const [name, field, value, offers, during, later, words, offersAgain] of [
    ["no report", "model", "old", MODEL, [], [], /^Still old\..*not confirmed/, true],
    ["reads that bring the old value", "model", "old", MODEL, [{ status: "Connected" }], [], /^Still old\./, true],
    ["the wanted value under its label", "model", "x", { model: { id: "m", choices: [old, next] } },
      [{ context: { model: "New" } }], [], /^Now: New$/, false],
    ["the value was the wanted one already", "model", "renamed", MODEL,
      [{ settingOffers: { model: { id: "m2", choices: [old, { ...next, label: "renamed" }] } } }], [], /^Now: renamed$/, false],
    ["a late report", "model", "old", MODEL, [], [{ context: { model: "new" } }], /^Now: new$/, false],
    ["a change after confirmation", "model", "old", MODEL, [{ context: { model: "new" } },
      { context: { model: "third" } }], [], /^Now: third$/, false],
    ["another device in the wait", "model", "old", MODEL, [{ context: { model: "third" } },
      { context: { model: "fourth" } }], [], /^Still fourth\..*not confirmed/, true],
    ["another device after the wait", "model", "old", MODEL, [], [{ context: { model: "third" } }], /^Now: third$/, false],
    ["a model that is not reported", "model", undefined, MODEL, [], [], /^Not known\..*not confirmed/, true],
    ["permissions that stay", "permission_mode", "plan", MODES, [], [], /^Still Plan\./, true],
    ["permissions that are no longer reported", "permission_mode", "plan", MODES, [{ context: {} }], [],
      /^Not known\. The session took the change\.$/, false],
    ["permissions reported after all", "permission_mode", undefined, MODES, [],
      [{ context: { permission_mode: "acceptEdits" } }], /^Now: Accepts edits$/, false],
  ]) {
    calls.length = 0;
    expire = () => {};
    const see = await asked(field, value, offers);
    for (const change of during) await see(change);
    expire();
    await settle();
    for (const change of later) await see(change);
    assert.match(line(), words, name);
    assert.equal(Boolean(again()), offersAgain, name);
    assert.equal(calls.length, 1, `${name}: nothing is tried again by itself`);
  }

  // A snapshot that omits the model supersedes an older value in the session's context.
  calls.length = 0;
  const session = { id: "snapshot", context: { model: "old" } };
  const state = { connection: "connected", context: { model: "old" }, settingOffers: MODEL };
  live.startSettingsDetails(session, state, "model");
  live.choose(session.id, "model", "models", live.offerOf(state, "model").choices[1], false, { detail: 1 });
  await settle();
  state.context = {};
  live.followSettings(session, state);
  expire();
  assert.equal(ui().notices.model, "Not known. The change was not confirmed.");
  assert.equal(ui().fields.model.value, null);

  // "Try again" on an offer that is newer than the change.
  for (const [name, field, value, offers, fresh, sent, question, words] of [
    ["a model", "model", "old", MODEL, [old, next], "new", null, /^Asked/],
    ["a model that now has full access", "model", "old", MODEL, [old, { ...next, full_access: true }], null, "new", /^$/],
    ["a choice that is gone", "model", "old", MODEL, [old], null, null, /^The choices changed/],
    ["permissions", "permission_mode", "plan", MODES, [plan, edits], null, "acceptEdits", /^$/],
  ]) {
    calls.length = 0;
    const see = await asked(field, value, offers);
    expire();
    await settle();
    calls.length = 0;
    await see({ settingOffers: { [field]: { id: "fresh", choices: fresh } } });
    again().fire("click");
    await settle();
    assert.deepEqual(calls.map(call => [call.offer, call.choice, call.confirmed]), sent ? [["fresh", sent, false]] : [], name);
    assert.deepEqual([ui().question?.offer, ui().question?.choice.id], question ? ["fresh", question] : [undefined, undefined], name);
    assert.match(line(), words, name);
    assert.equal(again(), undefined, `${name}: one press`);
    if (!question) continue;
    live.choose(ui().session, field, "fresh", ui().question.choice, true, { detail: 1 });
    await settle();
    assert.deepEqual(calls.map(call => [call.offer, call.choice, call.confirmed]), [["fresh", question, true]], name);
  }

  // A request that failed or got an unknown answer. Each row: the answer, the field, its value, the offers, a later
  // snapshot, the line before and after it, whether the page still offers to try again then, and what a press sends.
  const lost = async () => { throw new Error("offline"); };
  const strange = async () => "unknown";
  for (const [name, answer, field, value, offers, later, words, after, offersAgain, sent] of [
    ["a lost model change", lost, "model", "old", MODEL, {}, /^Still old\./, /^Still old\./, true, ["new"]],
    ["a strange answer", strange, "model", "old", MODEL, {}, /^Still old\./, /^Still old\./, true, ["new"]],
    ["a model that arrived after all", lost, "model", "old", MODEL, { context: { model: "new" } },
      /^Still old\./, /^Now: new$/, false],
    ["lost permissions ask their question again", lost, "permission_mode", "plan", MODES, {},
      /^Still Plan\./, /^Still Plan\./, true, []],
    ["permissions that were never known", lost, "permission_mode", undefined, MODES, {},
      /^Not known\..*not confirmed/, /^Not known\..*not confirmed/, true, []],
    ["permissions no longer reported", lost, "permission_mode", "plan", MODES, { context: {} },
      /^Still Plan\./, /^Not known\..*not confirmed/, true, []],
  ]) {
    calls.length = 0;
    respond = answer;
    const see = await asked(field, value, offers);
    assert.match(line(), words, name);
    assert.doesNotMatch(host.textContent, /terminal/i, name);
    assert.ok(again(), name);
    await see(later);
    assert.match(line(), after, name);
    assert.equal(Boolean(again()), offersAgain, name);
    assert.equal(calls.length, 1, `${name}: nothing is tried again by itself`);
    if (!offersAgain) continue;
    calls.length = 0;
    respond = async () => "sent";
    again().fire("click");
    await settle();
    assert.deepEqual(calls.map(call => call.choice), sent, name);
    assert.equal(Boolean(ui().question), field === "permission_mode", name);
  }
  respond = async () => "sent";

  // The small list of a wide page draws the note of `settingNote`, so the button is in it.
  calls.length = 0;
  await asked("model", "old", MODEL);
  expire();
  render(html`<p role="status">${live.settingNote(ui(), "model").note}</p>`, host);
  assert.match(line(), /^Still old\./);
  calls.length = 0;
  again().fire("click");
  await settle();
  assert.equal(calls.length, 1, "the button of the list asks too");
});
