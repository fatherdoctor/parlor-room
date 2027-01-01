const assert = require("node:assert/strict");
const vm = require("node:vm");

const { declarations, moduleScript } = require("./web_source.js");

async function test() {
  const state = {
    draft: "Draft", draftGeneration: "session", generation: "session", connection: "connected",
    canSend: true, controlPending: false, events: [], controls: { active: true, steer: "turn" },
  };
  const active = { id: "codex", label: "Codex", send: true, queuedInput: true };
  const attempts = [];
  const sendButton = {
    attrs: {}, dataset: {},
    setAttribute(name, value) { this.attrs[name] = String(value); },
    removeAttribute(name) { delete this.attrs[name]; },
    getAttribute(name) { return this.attrs[name] ?? null; },
  };
  const env = {
    active, states: new Map([[active.id, state]]),
    message: { value: "Draft", focus() {} }, sendButton,
    // Stands in for ComposerBox, which tests/test_composer_phone_width.js checks in a browser.
    drawBox({ placeholder, reason }) {
      env.message.placeholder = placeholder;
      sendButton.title = reason || "Send";
      sendButton.setAttribute("aria-label", "Send");
    },
    renderFooter() { env.syncComposer(); },
    crypto, renderEvents() {}, conversationHistory: {}, setTimeout: () => 0, clearTimeout() {},
    async request(url, body) {
      attempts.push([url, JSON.parse(JSON.stringify(body))]);
      return env.answer;
    },
  };
  vm.createContext(env);
  vm.runInContext(moduleScript("messages/ui-outbox.js") + declarations(["sessionStatus", "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason",
    "logBlockReason", "syncComposer", "keepStaleDraft", "answered", "SEND_ANSWER_MS", "sendMessage", "showOwnMessage", "mayTakeNext", "emptyOutbox", "put"]), env);

  for (const busy of [true, false]) {
    state.controls = { active: busy, steer: "turn", queued: ["Old"] };
    env.message.value = state.draft = "Draft";
    state.draftGeneration = state.generation;
    env.syncComposer();
    assert.equal(sendButton.title, "Send");
    assert.equal(sendButton.getAttribute("aria-label"), "Send");
    assert.equal(env.message.placeholder, "Message Codex");
    env.sendMessage();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(attempts.at(-1), ["/api/send", {
      session: "codex", text: "Draft", generation: "session", id: attempts.at(-1)[1].id,
    }]);
    assert.match(attempts.at(-1)[1].id, /^[a-f0-9]{32}$/);
    assert.equal(env.message.value, "");
    assert.equal(state.outbox.at(-1).line, "", "a message that a turn reads needs no line");
  }
  assert.equal(attempts.length, 2);

  // A message that waits for the next turn has arrived. Its row says that it waits, until the transcript shows it, and a
  // press on it sends nothing.
  state.outbox = [];
  env.answer = { ok: true, delivery: "confirmed", queued: true };
  env.message.value = state.draft = "First";
  state.draftGeneration = state.generation;
  env.sendMessage();
  await new Promise(resolve => setImmediate(resolve));
  const [row] = env.outboxRows(state, () => assert.fail("sent again"));
  assert.equal(row.delivery, "delivered");
  assert.match(row.line, /^Queued/);
  assert.equal(row.again, undefined);
  state.events = [{ id: "row-1", role: "user", kind: "message", text: "First" }];
  env.reconcileOutbox(state);
  assert.equal(env.outboxRows(state).length, 0);

  // Only whole empty lines at the start go. The row in the page has the text of the request.
  for (const [name, typed, sent] of [
    ["empty lines at the start", "\n \t\n  one\n\ntwo ", "  one\n\ntwo "],
    ["no empty line at the start", "  one\n\n \ntwo \n\n", "  one\n\n \ntwo \n\n"],
  ]) {
    state.outbox = [];
    env.message.value = state.draft = typed;
    state.draftGeneration = state.generation;
    const before = attempts.length;
    env.sendMessage();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(attempts.length, before + 1, name);
    assert.equal(attempts.at(-1)[1].text, sent, name);
    assert.deepEqual(Array.from(env.outboxRows(state), item => item.text), [sent], name);
  }
}

async function testClaudeMenuWaiting() {
  for (const [kind, closedStatus] of [["question", "Connected"], ["plan", "Working"]]) {
    const statusText = `Claude has a ${kind} open. Your message goes when it is answered. Stop says no and ends the turn.`;
    const state = {
      id: "claude", draft: "", draftGeneration: null, generation: "gen-1", connection: "connected",
      canSend: true, status: statusText, events: [], pending: [], resolved: new Set(),
      controls: { active: true, stop: "stop-mark" }, pictures: true, files: { kinds: ["md"] },
    };
    const active = { id: "claude", label: "Rivet", send: true, provider: "claude" };
    const attempts = [];
    const notices = [];
    const env = {
      active, states: new Map([[active.id, state]]),
      message: { value: "", focus() {} },
      events: { dataset: {} },
      conversationHistory: { scrollTop: 0, scrollHeight: 0 },
      crypto, setTimeout: () => 0, clearTimeout() {}, browserSession: () => null,
      takeUnreadBack() {}, showDraftRecovery() {}, renderSessionStatus() {}, renderApprovals() {},
      renderTurnControls() {}, renderContextChips() {}, element: () => ({}), cardsCover: () => false,
      renderActivity() {}, drawBox() {}, renderEvents() {},
      setNotice(text, error) { notices.push([text, Boolean(error)]); },
      async putAttached(session, st, copy) {
        attempts.push([copy.file ? "file" : "pictures", copy.text]);
        env.settle(copy, "delivered");
      },
      async request(url, body) {
        attempts.push([url, JSON.parse(JSON.stringify(body))]);
        return { ok: true, delivery: "confirmed" };
      },
    };
    vm.createContext(env);
    vm.runInContext(moduleScript("messages/ui-outbox.js") + declarations([
      "STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason", "hasPermissionPrompt", "logBlockReason",
      "syncComposer", "renderFooter", "keepStaleDraft", "answered", "SEND_ANSWER_MS",
      "sendMessage", "showOwnMessage", "mayTakeNext", "emptyOutbox", "put",
    ]), env);

    // While the menu is open, the notice names waiting and Stop, and queued messages (text, picture, file) do not send.
    env.renderFooter();
    assert.equal(env.hasPermissionPrompt(state), true, kind);
    for (const part of [`Claude has a ${kind} open`, "message goes", "Stop"]) {
      assert.ok(notices.at(-1)[0].includes(part), `${kind}: ${notices.at(-1)[0]}`);
    }
    assert.equal(notices.at(-1)[1], false, kind);

    env.message.value = state.draft = "Carry on with Shed";
    state.draftGeneration = state.generation;
    env.sendMessage();
    state.draftPictures = [{ clientId: "p1", file: {} }];
    env.message.value = state.draft = "With picture";
    state.draftGeneration = state.generation;
    env.sendMessage();
    state.draftFile = { clientId: "f1", file: {}, name: "note.md", reading: false };
    env.message.value = state.draft = "With file";
    state.draftGeneration = state.generation;
    env.sendMessage();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(attempts.length, 0, `${kind}: nothing sent while menu is open`);
    // Array.from of this realm: the outbox is an array of the vm context, and a strict comparison sees that.
    assert.deepEqual(Array.from(state.outbox, copy => copy.stage), ["queued", "queued", "queued"], kind);

    // A snapshot that cannot send is not the end of the menu: a person scrolls the terminal, or it does not answer.
    const unread = async () => {
      Object.assign(state, { canSend: false, status: "Terminal state is unknown. Send from the terminal.", answerPending: false });
      env.renderFooter();
      await new Promise(resolve => setImmediate(resolve));
      state.canSend = true;
    };
    await unread();
    assert.equal(attempts.length, 0, `${kind}: nothing sent while the terminal cannot be read`);

    // Closing the menu drains all waiting messages in order through the existing outbox path.
    state.status = closedStatus;
    state.controls = closedStatus === "Working" ? { active: true, stop: "stop-mark" } : null;
    env.renderFooter();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(attempts.length, 3, `${kind}: all queued messages drained after menu closed`);
    assert.equal(attempts[0][0], "/api/send");
    assert.equal(attempts[0][1].text, "Carry on with Shed");
    assert.deepEqual(attempts[1], ["pictures", "With picture"]);
    assert.deepEqual(attempts[2], ["file", "With file"]);

    // Race: a 422 Claude menu refusal during put() keeps the message queued until the menu closes.
    state.outbox = [];
    attempts.length = 0;
    let rejects = 1;
    env.request = async (url, body) => {
      attempts.push([url, JSON.parse(JSON.stringify(body))]);
      if (rejects) {
        rejects -= 1;
        const err = new Error(`Claude has a ${kind} open. Your message goes when it is answered.`);
        err.status = 422;
        throw err;
      }
      return { ok: true, delivery: "confirmed" };
    };
    env.message.value = state.draft = "Sent during race";
    state.draftGeneration = state.generation;
    env.sendMessage();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(attempts.length, 1, `${kind} race: tried once`);
    assert.equal(state.outbox[0].stage, "queued", `${kind} race: message stays queued`);
    assert.equal(state.outbox[0].delivery, "sent", `${kind} race: message not marked unsent`);
    // The snapshot names the menu. A heartbeat clearing answerPending does not retry while that status stays.
    state.status = statusText;
    state.answerPending = false;
    env.renderFooter();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(attempts.length, 1, `${kind} race: does not retry before menu closes`);
    // Once the menu closes, the queued message sends automatically.
    state.status = "Connected";
    env.renderFooter();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(attempts.length, 2, `${kind} race: sends once menu closes`);
    assert.equal(state.outbox[0].delivery, "delivered");

    // The menu opened and closed between two snapshots: no snapshot ever names it, and a heartbeat is all that comes.
    state.outbox = [];
    attempts.length = 0;
    rejects = 1;
    env.message.value = state.draft = "Sent at a short menu";
    state.draftGeneration = state.generation;
    env.sendMessage();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([attempts.length, state.outbox[0].stage], [1, "queued"], `${kind} short menu: waits`);
    await unread();
    assert.equal(attempts.length, 1, `${kind} short menu: waits while the terminal cannot be read`);
    state.status = "Connected";
    env.renderFooter();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([attempts.length, state.outbox[0].delivery], [2, "delivered"], `${kind} short menu: goes`);

    // Pictures or a file: the answer itself says whether the message met a menu. The menu is gone before the next
    // snapshot, so no status names it.
    vm.runInContext(declarations(["putAttached", "attachedSendFailed"]), env);
    env.upload = async () => {};
    env.newPictureId = () => crypto.randomUUID().replaceAll("-", "");
    const picture = { draftPictures: [{ clientId: "p1", id: "p1", file: {} }] };
    const file = { draftFile: { clientId: "f1", id: "f1", file: {}, name: "note.md", reading: false } };
    for (const [name, draft, reason, away, waits] of [
      ["a picture at a menu", picture, kind, false, true],
      ["a file at a menu", file, kind, false, true],
      ["a picture at a menu, another chat open", picture, kind, true, true],
      ["a file at a menu, another chat open", file, kind, true, true],
      ["a picture at a terminal draft", picture, "draft", false, false],
      ["a file at a terminal draft", file, undefined, false, false],
    ]) {
      const label = `${kind}: ${name}`;
      state.outbox = [];
      state.status = closedStatus;
      attempts.length = 0;
      env.request = async (url, body) => {
        attempts.push(body.submission);
        return attempts.length === 1 ? { state: "unsent", reason } : { state: "delivered" };
      };
      Object.assign(state, draft, { draft: "Look at this", draftGeneration: state.generation });
      env.message.value = state.draft;
      env.sendMessage();
      if (away) env.active = { id: "other", label: "Moss", send: true };
      await new Promise(resolve => setImmediate(resolve));
      env.active = active;
      assert.deepEqual([attempts.length, state.outbox[0].stage, state.outbox[0].delivery],
        waits ? [1, "queued", "sent"] : [1, "answered", "unsent"], label);
      // A menu that opens later does not make a refused message wait.
      if (!waits) {
        state.status = statusText;
        env.renderFooter();
        await new Promise(resolve => setImmediate(resolve));
        state.status = closedStatus;
      }
      await unread();
      assert.equal(attempts.length, 1, `${label}: nothing goes while the terminal cannot be read`);
      state.status = closedStatus;
      // The heartbeat.
      state.answerPending = false;
      env.renderFooter();
      await new Promise(resolve => setImmediate(resolve));
      assert.deepEqual([attempts.length, state.outbox[0].delivery], waits ? [2, "delivered"] : [1, "unsent"], label);
      // One submission ID is one send for ever.
      assert.equal(new Set(attempts).size, attempts.length, label);
    }
  }
}

Promise.resolve().then(test).then(testClaudeMenuWaiting).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
