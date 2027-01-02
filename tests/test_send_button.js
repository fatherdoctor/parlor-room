// Disabled send button carries its exact reason on the button, a click never does nothing,
// the line of an open question without a card shows only when such a question is open, and a refused text goes back
// into an empty box only, keeping the generation it was sent with. At the end, the fourth window: the words of the
// window limit in every place the page says them, the conduct of a limited session, and the server's answer to a
// stream that finds no slot. Each of those is one table of like cases and runs without a browser.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { css, declarations, moduleScript } = require("./web_source.js");
const html = fs.readFileSync(path.join(__dirname, "../parlor_room/web/index.html"), "utf8");
// The lines of a wait that the page cannot answer: an open question, and a dialog of the program itself.
const WAITS = "Gemini waits for an answer that this page cannot show.";
const DIALOG = "The program of Gemini shows a dialog of its own, such as a sign-in, a trust question or an update.";
const UNREAD = "The screen of Gemini cannot be read now. Nothing was sent.";
const names = text => text.includes(WAITS) || text.includes(DIALOG);

function makeButton() {
  return {
    attrs: {}, dataset: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
}

function makeHarness(sessionOverrides = {}, stateOverrides = {}, draft = "Hello") {
  const active = sessionOverrides === null ? null : {
    id: "gemini", label: "Gemini", send: true, approvals: false,
    ...sessionOverrides,
  };
  const state = {
    events: [], pending: [], draft, connection: "connected", status: "Connected",
    canSend: true, feedback: null, generation: "gen-1",
    lastGeneration: "gen-1", draftGeneration: "gen-1", delivery: null,
    controls: null, recoveredDrafts: [],
    ...stateOverrides,
  };
  const notice = {
    textContent: "", hidden: true, classes: new Set(),
    classList: {
      toggle(name, on) { if (on) notice.classes.add(name); else notice.classes.delete(name); },
    },
  };
  const message = {
    value: draft, disabled: false, focused: false, placeholder: "",
    focus() { if (!this.disabled) this.focused = true; },
  };
  const sendButton = makeButton();
  const requests = [];
  const env = {
    active,
    states: active ? new Map([[active.id, state]]) : new Map(),
    message, notice, sendButton,
    activityStatus: { textContent: "", hidden: true },
    events: { dataset: {} },
    element: () => ({}),
    showDraftRecovery() {},
    renderSessionStatus() {},
    renderApprovals() {},
    renderTurnControls() {},
    renderContextChips() {},
    crypto, renderEvents() {}, conversationHistory: {}, setTimeout: () => 0, clearTimeout() {},
    async request(url, body) { requests.push([url, body]); },
    // Stands in for ComposerBox, which tests/test_composer_phone_width.js checks in a browser: it puts what the box
    // would show on the plain objects above.
    drawBox({ disabled, placeholder, reason }) {
      Object.assign(message, { disabled, placeholder });
      Object.assign(sendButton, { disabled: false, title: reason || "Send" });
      sendButton.setAttribute("aria-label", "Send");
      if (reason) {
        sendButton.setAttribute("aria-disabled", "true");
        sendButton.dataset.reason = reason;
      } else {
        sendButton.removeAttribute("aria-disabled");
        delete sendButton.dataset.reason;
      }
    },
  };
  vm.createContext(env);
  vm.runInContext(
    declarations([
      "STALE_DRAFT", "STALE_DRAFT_KEPT", "setNotice", "sendBlockReason", "hasPermissionPrompt",
      "heldItems", "terminalEntry", "terminalQuestion", "cardsCover",
      "logBlockReason", "visibleBlockReason", "syncComposer", "renderActivity", "renderFooter", "takeUnreadBack", "keepStaleDraft",
      "answered", "SEND_ANSWER_MS", "sendMessage", "showOwnMessage", "mayTakeNext", "emptyOutbox", "put", "namedRefusal", "sendAgain", "backToBox",
      "putAttached", "upload", "UPLOAD_KEPT_MS", "attachedSendFailed",
    ]) + moduleScript("messages/ui-outbox.js") + moduleScript("core/status-words.js"),
    env,
  );
  return { env, active, state, message, notice, sendButton, requests };
}

async function test() {
  // 1. Markup and CSS keep #send clickable (aria-disabled, no native disabled attribute).
  const sendTag = html.match(/<button[^>]*id="send"[^>]*>/)[0];
  assert.doesNotMatch(sendTag, /\sdisabled(?:\s|=|>)/, "#send must not use native disabled");
  assert.match(sendTag, /aria-disabled="true"/);
  assert.match(css(), /\.send-button\[aria-disabled="true"\]/);

  // 2. Every send=false reason shows on the button itself and clicking never does nothing.
  const sendFalseCases = [
    ["terminal_attached", { status: "Terminal attached. Send from there or detach it." },
      "Terminal attached. Send from there or detach it."],
    ["off", { status: "Browser input is off." },
      "Browser input is off."],
    ["draft", { status: "The terminal has a draft." },
      "The terminal has a draft."],
    ["dialog", { status: "Respond to the dialog in the terminal." },
      DIALOG],
    ["unknown", { status: "Terminal state is unknown. Send from the terminal. The reviewed Gemini screen could not be verified." },
      UNREAD],
    ["unavailable", { status: "Terminal unavailable." },
      "Terminal unavailable."],
    ["slow", { status: "Terminal status is slow." },
      "Waiting for Gemini…"],
    ["provider_slow", { status: "Provider is slow." },
      "Waiting for Gemini…"],
    ["provider_unavailable", { status: "Provider unavailable" },
      "Gemini is unreachable."],
    ["codex_unavailable", { status: "Codex unavailable" },
      "Codex unavailable"],
    ["view_only", { status: "View only. Send from the terminal." },
      "View only."],
    ["no_last_generation", { status: "", lastGeneration: null },
      "Send from the terminal."],
  ];

  for (const [name, overrides, expected] of sendFalseCases) {
    const h = makeHarness({}, { canSend: false, ...overrides }, "Check status");
    h.env.renderFooter();
    assert.equal(h.sendButton.disabled, false, `${name}: button stays clickable`);
    assert.equal(h.sendButton.getAttribute("aria-disabled"), "true", `${name}: aria-disabled`);
    assert.equal(h.sendButton.title, expected, `${name}: title`);
    assert.equal(h.sendButton.getAttribute("aria-label"), "Send", `${name}: aria-label`);
    assert.equal(h.sendButton.dataset.reason, expected, `${name}: data-reason`);

    // Clicking the disabled button shows the exact reason and does not POST /api/send.
    await h.env.sendMessage();
    assert.equal(h.requests.length, 0, `${name}: no /api/send`);
    assert.equal(h.notice.hidden, false, `${name}: notice visible on click`);
    assert.equal(h.notice.textContent, expected, `${name}: notice text on click`);
  }

  // A session that waits for the confirmation of the last message refuses none: the next one waits in its row.
  const waiting = makeHarness({}, { canSend: false, delivery: "pending", status: "Connected" }, "The next one");
  waiting.env.renderFooter();
  assert.equal(waiting.sendButton.getAttribute("aria-disabled"), null);
  waiting.env.sendMessage();
  assert.equal(waiting.message.value, "");
  assert.equal(waiting.requests.length, 0);
  assert.equal(waiting.state.outbox[0].stage, "queued");
  waiting.state.canSend = true;
  waiting.env.renderFooter();
  assert.equal(waiting.requests.length, 1);

  // 3. Other disabled reasons (read-only, connection states, stale draft, empty draft, no session).
  const otherCases = [
    ["read_only", { send: false }, { status: "View only. Send from the terminal." }, "Hi",
      "View only."],
    ["read_only_slow", { send: false, label: "Rivet" }, { status: "Provider is slow." }, "Hi",
      "Waiting for Rivet…"],
    ["read_only_provider_unavailable", { send: false, label: "Rivet" }, { status: "Provider unavailable" }, "Hi",
      "Rivet is unreachable."],
    ["connecting", {}, { connection: "connecting" }, "Hi", "Connecting…"],
    ["stalled", {}, { connection: "stalled" }, "Hi", "No recent updates. Waiting for connection…"],
    ["disconnected", {}, { connection: "disconnected" }, "Hi", "Connection lost. Reconnecting…"],
    ["empty_draft", {}, {}, "", "Type a message to send."],
    ["empty_busy_draft", {}, { controls: { active: true } }, "", "Type a message to send."],
    ["view_only_connected", { send: false }, {}, "Hi", "View-only agent."],
    ["no_send_yet_connecting", { send: false }, { connection: "connecting", status: "" }, "Hi", "Connecting…"],
    ["no_agent", null, {}, "Hi", "Choose an agent."],
  ];

  for (const [name, sessionOverrides, stateOverrides, draft, expected] of otherCases) {
    const h = makeHarness(sessionOverrides, stateOverrides, draft);
    h.env.syncComposer();
    assert.equal(h.sendButton.disabled, false, `${name}: button stays clickable`);
    assert.equal(h.sendButton.getAttribute("aria-disabled"), "true", `${name}: aria-disabled`);
    assert.equal(h.sendButton.title, expected, `${name}: title`);
    assert.equal(h.sendButton.getAttribute("aria-label"), "Send", `${name}: aria-label`);

    await h.env.sendMessage();
    assert.equal(h.requests.length, 0, `${name}: no /api/send`);
    assert.equal(h.notice.hidden, false, `${name}: click shows notice`);
    assert.equal(h.notice.textContent, expected, `${name}: click notice text`);
    if (name === "empty_draft") {
      assert.equal(h.message.focused, true, "empty draft click focuses the message field");
    }
  }

  // 3b. The words in the box. An agent that is away has no `send` either, and is not called view-only.
  for (const [name, session, state, words] of [
    ["no agent", null, {}, "Choose an agent"],
    ["an agent that takes messages", {}, {}, "Message Gemini"],
    ["a view-only agent", { send: false }, { status: "View only. Send from the terminal." }, "View-only agent"],
    ["an agent before its first snapshot", { send: false }, { connection: "connecting", status: "" }, "Waiting for connection…"],
    ["an agent that is away", { send: false }, { status: "Reconnecting…" }, "Waiting for connection…"],
    ["an agent that stays away", { send: false }, { status: "Gemini did not come back. Its session does not run." },
      "Waiting for connection…"],
  ]) {
    const h = makeHarness(session, state, "");
    h.env.syncComposer();
    assert.equal(h.message.placeholder, words, name);
    assert.equal(h.message.disabled, !h.active?.send, `${name}: the lock of the field`);
  }

  // 4. Stale blocked-click feedback clears once the session becomes ready to send.
  const recovering = makeHarness({}, { canSend: false, status: "Terminal status is slow." }, "Retry me");
  recovering.env.renderFooter();
  await recovering.env.sendMessage();
  assert.equal(recovering.notice.textContent, "Waiting for Gemini…");
  recovering.state.canSend = true;
  recovering.state.status = "Connected";
  recovering.env.renderFooter();
  assert.equal(recovering.notice.hidden, true);
  assert.equal(recovering.sendButton.getAttribute("aria-disabled"), null);
  assert.equal(recovering.sendButton.title, "Send");
  assert.equal(recovering.sendButton.dataset.reason, undefined);

  // 4b. A draft from before the session changed: the reason shows as text on the page, one press of Send keeps the
  // draft for the conversation shown now, and the next press sends it. No page reload.
  const stale = makeHarness({}, { draftGeneration: "old-gen", generation: "gen-2" }, "Hi");
  stale.env.renderFooter();
  const staleReason = "The session changed after you typed this. Check the conversation, then press Send to keep the draft.";
  assert.equal(stale.sendButton.getAttribute("aria-disabled"), "true");
  assert.equal(stale.sendButton.title, staleReason);
  assert.equal(stale.env.activityStatus.hidden, false, "stale draft: the reason is visible text");
  assert.equal(stale.env.activityStatus.textContent, staleReason);
  await stale.env.sendMessage();
  assert.equal(stale.requests.length, 0, "the first press only keeps the draft");
  assert.equal(stale.state.draftGeneration, "gen-2");
  assert.equal(stale.notice.textContent, "Draft kept for the conversation shown now. Press Send again to send it.");
  assert.equal(stale.sendButton.getAttribute("aria-disabled"), null);
  assert.equal(stale.env.activityStatus.hidden, true);
  await stale.env.sendMessage();
  const [[path_, { id, ...body }]] = stale.requests;
  assert.equal(JSON.stringify([path_, body]), JSON.stringify(["/api/send", { session: "gemini", text: "Hi", generation: "gen-2" }]));
  assert.match(id, /^[a-f0-9]{32}$/);

  // A stale draft with no live conversation to keep it for stays blocked, with its reason.
  const noView = makeHarness({}, { draftGeneration: "old-gen", generation: null, canSend: false }, "Hi");
  await noView.env.sendMessage();
  assert.equal(noView.requests.length, 0);
  assert.equal(noView.state.draftGeneration, "old-gen");
  assert.equal(noView.notice.textContent, "Cannot send right now.");

  // 4c. Every reason that stops a typed draft is visible text, not only a title a phone never shows.
  const visibleCases = [
    [{ canSend: false, status: "Terminal state is unknown. Send from the terminal." },
      UNREAD],
    [{ connection: "stalled" }, "No recent updates. Waiting for connection…"],
    [{ connection: "connecting" }, "Connecting…"],
    [{ connection: "limited" }, "Too many windows are open. Close one to reconnect."],
  ];
  for (const [overrides, expected] of visibleCases) {
    const h = makeHarness({}, overrides, "Typed text");
    h.env.renderFooter();
    assert.equal(h.env.activityStatus.hidden, false, `${expected}: visible`);
    assert.equal(h.env.activityStatus.textContent, expected);
  }
  // An empty field and a sendable draft show no reason line.
  for (const [overrides, draft] of [[{}, ""], [{}, "Ready to go"]]) {
    const h = makeHarness({}, overrides, draft);
    h.env.renderFooter();
    assert.equal(h.env.activityStatus.hidden, true);
  }

  // 4d. Pictures that wait are a draft of their own, also with no text.
  const ready = { file: {} };
  for (const [name, overrides, blocked, visible] of [
    ["a picture alone", { pictures: true, draftPictures: [ready] }, false, false],
    ["a picture that is not ready", { pictures: true, draftPictures: [ready, { file: null }] }, true, false],
    ["a session that takes none now", { pictures: false, draftPictures: [ready] }, true, true],
    ["a new conversation", { pictures: true, draftPictures: [ready], generation: "gen-2" }, true, true],
  ]) {
    const h = makeHarness({}, overrides, "");
    h.env.renderFooter();
    assert.equal(h.sendButton.getAttribute("aria-disabled"), blocked ? "true" : null, name);
    assert.equal(h.env.activityStatus.hidden, !visible, `${name}: the reason as text`);
  }

  // 4e. A refused text with a line break or a tab goes back into the box only into an empty one: a waiting file or
  // pictures, or a new draft, keeps the box, and the message stays a row with the server's sentence.
  const refusedText = "One\nline";
  const sentence = "This provider accepts one line.";
  const waitingPicture = { clientId: "c1", id: null, at: 0, file: {}, width: 0, height: 0 };
  const waitingFile = { clientId: "f1", id: null, at: 0, file: {}, name: "notes.txt", kind: "txt", size: 4 };
  for (const [name, box, typed, back] of [
    ["an empty box", {}, "", true],
    ["pictures that wait", { draftPictures: [waitingPicture], draftGeneration: "gen-1" }, "", false],
    ["a file that waits", { draftFile: waitingFile, draftGeneration: "gen-1" }, "", false],
    ["a new draft in the box", { draft: "Other words", draftGeneration: "gen-1" }, "Other words", false],
  ]) {
    const h = makeHarness({}, {}, refusedText);
    const sends = [];
    h.env.request = (url, body) => new Promise((resolve, reject) => sends.push({ url, body, resolve, reject }));
    h.env.sendMessage();
    assert.equal(sends.length, 1, `${name}: the message went out once`);
    // The box takes what it holds while the request runs, as the person adds pictures or types.
    Object.assign(h.state, box);
    if (typed) h.message.value = typed;
    sends[0].reject(Object.assign(new Error(sentence), { status: 422 }));
    await new Promise(resolve => setImmediate(resolve));
    if (back) {
      assert.equal(h.state.outbox.length, 0, `${name}: the row is gone`);
      assert.equal(h.message.value, refusedText, `${name}: the text is back in the box`);
      assert.equal(h.state.draft, refusedText, `${name}: and in the draft`);
      assert.equal(h.notice.textContent, sentence, `${name}: the sentence stands`);
    } else {
      assert.equal(JSON.stringify(h.state.outbox.map(({ text, line }) => [text, line])),
        JSON.stringify([[refusedText, sentence]]), `${name}: the message stays a row`);
      assert.equal(h.message.value, typed, `${name}: the box keeps what it holds`);
    }
  }

  // The same rule where the conversation is not shown: the text would go to the draft of its own conversation, and a
  // box that holds pictures keeps them. The row stays, and the draft keeps its emptiness.
  const away = makeHarness({}, {}, refusedText);
  const awaySends = [];
  away.env.request = (url, body) => new Promise((resolve, reject) => awaySends.push({ url, body, resolve, reject }));
  away.env.sendMessage();
  assert.equal(awaySends.length, 1, "the message went out once");
  // Pictures come to the box of the sending conversation, and the person moves to another one while the request runs.
  away.state.draftPictures = [waitingPicture];
  away.env.active = { id: "codex", label: "Codex", send: true };
  awaySends[0].reject(Object.assign(new Error(sentence), { status: 422 }));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(away.state.outbox.length, 1, "the message stays a row");
  assert.equal(away.state.outbox[0].line, sentence);
  assert.equal(away.state.draft, "", "the text does not go back to the draft");

  // 4f. A restored text keeps the generation it was sent with: the session changed since, so the draft waits for the
  // person's look, and one press of Send keeps it for the conversation shown now.
  const restored = makeHarness({}, {}, "One\nline");
  const restoredSends = [];
  restored.env.request = (url, body) => new Promise((resolve, reject) => restoredSends.push({ url, body, resolve, reject }));
  restored.env.sendMessage();
  assert.equal(restoredSends.length, 1, "the message went out once");
  restored.state.generation = "gen-2";
  restored.state.lastGeneration = "gen-2";
  restoredSends[0].reject(Object.assign(new Error("This provider accepts one line."), { status: 422 }));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(restored.message.value, "One\nline", "the text is back in the box");
  assert.equal(restored.state.draftGeneration, "gen-1", "the text keeps its own generation");
  assert.equal(restored.env.sendBlockReason(restored.active, restored.state, restored.message.value), staleReason,
    "the session that changed asks for the person's look");
  await restored.env.sendMessage();
  assert.equal(restoredSends.length, 1, "the second press only keeps the draft");
  assert.equal(restored.state.draftGeneration, "gen-2", "the press keeps the draft for the conversation shown now");
  assert.equal(restored.notice.textContent, "Draft kept for the conversation shown now. Press Send again to send it.");

  // Waiting pictures also occupy the box. Edit keeps the pictures and the failed row.
  const lost = makeHarness({}, {}, "");
  const uncertain = { text: "Hello", delivery: "unsure", pictures: [{ clientId: "c1", id: null, at: 0, file: null }] };
  lost.state.outbox = [uncertain];
  lost.state.draftPictures = [waitingPicture];
  assert.ok(lost.env.sendAgain(lost.state, uncertain, "edit"), "Edit reports that the draft is occupied");
  assert.equal(lost.state.outbox.length, 1, "the text stays a row while the box is full");

  // 5. Permission-prompt banner shows ONLY when a permission prompt is actually open.
  for (const status of [
    "Connected",
    "Terminal state is unknown. Send from the terminal.",
    "Terminal attached. Send from there or detach it.",
    "Browser input is off.",
    "The terminal has a draft.",
  ]) {
    const h = makeHarness({ approvals: false }, { canSend: status === "Connected", status }, "Hi");
    h.env.renderFooter();
    assert.equal(h.notice.hidden, true, `no permission banner for status: ${status}`);
    assert.equal(h.notice.textContent, "", `empty notice for status: ${status}`);
  }

  const dialogOpen = makeHarness(
    { approvals: false },
    { canSend: false, status: "Respond to the dialog in the terminal." },
    "Hi",
  );
  dialogOpen.env.renderFooter();
  assert.equal(dialogOpen.notice.hidden, false);
  assert.equal(dialogOpen.notice.textContent, DIALOG);

  // An open question without a card is named, and a message still sends.
  const question = makeHarness({}, { status: "A question is open in the terminal." }, "Hi");
  question.env.renderFooter();
  assert.equal(question.notice.textContent, WAITS);
  assert.equal(question.sendButton.getAttribute("aria-disabled"), null);
  await question.env.sendMessage();
  assert.equal(question.requests.length, 1);
  question.state.delivery = "confirmed";
  question.env.renderFooter();
  assert.equal(question.notice.textContent, WAITS);
  question.state.status = "Connected";
  question.env.renderFooter();
  assert.equal(question.notice.textContent, "");

  // The line names Stop only for an open question without a card that has a Stop to offer. Approvals that wait for a
  // decision name it when it is available. A draft puts Send in the place of Stop, so the line does not name it.
  const stopLine = /^Gemini waits .* Stop says no and ends the turn\.$/;
  const waits = /^Gemini waits for an answer/;
  const dialog = /^The program of Gemini shows a dialog/;
  const open = "A question is open in the terminal.";
  for (const [name, overrides, offersStop, draft = ""] of [
    ["a question with a Stop", { status: open, controls: { active: true, stop: "one" } }, true],
    ["a question with a Stop, and blanks in the box", { status: open, controls: { active: true, stop: "one" } }, true,
      " \n"],
    ["a question with a Stop, and a draft in the box", { status: open, controls: { active: true, stop: "one" } }, false,
      "Hi"],
    ["a question, and its Stop was pressed", { status: open, controls: { active: true, stop: "one" },
      stopPress: { token: "one" } }, false],
    ["a question with a new Stop after a press", { status: open, controls: { active: true, stop: "two" },
      stopPress: { token: "one" } }, true],
    ["a question without a Stop", { status: open }, false],
    ["a question, and the turn got its Stop", { status: open, controls: { active: true, stop: null } }, false],
    ["another dialog", { canSend: false, status: "Respond to the dialog in the terminal.",
      controls: { active: true, stop: "one" } }, false],
    ["an approval that waits, beside a Stop", { status: "Working", pending: [{ id: "1", summary: "Run command" }],
      controls: { active: true, stop: "one" } }, true],
  ]) {
    const h = makeHarness({}, overrides, draft);
    h.env.renderFooter();
    assert.equal(h.notice.hidden, false, `${name}: a line is shown`);
    assert.equal(stopLine.test(h.notice.textContent), offersStop, `${name}: ${h.notice.textContent}`);
    assert.match(h.notice.textContent, name === "another dialog" ? dialog : waits, name);
  }
  const working = makeHarness({}, { status: "Working", controls: { active: true, stop: "one" } }, "");
  working.env.renderFooter();
  assert.equal(working.notice.textContent, "", "a turn at work with a Stop and no question has no line");

  // A send to an agent that has ended: the text stands in its row with the reason, and nothing else says it too.
  const ended = makeHarness({}, {}, "Keep me");
  ended.env.request = async () => { throw Object.assign(new Error("The agent has ended."), { status: 422 }); };
  ended.env.sendMessage();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ended.message.value, "");
  assert.equal(JSON.stringify(ended.state.outbox.map(({ text, line }) => [text, line])),
    JSON.stringify([["Keep me", "The agent has ended."]]));
  assert.equal(ended.notice.hidden, true);

  const pendingWithoutWebApprovals = makeHarness(
    { approvals: false },
    { canSend: true, status: "Connected", pending: [{ id: "1", summary: "Run command" }] },
    "Hi",
  );
  pendingWithoutWebApprovals.env.renderFooter();
  assert.equal(pendingWithoutWebApprovals.notice.hidden, false);
  assert.equal(pendingWithoutWebApprovals.notice.textContent, WAITS);

  const pendingWithWebApprovals = makeHarness(
    { approvals: true },
    { canSend: true, status: "Connected", pending: [{ id: "1", summary: "Run command" }] },
    "Hi",
  );
  pendingWithWebApprovals.env.renderFooter();
  assert.equal(pendingWithWebApprovals.notice.hidden, true);

  // A session that can show approvals names the wait unless a card of the page answers all that waits.
  const card = { id: "1", summary: "Run command", choices: [{ id: "a", label: "Yes" }, { id: "b", label: "No", scope: "This time" }] };
  const broken = { ...card, id: "2", choices: [{ id: "a", label: "Yes" }, { id: "b" }] };
  const stop = { active: true, stop: "one" };
  for (const [name, session, overrides, line] of [
    ["a card", { approvals: true }, { status: open, pending: [card] }, null],
    ["a card beside a Stop", { approvals: true }, { status: open, pending: [card], controls: stop }, null],
    ["no card", { approvals: true }, { status: open }, waits],
    ["no card, beside a Stop", { approvals: true }, { status: open, controls: stop }, stopLine],
    ["another dialog and no card", { approvals: true }, { status: "Respond to the dialog in the terminal." }, dialog],
    ["another dialog beside a card", { approvals: true },
      { status: "Respond to the dialog in the terminal.", pending: [card] }, dialog],
    ["a question of Codex that has no card, beside a Stop", { approvals: true, provider: "codex" },
      { status: "Respond to the dialog in the terminal.", controls: stop }, stopLine],
    ["more waits than cards", { approvals: true }, { status: open, pending: [card], pendingCount: 2 }, waits],
    ["a choice without a label", { approvals: true }, { pending: [broken] }, waits],
    ["no choices", { approvals: true }, { pending: [{ ...card, choices: [] }] }, waits],
    ["two choices with one ID", { approvals: true }, { pending: [{ ...card, choices: [card.choices[0], card.choices[0]] }] }, waits],
    ["one of two questions has a card", { approvals: true }, { pending: [card, broken] }, waits],
    ["a session that shows no approvals", { approvals: false }, { pending: [card] }, waits],
  ]) {
    const h = makeHarness(session, overrides, "");
    h.env.renderFooter();
    assert.equal(h.notice.hidden, line === null, `${name}: ${h.notice.textContent}`);
    if (line) assert.match(h.notice.textContent, line, name);
  }

  // The line that is there already, and what the next snapshot makes of it.
  const said = { text: "Earlier line", error: false };
  const decided = known => ({ ...said, decision: { id: "1", list: [], known } });
  for (const [name, feedback, change, line] of [
    ["an older line and a question without a card", said, { status: open }, waits],
    ["the words after a press of Stop, and the turn is still there", said,
      { status: open, controls: stop, stopPress: { token: "one" } }, /^Earlier line Gemini waits for an answer/],
    ["an older line and a question with a card", said, { status: open, pending: [card] }, /^Earlier/],
    ["the snapshot is older than the confirmed decision", decided([]), { status: open, pending: [], resolved: new Set(["1"]) }, /^Earlier/],
    ["another question without a card after a decision", decided([]), { status: open, pending: [] }, waits],
    ["the card of a new question after a decision", decided(["1"]), { status: open, pending: [{ ...card, id: "3" }] }, /^$/],
    ["the same question after an uncertain decision", decided(["1"]), { status: open, pending: [card] }, /^Earlier/],
  ]) {
    const h = makeHarness({ approvals: true }, { feedback: { ...feedback }, resolved: new Set() }, "");
    h.env.renderFooter();
    assert.match(h.notice.textContent, /^Earlier/, name);
    Object.assign(h.state, change);
    h.env.renderFooter();
    assert.match(h.notice.textContent, line, name);
  }

  // The word on a decision, before any later snapshot: it stays, and a question that has no card is named beside it.
  for (const [name, pending, passed, resolved, namesWait, status = open] of [
    ["the answered question was the only one", [], false, ["1"], false],
    ["the question closed, and the snapshot is from before that", [], false, [], false],
    ["a snapshot already brought another question without a card", [], true, [], true],
    ["a second question has no card", [broken], false, ["1"], true],
    ["a second question has a card", [{ ...card, id: "3" }], false, ["1"], false],
    ["a separate terminal dialog survives confirmation", [], false, ["1"], true, "Respond to the dialog in the terminal."],
  ]) {
    const decision = { id: "1", list: pending, known: pending.map(item => item.id), passed };
    const h = makeHarness({ approvals: true },
      { status, pending, resolved: new Set(resolved), feedback: { ...said, decision } }, "");
    h.env.renderFooter();
    assert.match(h.notice.textContent, /^Earlier/, name);
    assert.equal(names(h.notice.textContent), namesWait, name);
  }

  // A line that comes while a question without a card is open names it too. Only a stop on its way stands alone.
  for (const [text, namesWait] of [["Stopping…", false], ["Stopped.", true], ["Could not stop. It still works.", true]]) {
    const h = makeHarness({ approvals: true }, { status: open, feedback: { text, error: false } }, "");
    h.env.renderFooter();
    assert.ok(h.notice.textContent.startsWith(text), text);
    assert.equal(names(h.notice.textContent), namesWait, text);
  }

  // The line about a saved draft names the terminal for another reason, so it does not hide the question.
  const draftSaved = "Your terminal draft was saved. Restore it in the terminal.";
  for (const [status, asks] of [[open, true], ["Connected", false]]) {
    const h = makeHarness({ approvals: true }, { status, feedback: { text: draftSaved, error: false } }, "");
    h.env.renderFooter();
    assert.ok(h.notice.textContent.startsWith(draftSaved), status);
    assert.equal(names(h.notice.textContent), asks, status);
  }

  // Typing takes the line away, and the question that was answered here does not come back as one for the terminal.
  const typed = makeHarness({ approvals: true }, { status: open, resolved: new Set(["1"]) }, "Hi");
  typed.env.renderFooter();
  assert.equal(typed.notice.hidden, true);

  // A stale draft keeps its reason in sight, and does not hide the question.
  const staleQuestion = makeHarness({ approvals: true },
    { status: open, generation: "gen-2", feedback: { text: staleReason, error: true } }, "Hi");
  staleQuestion.env.renderFooter();
  assert.match(staleQuestion.notice.textContent, waits);
  assert.equal(staleQuestion.env.activityStatus.textContent, staleReason);

  // A line that the box refuses says why Send is off, and nothing while Send is ready.
  for (const [overrides, expected] of [
    [{ canSend: false, status: "Terminal state is unknown. Send from the terminal." }, UNREAD],
    [{ canSend: false, status: "" }, "Cannot send right now."],
    [{}, ""],
  ]) {
    const h = makeHarness({}, overrides, "Hi");
    vm.runInContext(declarations(["refuseLine"]), h.env);
    h.env.refuseLine();
    assert.equal(h.notice.textContent, expected);
  }

  // Refusals that would say "provider" name the chat instead.
  const named = makeHarness({ id: "rivet", label: "Rivet" }, {}, "");
  vm.runInContext(declarations(["refusedChange"]), named.env);
  // Both are at the server already, so the send is the one request.
  const uploaded = { clientId: "c1", id: "0".repeat(32), at: Date.now(), file: {} };
  const withPicture = { pictures: true, draftPictures: [{ ...uploaded, width: 1, height: 1 }] };
  const withFile = { files: { kinds: ["txt"] }, draftFile: { ...uploaded, name: "notes.txt", kind: "txt", size: 4 } };
  const command = ["/model", "Send provider commands from the terminal.", "Send Rivet commands from the terminal."];
  // A text of several lines goes back into the box, and its line stands in the notice.
  const lines = ["/model\nnext", ...command.slice(1)];
  for (const [name, attachment, [text, serverError, expected]] of [
    ["lines", {}, lines],
    ["a command", {}, command],
    ["lines with a picture", withPicture, lines],
    ["a command with a picture", withPicture, command],
    ["lines with a file", withFile, lines],
    ["a command with a file", withFile, command],
  ]) {
    const h = makeHarness({ id: "rivet", label: "Rivet" }, attachment, text);
    let sends = 0;
    h.env.request = async () => {
      sends++;
      throw Object.assign(new Error(serverError), { status: 422, error: serverError });
    };
    h.env.sendMessage();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(sends, 1, `${name}: the message went out once`);
    const shown = h.state.outbox.length ? h.state.outbox[0].line : h.notice.textContent;
    assert.doesNotMatch(shown, /provider/i, name);
    assert.equal(shown, expected, name);
  }
  const editRefusal = named.env.refusedChange(
    "edit",
    { status: 422, message: "Send provider commands from the terminal." },
    "Rivet",
  );
  assert.doesNotMatch(editRefusal.line, /provider/i);
  assert.equal(editRefusal.line, "Not changed. Send Rivet commands from the terminal.");
}

test().then(() => console.log("Send button carries every disabled reason, clicks never fail silently, and permission banner shows only for open prompts."))
  .catch(error => { console.error(error); process.exitCode = 1; });

// A typed, a pasted and a dictated text of the phone's keyboard all come through the same edit handler.
function testEdits() {
  const { env, state, message, sendButton, requests } = makeHarness({}, {}, "");
  vm.runInContext(declarations(["editDraft"]), env);
  env.syncComposer();
  assert.equal(sendButton.getAttribute("aria-disabled"), "true");
  message.value = "Pasted text";
  env.editDraft();
  assert.equal(state.draft, "Pasted text");
  assert.equal(state.draftGeneration, state.generation);
  assert.equal(sendButton.getAttribute("aria-disabled"), null);
  assert.equal(sendButton.title, "Send");
  state.controls = { active: true };
  env.syncComposer();
  assert.equal(sendButton.title, "Send");
  message.value = "";
  env.editDraft();
  assert.equal(sendButton.getAttribute("aria-disabled"), "true");
  assert.equal(requests.length, 0);
}
testEdits();

// The fourth window (tests/test_tab_limit_page.js checks it in a browser): the words of the window limit in every
// place the page says them, the conduct of a limited session, and the server's answer to a stream that finds no
// slot. Each part is one table of like cases and runs without a browser.
const LIMITED = "Too many windows are open. Close one to reconnect.";

// The words: the status row under the conversation, and the foot of a room under a person who only reads.
const page = { html: (strings, ...values) => ({ values }), RoomFacts() {} };
vm.createContext(page);
vm.runInContext(declarations(["sessionStatus"]), page);
for (const [connection, kind, words] of [["connecting", "connecting", "Connecting…"], ["limited", "offline", LIMITED]])
  assert.deepEqual([...page.sessionStatus({ connection }, "Rivet")], [kind, words], connection);
vm.runInContext(declarations(["CONNECTIONS", "VIEW_ONLY", "ViewOnly", "roomUnder"], fs.readFileSync(path.join(__dirname, "../parlor_room/web/room-feed/index.js"), "utf8")), page);
const [line, snapshot] = page.roomUnder({ writes: false, roomId: "desk", snapshot: { connection: "limited" } })[0].values;
assert.equal(line({ snapshot }).values.at(-1), LIMITED, "the room says how to reconnect");

// The conduct of a limited session: the watchdog after the stall opens a new stream, and a heartbeat or a snapshot
// ends the limit, so that a later error is the ordinary lost stream and not another limit.
function limitedRun(bring) {
  const state = { draft: "", events: [], pending: [], resolved: new Set() };
  const opened = [], timers = [];
  const env = { source: null, active: { id: "rivet", label: "Rivet" }, states: new Map([["rivet", state]]),
    document: { hidden: false }, message: { value: "" }, console, renderFooter() {}, renderSessions() {},
    renderEvents() {}, request: async () => ({}), setTimeout(fn, ms) { timers.push([fn, ms]); return timers.length; }, clearTimeout() {},
    EventSource: class { static CLOSED = 2; constructor() { this.readyState = 1; this.listeners = {}; opened.push(this); }
      close() {} addEventListener(name, fn) { this.listeners[name] = fn; } } };
  vm.createContext(env);
  vm.runInContext(declarations(["STALL_MS", "STALE_DRAFT", "connectSession"]), env);
  env.connectSession();
  opened[0].listeners.too_many_streams();
  if (bring === "watchdog") timers.at(-1)[0]();
  else {
    opened[0].listeners[bring](bring === "snapshot" ? { data: JSON.stringify({ status: "Connected", send: true, generation: "g1", events: [] }) } : undefined);
    opened[0].readyState = 2;
    opened[0].listeners.error();
  }
  return state;
}
for (const [bring, expected] of [["watchdog", "connecting"], ["heartbeat", "disconnected"], ["snapshot", "disconnected"]])
  assert.equal(limitedRun(bring).connection, expected, `the ${bring} of a limited session`);

// The server's side: the real Handler methods over a stub of the socket, run in python. A browser EventSource asks
// with Accept and is told the limit inside a stream; every other client keeps the 503.
const PY = `
import email.message, io, sys; from types import SimpleNamespace as N
sys.path.insert(0, sys.argv[1])
from parlor_room.server import Handler
LIMIT = b"retry: 2000\\n\\nevent: too_many_streams\\ndata: {}\\n\\n"
class Stub:
    wants_event_stream = Handler.wants_event_stream; stream_limit = Handler.stream_limit
    def __init__(self, accept=None, account=True, site=True):
        self.headers = email.message.Message(); self.answered, self.wfile, self.streamed = [], io.BytesIO(), False
        if accept: self.headers["Accept"] = accept
        self.server = N(account_streams=N(acquire=lambda _: account, release=lambda _: 0),
                        streams=N(acquire=lambda blocking: site, release=lambda: 0))
    def json_response(self, code, data, **rest): self.answered.append((code, data))
    def headers_for(self, code, kind, **rest): self.answered.append((code, kind))
    def end_headers(self): pass
    def stream(self, snapshots, same): self.streamed = True
for accept, answer, written in [("text/event-stream", (200, "text/event-stream; charset=utf-8"), LIMIT), ("*/*", (503, {"error": "Too many streams"}), b"")]:
    told = Stub(accept); told.stream_limit()
    assert told.answered == [answer] and told.wfile.getvalue() == written, accept
for account, site in [(False, True), (True, False)]:
    told = Stub("text/event-stream", account=account, site=site)
    Handler.events(told, iter([]), N(account_id="kite"))
    assert told.wfile.getvalue() == LIMIT and not told.streamed, (account, site)
`;
require("node:child_process").execFileSync("python3", ["-I", "-c", PY, path.join(__dirname, "..")], { stdio: "inherit" });
