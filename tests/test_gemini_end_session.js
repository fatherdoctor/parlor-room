// Stop at a menu of Gemini that Parlor does not know: one press asks first, and only End session sends one request.
const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations, moduleScript } = require("./web_source.js");

const code = moduleScript("core/status-words.js") + declarations(["STALE_DRAFT", "PICTURE_ASIDE", "WRITE_OFF", "setNotice", "textElement",
  "sendBlockReason", "hasPermissionPrompt", "visibleBlockReason", "renderActivity", "renderTurnControls", "STOP_WAIT_MS",
  "turnIsOver", "judgeStop", "stopTurn", "renderFooter"]);

function openMenu() {
  const state = { connection: "connected", generation: "g", canSend: false, pending: [], feedback: null,
    status: "Gemini waits for an answer that Parlor does not know", controls: { active: true, stop: "?one" } };
  // Writing the text of a real element also takes its buttons away.
  const notice = {
    hidden: true, text: "", buttons: [], classList: { toggle() {} },
    get textContent() { return this.text + this.buttons.map(button => button.textContent).join(""); },
    set textContent(text) { this.text = text; this.buttons = []; },
    append(...nodes) { this.buttons.push(...nodes.filter(node => typeof node === "object")); },
  };
  const page = { state, notice, sent: [], stopButton: {} };
  const nothing = () => {};
  const active = { id: "rivet", label: "Rivet", provider: "gemini", send: true, approvals: true };
  const env = {
    active, states: new Map([["rivet", state]]), notice, stopButton: page.stopButton, message: { value: "" },
    activityStatus: {}, events: { dataset: {} }, element: () => ({}), cardsCover: () => false,
    document: { createElement: () => ({ get isConnected() { return notice.buttons.includes(this); } }) },
    takeUnreadBack: nothing, showDraftRecovery: nothing, drawAgentBox: nothing, renderSessionStatus: nothing,
    renderApprovals: nothing,
    renderContextChips: nothing, syncComposer: nothing, accessRequired: nothing, setTimeout: () => 1, clearTimeout: nothing,
    request: (url, body) => new Promise((resolve, reject) => page.sent.push({ url, body, resolve, reject })),
  };
  vm.runInNewContext(code, env);
  page.stop = () => env.stopTurn();
  page.see = change => { Object.assign(state, change); env.renderFooter(); };
  page.button = label => notice.buttons.find(button => button.textContent === label);
  page.see({});
  return page;
}

(async () => {
  const settled = () => new Promise(resolve => setImmediate(resolve));

  const cancelled = openMenu();
  assert.equal(cancelled.stopButton.hidden, false, "Stop is offered");
  assert.equal(cancelled.notice.buttons.length, 0, "no choice before Stop");
  await cancelled.stop();
  const end = cancelled.button("End session");
  assert.ok(end && cancelled.button("Cancel"), "Stop asks first");
  cancelled.see({});
  assert.equal(cancelled.button("End session"), end, "a later snapshot keeps the button under the finger");
  cancelled.button("Cancel").onclick();
  end.onclick();
  await settled();
  assert.deepEqual([cancelled.notice.buttons.length, cancelled.sent.length], [0, 0], "Cancel sends nothing");

  const changed = openMenu();
  await changed.stop();
  const old = changed.button("End session");
  changed.see({ controls: { active: true, stop: "?two" } });
  old.onclick();
  await settled();
  assert.deepEqual([changed.notice.buttons.length, changed.sent.length], [0, 0], "another menu needs its own confirmation");

  for (const [name, settle, error] of [
    ["the session ended", sent => sent.resolve({ ok: true }), false],
    ["the end is not confirmed", sent => sent.reject({ status: 422, error: "Not confirmed." }), true],
    ["no answer", sent => sent.reject(new TypeError("Failed to fetch")), true],
  ]) {
    const page = openMenu();
    await page.stop();
    const button = page.button("End session");
    button.onclick();
    button.onclick();
    assert.equal(page.sent.length, 1, `${name}: one request`);
    assert.equal(page.sent[0].url, "/api/control", name);
    assert.ok(Object.values(page.sent[0].body).includes("!one"), `${name}: the confirmed form of the offer`);
    settle(page.sent[0]);
    await settled();
    assert.equal(page.state.feedback.error, error, name);
    await page.stop();
    assert.equal(page.sent.length, 1, `${name}: never a second request for one offer`);
  }
  console.log("Stop at an unknown Gemini menu asks first, and only End session sends one request.");
})().catch(error => { console.error(error); process.exitCode = 1; });
