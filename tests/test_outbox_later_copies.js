// A picture message that the transcript shows takes the place of its row, and the messages that wait behind it stay
// where they are: the copy after the matched one keeps its place behind it. The test runs the page's own outbox code
// on plain objects, as tests/test_unread_returns.js does; it needs no browser.
//
// What the page does today, and not what the task named: the task asked for a test of a call to `moveLaterCopies`
// inside reconcilePictures, and of a run with that call removed. No such call is in
// parlor_room/web/messages/ui-outbox.js, and no function of that name is anywhere in the page, so a run with the call
// removed is the same run, and no test here can tell the two apart. What is asserted below is the order the code
// gives as it is: the filter of reconcilePictures drops the matched copy and keeps the others in order, `outboxRows`
// maps `state.outbox` in order, and `renderEvents` draws the transcript and then the rows of the copies that are not
// in it yet (messages/ui-messages.js).
const assert = require("node:assert/strict");
const vm = require("node:vm");

const fs = require("node:fs");
const path = require("node:path");
const { moduleScript, web } = require("./web_source.js");

// The one place the tests learn which files make up the page.
const code = moduleScript("messages/ui-outbox.js");

// The order this test asserts is the order of the rows, and the rows of the live list are the transcript and then the
// rows of the copies (renderEvents). The test runs the outbox alone, so it holds that one line of the page to the text.
const view = fs.readFileSync(path.join(web, "messages/ui-messages.js"), "utf8");
assert.match(view, /\.\.\.transcript, \.\.\.outboxRows\(state/, "renderEvents draws the transcript and then the outbox rows");

// The page's code runs in a context of its own, and an array it made is not one of this file: deepStrictEqual
// compares the realm too. This brings such an array back as one of this file.
const plain = value => JSON.parse(JSON.stringify(value));

// A picture of a message with pictures, and the same picture as the transcript shows it.
const PICTURE = { clientId: "c1", id: "p1", at: 0, width: 1, height: 1 };
const SHOWN = { id: "p1", clientId: "c1", at: 0, width: 1, height: 1 };
const PICTURED = "Look at this";

function openChat() {
  const storage = new Map();
  const env = vm.createContext({
    crypto,
    // The copy of the browser tab, which saveOutbox writes and a reload reads.
    browserSession: () => ({ getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key) }),
  });
  vm.runInContext(code, env);
  const state = {
    id: "example", generation: "gen-1", lastGeneration: "gen-1",
    older: [], events: [], outbox: [], matchedEventIds: new Set(), submissions: [],
  };
  return { env, state, storage };
}

// One chat: the entries of the transcript, a message with pictures, the copies that wait behind it, and then the
// reconcile as a snapshot does. `entry` is the message that the transcript entry names: the message of this page, the
// message of another submission, or no entry at all.
function run({ behind = ["Later words"], stage = "queued", entry = "m-1", twice = false } = {}) {
  const { env, state, storage } = openChat();
  state.events = [
    { id: "e1", role: "user", kind: "message", text: "Before", timestamp: 100 },
    ...(entry === null ? [] : [{ id: "e2", role: "user", kind: "message", text: PICTURED, message_id: entry,
      pictures: [SHOWN], timestamp: 101 }]),
  ];
  // The message with pictures goes first, and the server knows its submission and the message it belongs to.
  const first = env.addToOutbox(state, PICTURED, "gen-1", [PICTURE]);
  state.submissions = [{ id: first.mark, message_id: "m-1", state: "delivered", picture_ids: ["p1"] }];
  // Each copy behind it waits in the conversation: in the queue while its request has not gone, or with the request
  // running. Neither has pictures of its own.
  const later = behind.map(text => {
    const copy = env.addToOutbox(state, text, "gen-1", []);
    if (stage === "asked") env.askFor(state, copy);
    return copy;
  });
  const changed = env.reconcileOutbox(state);
  const second = twice ? env.reconcileOutbox(state) : null;
  // The rows the page draws, in order: the transcript first, then the rows of the messages it does not have yet
  // (renderEvents in messages/ui-messages.js). The second argument is what a press on the line does; no row here has a
  // line, so that call is never reached.
  const rows = () => plain([...state.events.map(item => item.id), ...env.outboxRows(state, null).map(row => row.text)]);
  // The copy of the tab that a reload reads: the texts of the messages that are still rows.
  const key = "parlor-room:outbox:example";
  const saved = () => storage.has(key) ? plain(JSON.parse(storage.get(key))).map(copy => copy.text) : [];
  return { env, state, later, changed, second, rows, saved };
}

// Every case of the promise, in one table: what the server shows, and the order of the rows the page must then draw.
const table = [
  {
    case: "the message the transcript shows leaves the list, and the copy behind it keeps its place",
    run: {},
    check({ state, rows, saved, changed }) {
      assert.equal(changed, true);
      assert.deepEqual(rows(), ["e1", "e2", "Later words"], "the entry stands where the message was, and the copy is behind it");
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), ["Later words"], "only the matched copy left the list");
      assert.deepEqual([...state.matchedEventIds], ["e2"], "the entry takes the place of the message");
      assert.deepEqual(saved(), ["Later words"], "the copy of the tab holds the message that is still a row");
    },
  },
  {
    case: "a copy whose request already runs keeps its place, and nothing of it changes",
    run: { stage: "asked" },
    check({ state, later, rows }) {
      assert.deepEqual(rows(), ["e1", "e2", "Later words"]);
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), ["Later words"]);
      assert.equal(later[0].stage, "asked", "the request of the copy behind is left alone");
      assert.equal(later[0].delivery, "sent");
    },
  },
  {
    case: "two copies behind it keep their order",
    run: { behind: ["One", "Two"] },
    check({ state, rows }) {
      assert.deepEqual(rows(), ["e1", "e2", "One", "Two"]);
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), ["One", "Two"]);
    },
  },
  {
    case: "the transcript has no entry yet, and both copies stay in order",
    run: { entry: null },
    check({ state, rows }) {
      assert.deepEqual(rows(), ["e1", PICTURED, "Later words"], "the message with pictures is still a row");
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), [PICTURED, "Later words"]);
      assert.deepEqual([...state.matchedEventIds], [], "nothing was matched");
    },
  },
  {
    case: "the entry names the message of another submission",
    run: { entry: "m-9" },
    check({ state, rows }) {
      assert.deepEqual(rows(), ["e1", "e2", PICTURED, "Later words"], "an entry of another submission leaves both rows in place");
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), [PICTURED, "Later words"]);
      assert.deepEqual([...state.matchedEventIds], []);
    },
  },
  {
    case: "done twice changes nothing the second time",
    run: { twice: true },
    check({ state, rows, changed, second }) {
      assert.deepEqual(rows(), ["e1", "e2", "Later words"]);
      assert.equal(changed, true);
      assert.equal(second, false, "the second reconcile finds nothing to change");
    },
  },
  {
    case: "nothing waits behind it, and its row is simply gone",
    run: { behind: [] },
    check({ state, rows, saved }) {
      assert.deepEqual(rows(), ["e1", "e2"]);
      assert.deepEqual(plain(state.outbox.map(copy => copy.text)), []);
      assert.deepEqual([...state.matchedEventIds], ["e2"]);
      assert.deepEqual(saved(), [], "the copy of the tab is gone with its last message");
    },
  },
];

async function test() {
  for (const item of table) {
    const context = run(item.run);
    item.check(context);
  }
}

test().then(() => console.log("A picture message the transcript shows takes the place of its row, and the copies that wait behind it keep their place."))
  .catch(error => { console.error(error); process.exitCode = 1; });
