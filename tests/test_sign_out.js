// Settings, "Devices": signing out the device in use asks once, keeps the passkey in passkey mode, keeps link-mode
// words in link mode, and drops drafts and transcripts only after the server answered.
//
// Then the words of the screens that ask for a new sign-in link, and the chooser of the page, each from the real
// declarations of the page in a vm: this file needs no browser, so those words are held where no browser runs. The
// same words are waited for in a browser in tests/test_sign_in_page.js, tests/test_onboard_page_more.js,
// tests/test_phone_load.js, tests/test_room_kinds.js and tests/test_rooms_page_more.js.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { declarations, moduleScript, web } = require("./web_source.js");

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
  const doc = Object.assign(fakeDocument([]), { querySelectorAll: () => [] });
  // What `textElement` of the page makes: one element that holds its text.
  const textElement = (tag, text, className) => {
    const node = doc.createElement(tag);
    node.className = className;
    node.append(doc.createTextNode(text));
    return node;
  };
  const env = {
    states: new Map([["demo", { draft: "Invented draft", events: [{ text: "Invented transcript" }],
      recoveredDrafts: ["Invented older draft"] }]]),
    sessions: [{ id: "demo" }], active: { id: "demo" }, quickLinks: [], displayedRecovery: ["Invented older draft"],
    message: { ...box(), value: "Invented draft" }, events: { ...box(), children: ["Invented transcript"] },
    approvals: { ...box(), children: ["Invented approval"] }, drawer: { close: nothing }, stopButton: {},
    activityStatus: {}, sendButton: {}, element: id => (nodes[id] ??= box()),
    textElement,
    showDraftRecovery: state => recovered.push(...state.recoveredDrafts),
    closeStream: nothing, setNotice: nothing, renderContextChips: nothing,
    clearLinks: () => { ownLinks = []; },
    setSessionStatus: nothing, renderSessions: nothing, syncComposer: nothing, signInAgain: nothing,
    document: doc, signedOutShown: false,
  };
  vm.createContext(env);
  vm.runInContext(`${declarations(["GUIDE", "askOwner", "endSession", "showSignIn"])}\nendSession();`, env);
  assert.equal(env.states.size, 0);
  assert.equal(env.sessions.length, 0);
  assert.equal(env.active, null);
  assert.deepEqual(ownLinks, []);
  assert.equal(env.message.value, "");
  assert.deepEqual([...env.approvals.children], []);
  // A sign-in link is the one way: the command leaves the page, one plain sentence stays, and the link goes to the
  // page of the guide that has the command.
  const [asked] = env.events.children;
  assert.equal(asked.textContent, "This browser is not signed in.\nAsk the owner for a sign-in link.How to make a sign-in link");
  const [link] = asked.all(node => node.localName === "a");
  assert(link, "the sentence has one link");
  assert.equal(link.href, "https://github.com/fatherdoctor/parlor-room/blob/main/docs/sign-in.md");
  assert.equal([link.target, link.rel].join(" "), "_blank noopener noreferrer");
  vm.runInContext('showSignIn([], "link-over");', env);
  const [expired] = env.events.children;
  assert.equal(expired.textContent, "This link no longer works.\nAsk the owner for a new one.How to make a sign-in link");
  assert.equal(expired.all(node => node.localName === "a")[0].href, "https://github.com/fatherdoctor/parlor-room/blob/main/docs/sign-in.md");
  assert.deepEqual(recovered, []);
  assert.notEqual(nodes["draft-recovery"]?.open, true);
});

// --- The words of the screens that ask for a new sign-in link, and the chooser, without a browser ---

// A sign-in link is the one way in. The command of the terminal leaves those screens, one plain sentence stays, and
// one link goes to the page of the guide that has the command.
const ASKED = "This link no longer works.\nAsk the owner for a new one.How to make a sign-in link";
const GUIDE = "https://github.com/fatherdoctor/parlor-room/blob/main/docs/sign-in.md";
const VALUE = "x".repeat(40);

// The stand-in for a DOM node has no `toggleAttribute`, which `say` of the sign-in page uses to mark an error.
FakeNode.prototype.toggleAttribute = function toggleAttribute(name, on) {
  if (on) this.setAttribute(name, ""); else this.removeAttribute(name);
};

// What the page's `textElement` makes: one element that holds its text and its class.
function pageText() {
  const doc = fakeDocument([]);
  return (tag, text, className) => {
    const node = doc.createElement(tag);
    if (className) node.setAttribute("class", className);
    if (text) node.append(doc.createTextNode(text));
    return node;
  };
}

// A class body is always strict, and the stand-in stores a string that `append` or `replaceChildren` was given as it
// is, while a browser stores it as a text node. The page writes plain words with both, so the stand-in does as a
// browser does, and every other node goes on as it was.
const putIn = FakeNode.prototype.insertBefore;
FakeNode.prototype.insertBefore = function insertBefore(node, before) {
  return putIn.call(this, typeof node === "string" ? new FakeNode(null, node) : node, before);
};

test("the words of a link that is over hold one link to the guide and no command", () => {
  const line = new FakeNode("p");
  line.setAttribute("class", "passkey-line");
  const seen = {};
  const context = vm.createContext({ textElement: pageText(), line, seen });
  vm.runInContext(`${declarations(["GUIDE", "linkOver", "say"], moduleScript("access/sign-in.js"))}
seen.words = linkOver();
say({ line }, seen.words, true);
seen.mark = line.getAttribute("data-error");
seen.inside = line.childNodes.length;
say({ line }, "");
seen.cleared = line.childNodes.length;`, context);
  assert.equal(seen.words.textContent, ASKED);
  const links = seen.words.all(node => node.localName === "a");
  assert.equal(links.length, 1, "one link");
  assert.equal(links[0].textContent, "How to make a sign-in link");
  assert.equal(links[0].href, GUIDE);
  assert.equal([links[0].target, links[0].rel].join(" "), "_blank noopener noreferrer");
  assert.doesNotMatch(seen.words.textContent, /parlor-room|enroll-device/, "the command is not on the page");
  // The line of the passkey page holds them, and no words at all leave it with no child, so that the page hides it
  // again between two presses.
  assert.equal(seen.inside, 1);
  assert.equal(seen.mark, "");
  assert.equal(seen.cleared, 0);
});

// The same words on the passkey page, when the server refuses the link: the real `firstPasskey` and one press.
test("the passkey page says the words of a link that is over when the server refuses the link", async () => {
  for (const [status, said] of [[401, ASKED], [429, "Too many tries."]]) {
    globalThis.document ??= fakeDocument([]);
    const events = new FakeNode("div");
    const refusal = Object.assign(new Error("refused"), { status });
    const seen = {};
    const context = vm.createContext({
      textElement: pageText(), events, seen, setSessionStatus: () => {}, document: fakeDocument([]),
      request: async () => { throw refusal; }, window: { isSecureContext: false },
      navigator: { credentials: {} }, location: { origin: "http://parlor.localhost" },
    });
    vm.runInContext(`${declarations(["CHALLENGE_MS", "MAKE", "UNKNOWN", "GUIDE", "askOptions", "isOld", "makeView",
      "show", "say", "linkOver", "pressed", "sayFailure", "firstPasskey"], moduleScript("access/sign-in.js"))}
firstPasskey(${JSON.stringify(VALUE)}, "");
seen.button = events.all(node => node.localName === "button")[0];
seen.line = events.all(node => node.getAttribute("class") === "passkey-line")[0];`, context);
    assert(seen.button && seen.line, "the page has a button and a line");
    seen.button.fire("click");
    await settle();
    assert.equal(seen.line.textContent, said, `the refusal of ${status}`);
    assert.equal(seen.line.all(node => node.localName === "a").length, status === 401 ? 1 : 0);
  }
});

// The page behind a sign-in link, from the real `start` of app.js: one press, then what the server answers. A link
// that is used, expired or replaced leaves the words of the sign-in screen; the others have words of their own.
test("a sign-in link that the server refuses leaves the words of the sign-in screen", async () => {
  for (const [name, refusal, shown, done] of [
    ["used, expired or replaced", Object.assign(new Error("refused"), { status: 401 }), ["link-over"], []],
    ["an address the site refuses", Object.assign(new Error("refused"), { status: 403 }),
      ["Parlor Room does not accept this address. Open the link exactly as it was printed."], []],
    ["no answer at all", new TypeError("No connection"), ["Parlor Room did not answer. Open the link again."], []],
    ["a good link", null, [], ["signed in", "enter"]],
  ]) {
    const asked = [];
    const entered = [];
    const context = vm.createContext({
      location: { hash: `#${new URLSearchParams([["key", VALUE]])}`, pathname: "/" }, URLSearchParams,
      window: { history: { replaceState: () => {} } },
      pressSignIn: async () => {}, firstPasskey: async () => {}, signedIn: () => entered.push("signed in"),
      request: async () => { if (refusal) throw refusal; },
      accessRequired: text => asked.push(text), enter: async () => entered.push("enter"),
    });
    await vm.runInContext(`${declarations(["start"])}\nstart();`, context);
    assert.deepEqual(asked, shown, name);
    assert.deepEqual(entered, done, name);
  }
});

// The chooser of the page, from the real `showChoice` of sessions/ui-sessions.js: the messages of the chat that
// closed leave the history, and the words of the choice take their place.
test("the chooser says an agent or a room in place of the chat that closed", () => {
  const nothing = () => {};
  const events = new FakeNode("div");
  events.append(fakeDocument([]).createTextNode("Rivet said this"));
  const context = vm.createContext({
    textElement: pageText(), events, active: null, states: new Map(), message: { value: "" },
    closeStream: nothing, hashSessionId: () => null, publishSessions: nothing, drawer: { close: nothing },
    rail: { hidden: false }, sessionsButton: new FakeNode("button"), showDraftRecovery: nothing,
    approvals: new FakeNode("section"), setNotice: nothing, activityStatus: {}, renderContextChips: nothing,
    element: () => new FakeNode("p"), setSessionStatus: nothing, renderSessions: nothing, syncComposer: nothing,
    window: { history: { replaceState: nothing }, matchMedia: () => ({ matches: true }) }, location: { pathname: "/" },
  });
  vm.runInContext(`${declarations(["showChoice"])}\nshowChoice();`, context);
  assert.equal(events.textContent, "Choose an agent or a room");
  const [words] = events.childNodes;
  assert.equal([words.localName, words.getAttribute("class")].join(" "), "p empty");
});
