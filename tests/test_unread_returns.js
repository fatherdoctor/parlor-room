// A message that left the agent's queue unread comes back into the message box of its chat: its text goes back
// before the draft that is there, ready to change, and the line says that its files are gone. A message that may
// have arrived never comes back; it stays a row. The test runs the page's own outbox code and the page's own
// renderFooter on plain objects; it needs no browser.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const { declarations, moduleScript, web } = require("./web_source.js");

// The composer's half of the footer: renderFooter draws the box through takeUnreadBack. The names renderFooter
// reads from the page around it are the plain objects of `env`; the ones it shares inside its own file are declared
// here, as the declarations of the page's scripts.
const footerNames = ["renderFooter", "takeUnreadBack", "showDraftRecovery", "displayedRecovery", "renderTurnControls",
  "judgeStop", "hasPermissionPrompt", "renderActivity", "visibleBlockReason", "sendBlockReason", "STALE_DRAFT"];
const code = moduleScript("messages/ui-outbox.js") + declarations(footerNames);

// The page links the composer to the outbox by one import line, and a test that runs the code strips import lines,
// so nothing above sees this wiring. The guard holds the line itself: the words the composer draws with are the ones
// ui-outbox exports, and every name of the import is one the outbox holds.
const composerSource = fs.readFileSync(path.join(web, "composer/ui-composer.js"), "utf8");
const outboxSource = fs.readFileSync(path.join(web, "messages/ui-outbox.js"), "utf8");
const link = composerSource.match(/import \{([^}]*)\} from "\.\.\/messages\/ui-outbox\.js";/);
assert.ok(link, "the composer imports its words from ui-outbox.js");
const imported = link[1].split(",").map(name => name.trim()).filter(Boolean);
for (const name of imported) {
  assert.match(outboxSource, new RegExp(`export (?:const|function|let) ${name}\\b`), `${name} is one of the outbox's exports`);
}
for (const name of ["UNREAD_BACK", "UNREAD_FILES_GONE", "UNREAD_PICTURES"]) {
  assert.ok(imported.includes(name), `the composer imports ${name}, which takeUnreadBack draws with`);
}

const UNREAD_BACK = "Nobody read it. The text is back in the box, ready to change.";
const FILES_GONE = "Its files are gone.";
const UNREAD_PICTURES = "Nobody read it. It was pictures alone, and its files are gone.";
const UNSURE = "Not sure it arrived. Look before you send it again";
// The page's code runs in a context of its own, and an array it made is not one of this file: deepStrictEqual
// compares the realm too. This brings such an array back as one of this file.
const plain = value => JSON.parse(JSON.stringify(value));

function openChat(draft = "", draftGeneration = draft ? "gen-1" : null) {
  const message = { value: draft, focused: false, focus() { this.focused = true; } };
  const active = { id: "chat", label: "Chat", send: true };
  // The line under the conversation, as the page reads it: renderFooter writes every notice through setNotice.
  const notices = [];
  const env = vm.createContext({
    message, crypto, active, states: new Map(),
    notice: { hidden: true, textContent: "" }, activityStatus: { textContent: "", hidden: true }, events: { dataset: {} },
    setNotice(text) { notices.push(text); }, element: () => ({}), textElement: (tag, text) => ({ tag, textContent: text }),
    renderSessionStatus() {}, renderApprovals() {}, renderContextChips() {}, cardsCover: () => false,
    syncComposer() {}, emptyOutbox() {}, stopButton: { hidden: true, disabled: false },
  });
  vm.runInNewContext(code, env);
  const state = {
    id: "chat", draft, draftGeneration, generation: "gen-1", lastGeneration: "gen-1",
    connection: "connected", canSend: true, events: [], takenBack: [], outbox: [],
  };
  env.states.set(active.id, state);
  return { env, state, message, notices };
}

// One chat, the messages sent, the snapshot naming what left the queue unread, then the reconcile and the real
// draw of the footer, as a snapshot does.
function run({ delivery = "sent", named = true, pictures = [], draft = "", draftGeneration, texts = ["Hello"], twice = false,
  cleared = false } = {}) {
  const { env, state, message, notices } = openChat(draft, draftGeneration);
  const copies = texts.map(text => {
    const copy = env.addToOutbox(state, text, "gen-1", pictures);
    if (delivery !== "sent") env.settle(copy, delivery);
    return copy;
  });
  state.takenBack = named ? copies.map(copy => copy.mark) : [];
  // Another conversation, as after /clear: the page holds the messages, and the new one has no entry yet.
  if (cleared) {
    state.events = [{ id: "u0", role: "user", text: "Before" }];
    env.holdOutbox(state);
    Object.assign(state, { events: [], generation: "gen-2", lastGeneration: "gen-2" });
  }
  const changed = env.reconcileOutbox(state);
  if (twice) env.reconcileOutbox(state);
  env.renderFooter();
  if (twice) env.renderFooter();
  return { env, state, message, notices, copies, changed };
}

const PICTURE = { clientId: "c1", id: "a1b2", at: 0, width: 1, height: 1 };

// Every case of the promise, in one table: what the server says, and what the page must then show.
const table = [
  {
    case: "a message the agent never read comes back into an empty box",
    run: {},
    check({ state, message, notices, changed }) {
      assert.equal(changed, true);
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), [], "the row is gone");
      assert.equal(state.draft, "Hello");
      assert.equal(message.value, "Hello", "the box shows the text, ready to change");
      assert.equal(message.focused, true);
      assert.equal(state.draftGeneration, "gen-1");
      assert.equal(state.feedback.text, UNREAD_BACK);
      assert.equal(notices.at(-1), UNREAD_BACK, "the line under the conversation says it");
      assert.deepEqual(plain(state.unreadBack ?? []), [], "the note was taken");
    },
  },
  {
    case: "the gate had confirmed it, and the queue still gave it back unread",
    run: { delivery: "delivered" },
    check({ state, message, notices }) {
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), []);
      assert.equal(state.draft, "Hello");
      assert.equal(message.value, "Hello");
      assert.equal(state.feedback.text, UNREAD_BACK);
      assert.equal(notices.at(-1), UNREAD_BACK);
    },
  },
  {
    case: "a draft that is there stays after the text that comes back",
    run: { draft: "Old words" },
    check({ state, message, notices }) {
      assert.equal(state.draft, "Hello\nOld words");
      assert.equal(message.value, "Hello\nOld words", "the whole draft is in the box, ready to change");
      assert.equal(state.feedback.text, UNREAD_BACK);
      assert.equal(notices.at(-1), UNREAD_BACK);
    },
  },
  {
    case: "a draft from before the session changed still waits for the person's look",
    run: { draft: "Old words", draftGeneration: "gen-0" },
    check({ env, state, message }) {
      assert.equal(message.value, "Hello\nOld words");
      assert.equal(env.sendBlockReason(env.active, state, message.value), vm.runInContext("STALE_DRAFT", env));
    },
  },
  {
    case: "a queued message comes back after another conversation began, and waits for the person's look",
    run: { delivery: "delivered", cleared: true },
    check({ env, state, message }) {
      assert.equal(message.value, "Hello");
      assert.deepEqual(plain(state.heldMessages.copies), [], "it is not held any more");
      assert.equal(env.sendBlockReason(env.active, state, message.value), vm.runInContext("STALE_DRAFT", env));
    },
  },
  {
    case: "a message with pictures says that its files are gone",
    run: { pictures: [PICTURE] },
    check({ state, message, notices }) {
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), []);
      assert.equal(state.draft, "Hello");
      assert.equal(state.feedback.text, `${UNREAD_BACK} ${FILES_GONE}`);
      assert.equal(notices.at(-1), `${UNREAD_BACK} ${FILES_GONE}`);
    },
  },
  {
    case: "a message of pictures alone brings no text back, and its line says so",
    run: { texts: [""], pictures: [PICTURE] },
    check({ state, message, notices }) {
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), [], "the row is gone");
      assert.equal(state.draft, "", "there was no text to bring back");
      assert.equal(message.value, "");
      assert.equal(state.feedback.text, UNREAD_PICTURES, "the line does not claim a text");
      assert.equal(notices.at(-1), UNREAD_PICTURES);
    },
  },
  {
    case: "two messages come back in order, before the draft",
    run: { texts: ["One", "Two"], draft: "Draft" },
    check({ state, message, notices }) {
      assert.equal(state.draft, "One\nTwo\nDraft");
      assert.equal(message.value, "One\nTwo\nDraft");
      assert.equal(notices.at(-1), UNREAD_BACK);
    },
  },
  {
    case: "done twice brings the text back once",
    run: { twice: true },
    check({ state, message, notices }) {
      assert.equal(state.draft, "Hello", "no second copy of the text");
      assert.equal(message.value, "Hello");
      assert.equal(state.feedback.text, UNREAD_BACK);
      assert.equal(notices.at(-1), UNREAD_BACK);
    },
  },
  {
    case: "a message that may have arrived stays a row, named or not",
    run: { delivery: "unsure" },
    check({ state, message, notices, copies }) {
      assert.deepEqual(plain(state.outbox.map(copy => [copy.text, copy.delivery])), [["Hello", "unsure"]], "the row stays");
      assert.equal(copies[0].line, UNSURE);
      assert.equal(state.draft, "", "the box is not touched");
      assert.equal(message.value, "");
      assert.equal(message.focused, false);
      assert.equal(state.feedback ?? null, null);
      assert.equal(notices.at(-1), "", "the line does not speak of a return");
    },
  },
  {
    case: "a message the server never named stays its row",
    run: { named: false },
    check({ state, message, notices }) {
      assert.deepEqual(plain(state.outbox.map(copy => [copy.text, copy.delivery])), [["Hello", "sent"]]);
      assert.equal(state.draft, "");
      assert.equal(message.focused, false);
      assert.equal(state.feedback ?? null, null);
      assert.equal(notices.at(-1), "");
    },
  },
  {
    case: "a message that never left stays its row, even when it is named",
    run: { delivery: "unsent" },
    check({ state, message, notices }) {
      assert.deepEqual(plain(state.outbox.map(copy => copy.delivery)), ["unsent"]);
      assert.equal(state.draft, "");
      assert.equal(state.feedback ?? null, null);
      assert.equal(notices.at(-1), "");
    },
  },
];

async function test() {
  for (const item of table) {
    const context = run(item.run);
    item.check(context);
  }
}

test().then(() => console.log("A message that was never read comes back into the box of its chat; one that may have arrived stays a row."))
  .catch(error => { console.error(error); process.exitCode = 1; });