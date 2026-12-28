// Settings, "Devices": signing out the device in use asks once, keeps the passkey in passkey mode, keeps link-mode
// words in link mode, and drops drafts and transcripts only after the server answered.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { declarations, web } = require("./web_source.js");

const load = name => import(pathToFileURL(path.join(web, name)).href);

const HERE = { id: "here", issued: 1764763200, last_used_day: "2026-12-27", name: "Linux computer", kind: "computer", passkey: "p1", this: true, this_device: true };
const PASSKEY = { id: "p1", label: "Laptop", syncs: false, last_used_day: "2026-12-27", kind: "computer", this: true };

test("sign out of the device in use lives in Devices, asks once, and clears page state after the answer", async () => {
  const steps = [];
  let answer = { status: 200, body: { ok: true } };
  let focused = null;
  FakeNode.prototype.focus = function focus() { focused = this; };
  FakeNode.prototype.close = function close() { this.open = false; };
  const storage = memoryStorage([["parlor-room:room-post:desk", "{\"draft\":\"Invented room text\"}"]]);
  storage.clear = () => { steps.push("storage"); storage.values.clear(); };
  const doc = fakeDocument([]);
  doc.createElementNS = (_space, tag) => new FakeNode(tag);
  Object.assign(globalThis, {
    document: doc, localStorage: memoryStorage(), sessionStorage: storage,
    window: {
      matchMedia: () => new FakeNode("media"),
      history: { replaceState: (_state, _title, url) => steps.push(`address ${url}`) },
      location: { pathname: "/", reload: () => steps.push("reload") },
    },
    fetch: async (url, options) => {
      steps.push(`${options.method} ${url} ${options.body}`);
      if (!answer) throw new TypeError("No connection");
      return { ok: answer.status === 200, status: answer.status, json: async () => answer.body };
    },
  });
  globalThis.requestAnimationFrame ??= callback => setTimeout(callback, 0);
  globalThis.cancelAnimationFrame ??= clearTimeout;

  const { answerUpcalls } = await load("core/legacy-dom.js");
  answerUpcalls({ endSession: () => steps.push("end"), accessRequired: () => steps.push("the texts are offered") });
  const { me, setMe } = await load("core/me.js");
  const { getState } = await load("core/store.js");
  const access = await load("access/index.js");
  const { mountSettings } = await load("settings/dialogs.js");

  access.init();
  setMe({ ...me(getState()), account: "kite", label: "Kite", role: "viewer", capabilities: ["read"], mode: "link", devices: [HERE], passkeys: [] });
  mountSettings();
  await settle();

  const dialog = doc.getElementById("settings-dialog");
  const buttons = () => dialog.all(node => node.localName === "button").map(node => node.textContent.trim());
  const press = async (words, detail = 1) => {
    const [button] = dialog.all(node => node.localName === "button" && node.textContent.trim() === words);
    assert(button, `no button "${words}"`);
    for (const callback of button.listeners.click) callback.call(button, { type: "click", target: button, detail });
    await settle();
  };
  const signedOut = [
    "POST /api/logout {}", "end", "storage", "address /", "reload",
  ];

  // The separate "This device" section is gone; sign-out lives in Devices on the "You are here" box.
  assert.doesNotMatch(dialog.textContent, /This device/);
  assert.match(dialog.textContent, /You are here/);
  assert.deepEqual(buttons(), ["Sign out", "Done"]);
  assert.equal(focused, null, "drawing the dialog moves no focus");

  // The question comes first, and Cancel asks the server nothing.
  await press("Sign out");
  assert.deepEqual(buttons(), ["Cancel", "Sign out", "Done"]);
  assert.match(dialog.textContent, /Sign out this device\?/);
  assert.equal(focused.textContent, "Cancel");
  await press("Cancel");
  assert.deepEqual(buttons(), ["Sign out", "Done"]);
  assert.equal(focused.textContent, "Sign out");
  assert.deepEqual(steps, []);

  // The second press of a double click does not answer the question.
  await press("Sign out");
  await press("Sign out", 2);
  assert.deepEqual(steps, []);

  // With no answer, or a refusal, the page says so, keeps what it has and can try again.
  for (const failed of [null, { status: 503, body: { error: "Invented" } }]) {
    answer = failed;
    await press("Sign out");
    assert.deepEqual(steps.splice(0), ["POST /api/logout {}"]);
    assert.match(dialog.textContent, /Could not sign out/);
    assert.equal(storage.values.size, 1);
  }

  // After the answer the page drops everything: no draft for recovery, no stored post, no open chat in the address.
  answer = { status: 200, body: { ok: true } };
  dialog.open = true;
  await press("Sign out");
  assert.deepEqual(steps.splice(0), signedOut);
  assert.equal(storage.values.size, 0);
  assert.equal(dialog.open, false);
  await press("Sign out");
  assert.deepEqual(steps, [], "one sign-out sends one request");

  // A device that has no cookie any more is signed out, so it ends at the same screen.
  doc.body.replaceChildren();
  answer = { status: 401, body: { error: "Invented" } };
  mountSettings();
  await settle();
  const again = doc.getElementById("settings-dialog");
  const pressIn = async (root, words) => {
    const [button] = root.all(node => node.localName === "button" && node.textContent.trim() === words);
    assert(button, `no button "${words}"`);
    for (const callback of button.listeners.click) callback.call(button, { type: "click", target: button, detail: 1 });
    await settle();
  };
  await pressIn(again, "Sign out");
  await pressIn(again, "Sign out");
  assert.deepEqual(steps, signedOut);

  // The question names what signs in again on this site: passkey vs link mode.
  for (const [mode, passkeys, named, other] of [
    [undefined, [], /access link/, /passkey/],
    ["link", [], /access link/, /passkey/],
    ["passkey", [PASSKEY], /You sign in again with your passkey\./, /access link/],
  ]) {
    doc.body.replaceChildren();
    setMe({ ...me(getState()), mode, devices: [HERE], passkeys });
    mountSettings();
    await settle();
    const asked = doc.getElementById("settings-dialog");
    await pressIn(asked, "Sign out");
    const label = String(mode);
    const askBox = asked.all(node => node.getAttribute("class") === "ask")[0];
    assert(askBox, label);
    assert.match(askBox.textContent, named, label);
    assert.doesNotMatch(askBox.textContent, other, label);
  }
});

// The sign-in screen itself, called as the button calls it: no draft and no transcript is left.
test("the sign-in screen holds no draft and no transcript", () => {
  const nothing = () => {};
  const nodes = {};
  const box = () => ({ textContent: "", hidden: false, value: "", children: [],
    replaceChildren(...children) { this.children = children; } });
  const recovered = [];
  let ownLinks = [{ label: "Handbook", url: "https://example.com/" }];
  const env = {
    states: new Map([["demo", { draft: "Invented draft", events: [{ text: "Invented transcript" }],
      recoveredDrafts: ["Invented older draft"] }]]),
    sessions: [{ id: "demo" }], active: { id: "demo" }, quickLinks: [], displayedRecovery: ["Invented older draft"],
    message: { ...box(), value: "Invented draft" }, events: { ...box(), children: ["Invented transcript"] },
    approvals: { ...box(), children: ["Invented approval"] }, drawer: { close: nothing }, stopButton: {},
    activityStatus: {}, sendButton: {}, element: id => (nodes[id] ??= box()),
    textElement: (_tag, text) => text, showDraftRecovery: state => recovered.push(...state.recoveredDrafts),
    closeStream: nothing, setNotice: nothing, renderContextChips: nothing,
    clearLinks: () => { ownLinks = []; },
    setSessionStatus: nothing, renderSessions: nothing, syncComposer: nothing, signInAgain: nothing,
    document: { querySelectorAll: () => [] }, signedOutShown: false,
  };
  vm.createContext(env);
  vm.runInContext(`${declarations(["endSession", "showSignIn"])}\nendSession();`, env);
  assert.equal(env.states.size, 0);
  assert.equal(env.sessions.length, 0);
  assert.equal(env.active, null);
  assert.deepEqual(ownLinks, []);
  assert.equal(env.message.value, "");
  assert.deepEqual([...env.approvals.children], []);
  assert.deepEqual([...env.events.children], ["This browser is not signed in yet. Each browser signs in once. To get an access link, run parlor-room enroll-device on the computer where Parlor Room runs, then open the link in this browser. If someone else runs Parlor Room, ask them for a link."]);
  assert.deepEqual(recovered, []);
  assert.notEqual(nodes["draft-recovery"]?.open, true);
});
