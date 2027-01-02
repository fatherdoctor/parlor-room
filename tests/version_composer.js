// The composer rows of the action replay (scripts/version_actions.py): `node tests/version_composer.js PROGRAM`.
//
// The send of the page runs as it is written in the web folder (tests/web_source.js), as in tests/test_send_now.js.
// The box, the drawing and the server are stand-ins of this file: a request reaches the array `requests` and no
// server. Each row is { case, seen, wanted }, and the rows go to standard output as one JSON text. The caller
// compares them; this file decides nothing.
const vm = require("node:vm");

const { declarations, moduleScript } = require("./web_source.js");

const PROGRAMS = { claude: ["claude", "Rivet"], agy: ["gemini", "Moss"], codex: ["codex", "Kite"] };
const VIEW = "view-1";
const OTHER_DRAFT = "Pebble notes";
const NAMES = ["STALE_DRAFT", "STALE_DRAFT_KEPT", "sendBlockReason", "logBlockReason", "syncComposer",
  "keepStaleDraft", "answered", "SEND_ANSWER_MS", "sendMessage", "showOwnMessage", "mayTakeNext", "emptyOutbox",
  "namedRefusal", "put", "putAttached", "attachedSendFailed"];

const tick = () => new Promise(resolve => setImmediate(resolve));

// One page with the chat of the program open, and a second chat that holds a draft of its own.
function page(program, answer) {
  const [provider, label] = PROGRAMS[program];
  const state = {
    id: program, draft: "", draftGeneration: VIEW, generation: VIEW, connection: "connected", canSend: true,
    events: [], controls: { active: false }, pictures: true,
  };
  const other = { id: "other", draft: OTHER_DRAFT, draftGeneration: VIEW, generation: VIEW };
  const active = { id: program, label, send: true, provider };
  const requests = [];
  const env = {
    active, states: new Map([[active.id, state], [other.id, other]]),
    message: { value: "", focus() {} },
    drawBox() {}, renderEvents() {}, conversationHistory: {}, browserSession: () => null,
    renderFooter() { env.syncComposer(); },
    crypto, setTimeout: () => 0, clearTimeout() {}, console: { info() {} },
    async upload() {}, newPictureId: () => crypto.randomUUID().replaceAll("-", ""),
    async request(url, body) {
      requests.push([url, JSON.parse(JSON.stringify(body))]);
      return answer(body);
    },
  };
  vm.createContext(env);
  const words = moduleScript("core/status-words.js");
  vm.runInContext(words + moduleScript("messages/ui-outbox.js") + declarations(NAMES), env);
  return { env, state, other, requests };
}

// What the person does: the text stands in the box, and Send is pressed once.
async function press({ env, state }, text) {
  env.message.value = state.draft = text;
  state.draftGeneration = state.generation;
  env.sendMessage();
  await tick();
}

function outcome({ env, state, requests }) {
  const [copy] = Array.from(state.outbox ?? []);
  return {
    requests: requests.length, texts: requests.map(([, body]) => body.text), box: env.message.value,
    draft: state.draft, kept: Array.from(state.outbox ?? [], item => item.text),
    delivery: copy?.delivery ?? null, queued: /^Queued/.test(copy?.line ?? ""),
  };
}

const confirmed = () => ({ ok: true, delivery: "confirmed" });

function refusal(status) {
  return () => {
    const error = new Error("This session takes no message now.");
    if (status) error.status = status;
    throw error;
  };
}

async function rows(program) {
  const found = [];
  const add = (name, seen, wanted) => found.push({ case: name, seen, wanted });
  const cleared = text => ({ requests: 1, texts: [text], box: "", draft: "", kept: [text] });

  for (const [number, busy] of [[1, false], [2, true]]) {
    const text = `Check shelf ${number}`;
    const shown = page(program, confirmed);
    shown.state.controls = { active: busy, steer: busy ? "turn" : null };
    await press(shown, text);
    add(`${busy ? "busy" : "idle"} text reaches the server once and the box is empty`, outcome(shown),
      { ...cleared(text), delivery: "delivered", queued: false });
  }

  if (program === "codex") {
    const shown = page(program, () => ({ ok: true, delivery: "confirmed", queued: true }));
    shown.state.controls = { active: true, steer: "turn" };
    await press(shown, "Check shelf 3");
    add("a text that went to the queue says so on its row", outcome(shown),
      { ...cleared("Check shelf 3"), delivery: "delivered", queued: true });
  }

  for (const [name, status, delivery] of [["a refused text stays on the page as not sent", 422, "unsent"],
    ["a text without an answer stays on the page as not sure", 0, "unsure"]]) {
    const shown = page(program, refusal(status));
    await press(shown, "Check shelf 4");
    add(name, outcome(shown), { ...cleared("Check shelf 4"), delivery, queued: false });
  }

  const blocked = page(program, confirmed);
  Object.assign(blocked.state, { canSend: false, status: "Terminal state is unknown. Send from the terminal." });
  await press(blocked, "Check shelf 5");
  add("a text that cannot go stays in the box", outcome(blocked),
    { requests: 0, texts: [], box: "Check shelf 5", draft: "Check shelf 5", kept: [], delivery: null, queued: false });

  if (program !== "agy") {
    const shown = page(program, () => ({ state: "delivered" }));
    shown.state.draftPictures = [{ clientId: "p1", id: "p1", at: Date.now(), file: {} }];
    await press(shown, "");
    const [, body] = shown.requests[0] ?? [null, {}];
    add("pictures alone go, and the draft of another chat stays",
      { ...outcome(shown), pictures: body.pictures ?? null, other: shown.other.draft },
      { requests: 1, texts: [""], box: "", draft: "", kept: [""], delivery: "delivered", queued: false,
        pictures: ["p1"], other: OTHER_DRAFT });
  }
  return found;
}

const program = process.argv[2];
if (!Object.hasOwn(PROGRAMS, program)) {
  console.error("usage: node tests/version_composer.js claude|agy|codex");
  process.exitCode = 2;
} else {
  rows(program).then(found => console.log(JSON.stringify(found))).catch(error => {
    console.error(error);
    process.exitCode = 1;
  });
}
