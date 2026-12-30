// The model and the permission mode in Connection details, on made-up offers and with no browser. The page with its
// stream is in test_session_details.js.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

test("live settings from snapshots", async t => {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "parlor-live-settings-"));
  t.after(() => fs.rmSync(folder, { recursive: true, force: true }));
  fs.writeFileSync(path.join(folder, "package.json"), '{"type":"module"}');
  for (const name of ["core", "lib", "menu", "vendor"]) {
    fs.cpSync(path.join(web, name), path.join(folder, name), { recursive: true });
  }
  const load = name => import(pathToFileURL(path.join(folder, name)).href);
  const doc = fakeDocument([["div", "settings-value"]]);
  const previousDocument = globalThis.document;
  globalThis.document = doc;
  doc.activeElement = doc.body;
  // Preact runs its effects after a frame. The wait for a report is run by hand.
  globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
  globalThis.cancelAnimationFrame = clearTimeout;
  const schedule = globalThis.setTimeout;
  let expire;
  globalThis.setTimeout = (callback, delay, ...args) => {
    if (delay !== 15000) return schedule(callback, delay, ...args);
    expire = callback;
    return null;
  };
  FakeNode.prototype.focus = function () { doc.activeElement = this; };
  FakeNode.prototype.contains = function (node) {
    return this === node || this.all(child => child === node).length > 0;
  };
  t.after(() => {
    globalThis.document = previousDocument;
    globalThis.setTimeout = schedule;
    delete FakeNode.prototype.focus;
    delete FakeNode.prototype.contains;
  });

  const { html, render } = await load("vendor/preact-htm.js");
  const live = await load("menu/live-settings.js");
  const { me, setMe } = await load("core/me.js");
  const { getState } = await load("core/store.js");
  const host = doc.getElementById("settings-value");
  const session = { id: "chat", context: { model: "Old", permission_mode: "default" } };
  const old = { id: "Old", label: "Old" };
  const next = { id: "new", label: "<b> New </b>" };
  const full = { id: "full", label: "Full", full_access: true };
  const edits = { id: "acceptEdits", label: "Accepts edits", full_access: false };
  const bypass = { id: "bypassPermissions", label: "Bypasses permissions" };
  const offer = { id: "models", choices: [old, next, full] };
  const state = {
    connection: "connected",
    context: { permission_mode: "default" },
    settingOffers: { model: offer, permission_mode: { id: "modes", choices: [edits, bypass] } },
  };
  const buttons = () => host.all(node => node.localName === "button");
  // A choice can have a small line after its label.
  const button = label => buttons().find(node => [node.textContent, node.childNodes[0]?.textContent]
    .some(text => text?.trim() === label));
  const status = () => host.all(node => node.getAttribute("role") === "status")[0]?.textContent;
  async function press(label, detail = 1) {
    const target = button(label);
    assert.ok(target, label);
    target.focus();
    for (const click of target.listeners.click ?? []) click.call(target, { type: "click", target, detail });
    await settle();
  }
  async function snapshot(patch = {}) {
    Object.assign(state, patch);
    live.followSettings(session, state);
    await settle();
  }
  async function draw(field = "model", open = false) {
    live.startSettingsDetails(session, state);
    render(html`<${live.SettingValue} key=${field} session=${session.id} field=${field} value="Fallback" />`, host);
    await settle();
    if (open) await press(buttons()[0].textContent);
  }

  await t.test("no sender and invalid offers", async () => {
    await draw();
    assert.equal(host.textContent, "Old");
    assert.equal(buttons().length, 0);
    live.connectSettings(async () => "sent");
    const bad = [
      ["missing offer", null],
      ["array offer", []],
      ["numeric offer ID", { ...offer, id: 7 }],
      ["blank offer ID", { ...offer, id: " " }],
      ["choices object", { ...offer, choices: {} }],
      ["no choices", { ...offer, choices: [] }],
      ["too many", { ...offer, choices: Array.from({ length: 101 }, (_, id) => ({ id: String(id), label: "X" })) }],
      ["missing choice", { ...offer, choices: [null] }],
      ["blank choice ID", { ...offer, choices: [{ ...next, id: " " }] }],
      ["duplicate choice ID", { ...offer, choices: [old, old] }],
      ["blank label", { ...offer, choices: [{ ...next, label: "\t " }] }],
      ["non-string label", { ...offer, choices: [{ ...next, label: 7 }] }],
      ["long label", { ...offer, choices: [{ ...next, label: "x".repeat(121) }] }],
      ["control in label", { ...offer, choices: [{ ...next, label: "a\u0000b" }] }],
    ];
    for (const [reason, invalid] of bad) {
      assert.equal(live.offerOf({ ...state, settingOffers: { model: invalid } }, "model"), null, reason);
    }
    assert.equal(live.offerOf({ ...state, connection: "stalled" }, "model"), null);
    const owner = me(getState());
    setMe({ ...owner, capabilities: ["read"] });
    assert.equal(live.offerOf(state, "model"), null);
    setMe(owner);
  });

  const calls = [];
  let respond = async () => "sent";
  live.connectSettings(payload => {
    calls.push(payload);
    return respond();
  });

  await t.test("the list shows plain text and the value follows reports", async () => {
    await draw("model", true);
    assert.equal(button("Old").getAttribute("aria-expanded"), "true");
    assert.equal(buttons().filter(node => node.textContent === "Old")[1].getAttribute("aria-current"), "true");
    assert.ok(button("<b> New </b>"));
    assert.equal(host.all(node => node.localName === "b").length, 0);
    await press("<b> New </b>");
    assert.deepEqual(calls, [{ session: "chat", field: "model", offer: "models", choice: "new", confirmed: false }]);
    assert.ok(button("Old"));
    assert.equal(status(), "Asked the session. Waiting for its answer.");
    await press("Full");
    assert.equal(calls.length, 1);
    await snapshot({ context: { model: "new" } });
    assert.equal(status(), "Now: new");
    assert.equal(button("new").getAttribute("aria-expanded"), "false");
    assert.equal(doc.activeElement, button("new"));
  });

  await t.test("working blocks presses and does not queue them", async () => {
    calls.length = 0;
    await snapshot({ status: "The session is busy. Try later." });
    await draw("model", true);
    assert.equal(button("Full").getAttribute("aria-disabled"), "true");
    assert.equal(button("Full").getAttribute("aria-describedby"), "setting-note-model");
    assert.equal(buttons()[0].getAttribute("aria-describedby"), "setting-note-model", "heard when the list opens");
    await press("Full");
    assert.equal(status(), "Wait until the agent finishes.");
    await snapshot({ status: "" });
    assert.equal(calls.length, 0);
    assert.equal(button("Cancel"), undefined);
  });

  await t.test("permissions, full access, and replaced choices", async () => {
    calls.length = 0;
    respond = async () => "refused";
    await snapshot({ context: { permission_mode: "default" } });
    await draw("permission_mode", true);
    await press("Accepts edits");
    assert.equal(doc.activeElement, button("Cancel"));
    assert.match(host.textContent, /Change the permissions to Accepts edits\?/);
    await press("Change to Accepts edits", 2);
    await snapshot({ controls: { active: true } });
    await press("Change to Accepts edits");
    assert.equal(calls.length, 0);
    await snapshot({ controls: null });
    await press("Change to Accepts edits");
    assert.deepEqual(calls.pop(), {
      session: "chat", field: "permission_mode", offer: "modes", choice: "acceptEdits", confirmed: true,
    });

    await press("Bypasses permissions");
    assert.match(host.textContent, /Full access: the agent can then do everything without asking you\./);
    await snapshot({
      settingOffers: { ...state.settingOffers, permission_mode: { id: "new-modes", choices: [edits, bypass] } },
    });
    assert.equal(button("Cancel"), undefined);
    assert.equal(status(), "The choices changed. Look again.");
    assert.equal(doc.activeElement, button("Asks first"));
    assert.equal(calls.length, 0);

    await draw("model", true);
    await press("Full");
    assert.equal(calls.length, 0);
    assert.match(host.textContent, /Full access: .* Change to Full\?/);
    await press("Change to Full");
    assert.deepEqual(calls.pop(), {
      session: "chat", field: "model", offer: "models", choice: "full", confirmed: true,
    });
  });

  await t.test("an answer that comes late, or for another chat, changes nothing", async () => {
    await snapshot({ context: { model: "Old" } });
    const answers = [];
    respond = () => new Promise(resolve => answers.push(resolve));
    await draw("model", true);
    await press("<b> New </b>");
    await snapshot({ context: { model: "new" } });
    await draw("model", true);
    await press("Old");
    answers[0]("refused");
    await settle();
    assert.equal(status(), "Asked the session. Waiting for its answer.", "the second request still waits");
    live.followSettings({ id: "other" }, { ...state, context: { model: "Old" } });
    answers[1]("refused");
    await settle();
    assert.deepEqual(getState()["ui.liveSettings"].notices, {});
  });

  await t.test("the list above a label keeps an answer until somebody saw it", async () => {
    const at = () => live.settingsState(getState());
    const words = { ...edits, description: " Edits  files. " };
    await snapshot({ context: { model: "Old" }, settingOffers: { model: offer, permission_mode: { id: "modes",
      choices: [words, { ...bypass, description: "a\u0000b" }] } } });
    assert.deepEqual(live.offerOf(state, "permission_mode").choices.map(choice => choice.about), ["Edits files.", null]);
    assert.equal(live.offerOf({ ...state, settingOffers: { model: { id: "m", choices: [words] } } }, "model").choices[0].about, null);
    const choose = () => live.choose("chat", "model", "models", live.offerOf(state, "model").choices[1], false, { detail: 1 });
    const note = () => live.settingNote(at(), "model").note;
    let answer;
    respond = () => new Promise(resolve => { answer = resolve; });

    live.openSettingList("model");
    choose();
    live.closeSettingList("model");
    answer("refused");
    await settle();
    live.openSettingList("model");
    assert.equal(note(), "The change was not made.");
    live.closeSettingList("model");
    live.openSettingList("model");
    assert.equal(note(), "", "seen once");

    choose();
    await snapshot({ settingOffers: null });
    assert.equal(at().open, "model", "the list waits for the answer, also without choices");
    answer("other");
    await settle();
    assert.equal(note(), "No answer. Look at the value here or in the terminal.");
    live.closeSettingList("model");
    live.openSettingList("model");
    assert.equal(at().open, null, "nothing to offer");
    assert.equal(live.settingOpens("model"), false);

    await snapshot({ settingOffers: { model: offer } });
    live.openSettingList("model");
    choose();
    live.closeSettingList("model");
    await snapshot({ settingOffers: null });
    assert.equal(live.settingOpens("model"), true, "the label opens while the answer is on its way");
    answer("refused");
    await settle();
    live.openSettingList("model");
    assert.equal(note(), "The change was not made.", "also without choices");
    live.closeSettingList("model");
    assert.equal(live.settingOpens("model"), false);
    await snapshot({ settingOffers: { model: offer } });
  });

  await t.test("an answer that the busy line hides is not seen yet", async () => {
    const note = () => live.settingNote(live.settingsState(getState()), "model").note;
    let answer;
    respond = () => new Promise(resolve => { answer = resolve; });
    await snapshot({ context: { model: "Old" }, settingOffers: { model: offer } });
    live.openSettingList("model");
    live.choose("chat", "model", "models", live.offerOf(state, "model").choices[1], false, { detail: 1 });
    await snapshot({ controls: { active: true } });
    answer("refused");
    await settle();
    assert.equal(note(), "Wait until the agent finishes.");
    live.closeSettingList("model");
    await snapshot({ controls: null });
    live.openSettingList("model");
    assert.equal(note(), "The change was not made.");
    live.closeSettingList("model");
    live.openSettingList("model");
    assert.equal(note(), "", "seen once");
    live.closeSettingList("model");

    // Read first, and busy after that.
    live.openSettingList("model");
    live.choose("chat", "model", "models", live.offerOf(state, "model").choices[1], false, { detail: 1 });
    answer("refused");
    await settle();
    assert.equal(note(), "The change was not made.");
    await snapshot({ controls: { active: true } });
    assert.equal(note(), "Wait until the agent finishes.");
    live.closeSettingList("model");
    await snapshot({ controls: null });
    live.openSettingList("model");
    assert.equal(note(), "", "not a second time");
    live.closeSettingList("model");

    // The same in Connection details, where a press on the value closes the choices.
    await draw("model", true);
    await press("<b> New </b>");
    await snapshot({ controls: { active: true } });
    answer("refused");
    await settle();
    assert.equal(status(), "Wait until the agent finishes.");
    await press("Old");
    await snapshot({ controls: null });
    assert.equal(status(), "The change was not made.");
  });

  await t.test("full access needs its own open question", async () => {
    calls.length = 0;
    respond = async () => "refused";
    await snapshot({ context: { model: "Old", permission_mode: "default" },
      settingOffers: { model: offer, permission_mode: { id: "modes", choices: [edits, bypass] } } });
    const [small, wide] = live.offerOf(state, "permission_mode").choices;
    assert.equal(wide.full_access, true, "it counts as full access without the word");
    const choose = (choice, confirmed, id = "modes", detail = 1) => live.choose("chat", "permission_mode", id, choice, confirmed, { detail });
    live.openSettingList("permission_mode");
    choose(wide, true);
    assert.equal(calls.length, 0, "no question was open");
    choose(small, false);
    choose(wide, true);
    assert.equal(calls.length, 0, "the question was about another choice");
    choose(wide, false);
    assert.equal(calls.length, 0, "the first press only asks");
    choose(wide, true, "old-modes");
    choose({ ...wide, label: "Other" }, true);
    choose(wide, true, "modes", 2);
    live.cancelQuestion(live.settingsState(getState()).question);
    choose(wide, true);
    choose(wide, false);
    live.closeSettingList("permission_mode");
    choose(wide, true);
    live.openSettingList("permission_mode");
    choose(wide, true);
    assert.equal(calls.length, 0, "a question that was closed is gone");
    choose({ ...wide, wider: false }, false);
    assert.equal(live.settingsState(getState()).question, null, "not the choice of the offer");
    choose(wide, false);
    choose(wide, true);
    assert.deepEqual(calls, [{ session: "chat", field: "permission_mode", offer: "modes", choice: "bypassPermissions", confirmed: true }]);
    await settle();
    live.closeSettingList("permission_mode");
  });

  await t.test("each choice says whether it is wider than the permissions of now", async () => {
    calls.length = 0;
    const read = { id: ":read-only", label: "Read only", full_access: false, wider: false };
    const work = { id: ":workspace", label: "Workspace", full_access: false, wider: true };
    const offers = (...choices) => ({ settingOffers: { permission_mode: { id: "modes", choices } } });
    const wider = value => live.offerOf({ ...state, ...offers({ ...read, wider: value }) }, "permission_mode").choices[0].wider;
    assert.deepEqual([undefined, null, 0, "no", true, false].map(wider), [true, true, true, true, true, false],
      "without a clear no it counts as wider");
    assert.equal(live.offerOf({ ...state, settingOffers: { model: { id: "m", choices: [old] } } }, "model").choices[0].wider, false);

    respond = async () => "sent";
    await snapshot({ context: { model: "Old", permission_mode: ":read-only" }, ...offers(read, work) });
    await draw("permission_mode", true);
    await press("Workspace");
    assert.equal(calls.length, 0, "the first press only asks");
    assert.match(host.textContent, /Wider than now\. Change the permissions to Workspace\?/);
    await snapshot(offers(read, { ...work, wider: false }));
    assert.equal(button("Cancel"), undefined, "the question was about something else");
    await draw("permission_mode", true);
    await press("Workspace");
    assert.match(host.textContent, /Change the permissions to Workspace\?/);
    assert.doesNotMatch(host.textContent, /ider than now/);

    // The words are sure only between two built-in profiles; anywhere else only that access may grow.
    const words = (id, raw) => live.widerWords({ id, wider: true }, { raw });
    assert.equal(words(":danger-full-access", ":workspace"), "Wider than now.");
    assert.equal(words(":read-only", "own"), "May give broader access.");
    assert.equal(words("own", ":danger-full-access"), "May give broader access.");
    assert.equal(words("own", "other"), "May give broader access.");

    // The session offers permissions and does not say which it has. An older value of the list of chats does not count.
    session.context.permission_mode = ":danger-full-access";
    await snapshot({ context: { model: "Old" }, ...offers({ ...read, wider: true }, work) });
    await draw("permission_mode", true);
    assert.equal(buttons()[0].textContent, "Not known");
    await press("Read only");
    assert.match(host.textContent, /May give broader access: the present permissions are not known\. Change the permissions/);
    await press("Change to Read only");
    assert.deepEqual(calls.pop(),
      { session: "chat", field: "permission_mode", offer: "modes", choice: ":read-only", confirmed: true });
    assert.equal(status(), "The session took the change. Look at the value here or in the terminal.");
    assert.equal(buttons()[0].textContent, "Not known", "the choice that was sent is not a report");

    // A value that is no longer known is not the report of a change.
    await snapshot({ context: { model: "Old", permission_mode: ":read-only" }, ...offers(read, work) });
    await draw("permission_mode", true);
    await press("Workspace");
    await press("Change to Workspace");
    await snapshot({ context: { model: "Old" }, ...offers({ ...read, wider: true }, work) });
    assert.equal(status(), "Asked the session. Waiting for its answer.");
    await snapshot({ context: { model: "Old", permission_mode: ":workspace" }, ...offers(read, work) });
    assert.equal(status(), "Now: Workspace");

    // The session's own words stand in the place of the general ones.
    const own = { id: "own", label: "Own", full_access: true, wider: true, warning: "It is not known here." };
    await snapshot(offers(read, own));
    await draw("permission_mode", true);
    await press("Own");
    assert.match(host.textContent, /It is not known here\. Change to Own\?/);
    assert.doesNotMatch(host.textContent, /everything without asking/);
    session.context.permission_mode = "default";
  });

  await t.test("answers and timeout leave the reported value alone", async () => {
    await snapshot({ context: { model: "Old" }, settingOffers: { model: offer } });
    for (const [answer, expected] of [
      ["busy", "Wait until the agent finishes."],
      ["refused", "The change was not made."],
      ["other", "No answer. Look at the value here or in the terminal."],
      [new Error("offline"), "No answer. Look at the value here or in the terminal."],
      ["sent", "The session did not report a change. Look in the terminal."],
    ]) {
      respond = async () => {
        if (answer instanceof Error) throw answer;
        return answer;
      };
      await draw("model", true);
      await press("<b> New </b>");
      if (answer === "sent") {
        assert.equal(status(), "Asked the session. Waiting for its answer.");
        expire();
        await settle();
      }
      assert.equal(status(), expected);
      assert.equal(buttons()[0].textContent, "Old");
    }
  });

  await t.test("a tap on the phone bar opens its list, and only while the chat still offers it", async () => {
    calls.length = 0;
    respond = async () => "sent";
    // A sign-out empties the model, so the table starts without an answer left over from an earlier test.
    live.followSettings(null, state);
    const modes = { id: "modes", choices: [edits, bypass] };
    const both = { model: offer, permission_mode: modes };
    const at = () => live.settingsState(getState());
    // One table. Each row: what the session offers, the field a tap asked for, and the field the list opens at.
    const table = [
      [both, "model", "model"],
      [both, "permission_mode", "permission_mode"],
      [both, null, null],
      [{ model: offer }, "model", "model"],
      [{ model: offer }, "permission_mode", null],
      [{ permission_mode: modes }, "model", null],
      [{ permission_mode: modes }, "permission_mode", "permission_mode"],
      [{}, "model", null],
      [{}, "permission_mode", null],
      [null, "model", null],
      [null, null, null],
    ];
    for (const [offers, asked, opens] of table) {
      await snapshot({ context: { model: "Old", permission_mode: "default" }, settingOffers: offers });
      // A list that stands from before does not survive a tap that has nothing to open.
      live.openSettingList("model");
      live.startSettingsDetails(session, state, asked);
      assert.equal(at().open, opens, `${JSON.stringify(offers)} asked ${asked}`);
      assert.equal(at().above, false, "the dialog holds the list, not the page");
      assert.equal(at().question, null, "no question comes along");
    }

    // A question of one chat never goes along to another, also not to a field the other chat offers.
    await snapshot({ context: { model: "Old", permission_mode: "default" }, settingOffers: both });
    live.openSettingList("permission_mode");
    live.choose("chat", "permission_mode", "modes", live.offerOf(state, "permission_mode").choices[1], false, { detail: 1 });
    assert.ok(at().question, "the question of the first chat is open");
    const other = { id: "other", context: { model: "Old", permission_mode: "default" } };
    live.startSettingsDetails(other, state, "permission_mode");
    assert.equal(at().session, "other", "the dialog belongs to the chat that is open now");
    assert.equal(at().question, null, "the confirmation of the first chat is gone");
    assert.equal(at().open, "permission_mode", "the second chat offers it");
    live.startSettingsDetails({ id: "plain" }, { ...state, settingOffers: null }, "model");
    assert.equal(at().open, null, "a chat without the offer opens nothing");

    // An offer withdrawn while a change waits: the list does not stay, and the answer still lands in the dialog.
    let answer;
    respond = () => new Promise(resolve => { answer = resolve; });
    await snapshot({ context: { model: "Old" }, settingOffers: both });
    live.startSettingsDetails(session, state, "model");
    live.choose("chat", "model", "models", live.offerOf(state, "model").choices[1], false, { detail: 1 });
    assert.equal(at().waiting?.field, "model", "the change is on its way");
    await snapshot({ settingOffers: null });
    assert.equal(at().open, null, "the list closes with the offer");
    answer("refused");
    await settle();
    assert.equal(live.settingNote(at(), "model").note, "The change was not made.", "the answer shows in the dialog");

    // A change from the list a tap opened goes out, and the report of the session lands as the new value.
    calls.length = 0;
    respond = async () => "sent";
    await snapshot({ context: { model: "Old" }, settingOffers: both });
    live.startSettingsDetails(session, state, "model");
    live.choose("chat", "model", "models", live.offerOf(state, "model").choices[1], false, { detail: 1 });
    assert.deepEqual(calls, [{ session: "chat", field: "model", offer: "models", choice: "new", confirmed: false }]);
    await snapshot({ context: { model: "new" } });
    assert.equal(live.settingNote(at(), "model").note, "Now: new", "the reported result");

    // Every permission still needs its own confirmation, also from a list a tap opened.
    calls.length = 0;
    respond = async () => "refused";
    const wide = live.offerOf(state, "permission_mode").choices.find(item => item.id === "bypassPermissions");
    await snapshot({ context: { model: "new", permission_mode: "default" }, settingOffers: both });
    live.startSettingsDetails(session, state, "permission_mode");
    live.choose("chat", "permission_mode", "modes", wide, false, { detail: 1 });
    assert.equal(calls.length, 0, "the first press only asks");
    assert.equal(at().question?.choice.id, "bypassPermissions");
    live.cancelQuestion(at().question);
    assert.equal(at().question, null, "cancel leaves the list open");
    assert.equal(at().open, "permission_mode");
    live.choose("chat", "permission_mode", "modes", wide, false, { detail: 1 });
    live.choose("chat", "permission_mode", "modes", wide, true, { detail: 1 });
    assert.deepEqual(calls.pop(),
      { session: "chat", field: "permission_mode", offer: "modes", choice: "bypassPermissions", confirmed: true });
    await settle();
    assert.equal(live.settingNote(at(), "permission_mode").note, "The change was not made.", "the reported result");
  });
});
// The bar of a phone needs a page: a list, the document around it, and the styles its layer adopts. This small stand-in
// has the nodes, the events and the adopted sheets the bar uses, and no layout, so it runs anywhere node runs.
function fakePage() {
  const doc = {
    adoptedStyleSheets: [], activeElement: null, byId: {},
    createElement(tag) { return make(tag); },
    createElementNS(_space, tag) { return make(tag); },
    getElementById(id) { return doc.byId[id] ?? null; },
  };
  const deep = (node, pred) => (pred(node) ? node : node.kids.map(kid => deep(kid, pred)).find(kid => kid)) ?? null;
  const make = tag => {
    const node = {
      tag, ownerDocument: doc, dataset: {}, attrs: {}, kids: [], listeners: {}, textContent: "", className: "", type: "",
      title: "", hidden: false, parent: null,
      append(...items) { for (const item of items) { item.parent = node; node.kids.push(item); } },
      setAttribute(name, value) { node.attrs[name] = value; },
      addEventListener(kind, fn) { (node.listeners[kind] ??= []).push(fn); },
      fire(kind) { for (const fn of node.listeners[kind] ?? []) fn({ type: kind, target: node }); },
      contains(target) { return node === target || node.kids.some(kid => kid.contains(target)); },
      focus() { doc.activeElement = node; },
      replaceChildren(...items) {
        for (const kid of node.kids) kid.parent = null;
        node.kids = items;
        for (const item of items) item.parent = node;
      },
      after(sibling) {
        const parent = node.parent;
        if (parent) { parent.kids.splice(parent.kids.indexOf(node) + 1, 0, sibling); sibling.parent = parent; }
      },
      querySelector(sel) {
        const parts = sel.trim().split(/\s+/);
        const attr = parts[0].match(/^\[data-(\w+)="([^"]*)"\]$/);
        if (attr && parts.length === 2) {
          const anchor = deep(node, kid => kid.dataset[attr[1]] === attr[2]);
          return anchor && deep(anchor, kid => kid.tag === parts[1]);
        }
        return attr ? deep(node, kid => kid.dataset[attr[1]] === attr[2]) : deep(node, kid => kid.tag === parts[0]);
      },
    };
    return node;
  };
  return doc;
}

test("the bar of a phone stands after the list, gives each offered field a target, and a tap passes the field on",
  async () => {
    const { renderContextChips, focusChip, setPhoneOpener, shortModel } =
      await import(pathToFileURL(path.join(__dirname, "../parlor_room/web/menu/session-details.js")).href);
    // The bar and the dialog shorten a known model with this one exported function; a name of another form stays.
    assert.equal(shortModel("claude-opus-5-6"), "Opus 5.6");
    // An offer needs a sender, as on the page (live-settings.js); without one no field is offered.
    const { connectSettings } =
      await import(pathToFileURL(path.join(__dirname, "../parlor_room/web/menu/live-settings.js")).href);
    connectSettings(async () => "sent");
    const hadSheets = global.CSSStyleSheet;
    global.CSSStyleSheet = class { replaceSync() {} };
    try {
      const doc = fakePage();
      const footer = doc.createElement("div");
      const list = doc.createElement("ul");
      footer.append(list);
      const openDetails = { clicks: 0, click() { openDetails.clicks += 1; } };
      doc.byId["open-details"] = openDetails;
      const session = { id: "s", label: "S", send: true };
      const state = {
        connection: "connected",
        context: { model: "claude-opus-5-6", effort: "high", permission_mode: "default" },
        settingOffers: {
          model: { id: "models", choices: [{ id: "a", label: "A" }] },
          permission_mode: { id: "modes", choices: [{ id: "open", label: "Everything", full_access: true }] },
        },
      };
      renderContextChips(list, session, state);
      assert.equal(footer.kids.length, 2, "the bar stands after the list");
      const layer = footer.kids[1];
      assert.equal(layer.className, "phone-context");
      assert.deepEqual(layer.kids.map(node => node.dataset.field), ["model", "permission_mode", "summary"]);
      assert.deepEqual(layer.kids.map(node => node.textContent), ["Opus 5.6", "Asks first", "high"]);
      assert.equal(layer.kids[0].attrs["aria-label"], "Model: Opus 5.6. Change");
      assert.equal(layer.kids[2].attrs["aria-label"], "Session details: high");
      // A tap gives the menu the field it asked for; without a menu the tap falls back to the entry of the dialog.
      const tapped = [];
      setPhoneOpener((field, id) => tapped.push([field, id]));
      for (const target of layer.kids) target.fire("click");
      assert.deepEqual(tapped, [["model", "s"], ["permission_mode", "s"], [null, "s"]]);
      setPhoneOpener(null);
      layer.kids[1].fire("click");
      assert.equal(openDetails.clicks, 1, "the tap falls back to the menu entry");
      // The fact of a field takes the focus again after the list was built.
      doc.activeElement = null;
      focusChip(list, "model");
      assert.equal(doc.activeElement, list.kids[0].kids[0], "the wide row has the focus when it is there");
      // When what the bar says changes, it is built again and keeps the finger's place.
      doc.activeElement = layer.kids[0];
      state.context.model = "claude-sonnet-4-20260101";
      renderContextChips(list, session, state);
      assert.equal(layer.kids[0].textContent, "Sonnet 4");
      assert.equal(doc.activeElement, layer.kids[0], "the target under the finger keeps the focus");
      // An offered permission whose value is unknown still gets its own target on the bar.
      delete state.context.permission_mode;
      renderContextChips(list, session, state);
      assert.equal(layer.kids[1].textContent, "Permissions");
      assert.equal(layer.kids[1].attrs["aria-label"], "Permissions: Not known. Change");
      // The visible word can stay the same while the reported value changes.
      delete state.context.model;
      renderContextChips(list, session, state);
      assert.equal(layer.kids[0].attrs["aria-label"], "Model: Not known. Change");
      state.context.model = "Model";
      renderContextChips(list, session, state);
      assert.equal(layer.kids[0].attrs["aria-label"], "Model: Model. Change");
      delete state.context.model;
      renderContextChips(list, session, state);
      assert.equal(layer.kids[0].attrs["aria-label"], "Model: Not known. Change");
    } finally {
      global.CSSStyleSheet = hadSheets;
      setPhoneOpener(null);
      connectSettings(null);
    }
  });
