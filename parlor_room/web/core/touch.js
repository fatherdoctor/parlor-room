// One touch of the passkey for one act (docs/designs/sign-in.md, section 8). core/api.js sends every request through `withTouch`.
// It touches the page only when the server asks for a touch, so a test can import it without a page.

const LINES = {
  touch_cancelled: "Cancelled. Nothing was changed.",
  touch_failed: "This browser could not ask for your passkey. Nothing was changed.",
  passkey_needed: "Make your passkey: ask an owner for a link.",
};

// The words for a touch that the server did not take: it says so, or it still asks after the proof. Else null.
export const touchRefusal = word => word === "Touch was refused" || word === "touch_needed"
  ? "Your passkey was not accepted. Nothing was changed." : null;

// A gift that the server refused because it could not write it down (`history_full`).
export const HISTORY_FULL = "Not done: the list of what you gave in the last 30 days is full. If a device is lost, "
  + "report it first. Else take back a right that you gave, remove a passkey that you no longer use, or try again when "
  + "older entries have run out.";

// An answer with a word of ours. `line` is for the person, and stands in the answer too, where the refusals of the rooms have it.
const withLine = (result, word) =>
  ({ ...result, answer: { ...result.answer, error: word, line: LINES[word] }, line: LINES[word] });

const asksTouch = ({ response, answer }) => response.status === 401 && answer?.error === "touch_needed";

// --- The time that counts ---

// The limit of `answered` (core/api.js) for one request. It stands still while the request waits for the person.
function makeClock() {
  let left = 0;
  let since = 0;
  let timer;
  let end = null;
  let still = false;
  const clock = {
    over: false,
    sentProof: false,
    // Ends the turn of the request in the queue.
    release() {},
    stand() {
      still = true;
      if (!end) return;
      clearTimeout(timer);
      left -= performance.now() - since;
    },
    go() {
      still = false;
      if (!end) return;
      since = performance.now();
      timer = setTimeout(end, Math.max(0, left));
    },
    // Calls `late` after `ms`. The answer is a function that ends the limit.
    limit(ms, late) {
      left = ms;
      end = () => {
        clock.over = true;
        // A retry can still return a new cookie after the caller times out.
        if (!clock.sentProof) clock.release();
        late();
      };
      if (!still) clock.go();
      return () => {
        clearTimeout(timer);
        end = null;
      };
    },
  };
  return clock;
}

// --- The queue ---

// A touch changes the cookie, and a challenge is good for one cookie only. So the acts with a touch go one after the other.
// Section 8 lists the acts that can need a touch. Older callers may omit the display text.
const TOUCH_PATHS = new Set([
  "/api/accounts", "/api/accounts/update", "/api/accounts/link", "/api/devices/link",
  "/api/devices/revoke", "/api/agents/allow", "/api/passkeys/remove", "/api/passkeys/lost", "/api/passkeys/lost/clean",
  "/api/connect/approve",
]);

export function canNeedTouch(path, body, words) {
  if (words !== undefined || TOUCH_PATHS.has(path)) return true;
  if (path !== "/api/agents/powers" || body === undefined) return false;
  const powers = JSON.parse(body);
  return powers?.write === true || powers?.wake === true;
}

let queue = Promise.resolve();
let turns = 0;
// The proofs that the page has sent, and a promise while the answer of one is out.
let proofs = 0;
let proving = null;

// The server ends the old cookie before the answer with the new one is here.
function prove(send, proof) {
  const answer = send(proof);
  const done = () => { proving = null; };
  proofs += 1;
  proving = answer.then(done, done);
  return answer;
}

async function takeTurn(clock) {
  const before = queue;
  queue = new Promise(resolve => {
    clock.release = () => {
      clock.release = () => {};
      turns += 1;
      resolve();
    };
  });
  clock.stand();
  await before;
  clock.go();
}

// --- The dialog and the system's sheet ---

const toBytes = text => Uint8Array.from(atob(text.replaceAll("-", "+").replaceAll("_", "/")), char => char.charCodeAt(0));
const toText = bytes => btoa(Array.from(new Uint8Array(bytes), byte => String.fromCharCode(byte)).join(""))
  .replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");

// The JSON form of the assertion, as base64url. Not every browser with passkeys has `toJSON`.
function proofOf({ id, rawId, type, response }) {
  const { clientDataJSON, authenticatorData, signature, userHandle } = response;
  return toText(new TextEncoder().encode(JSON.stringify({
    id, rawId: toText(rawId), type, clientExtensionResults: {},
    response: {
      clientDataJSON: toText(clientDataJSON), authenticatorData: toText(authenticatorData), signature: toText(signature),
      ...(userHandle ? { userHandle: toText(userHandle) } : {}),
    },
  })));
}

// The sheet cannot show the act, so this names it. `words` can hold the name of an agent or a person: it is only ever text.
function makeDialog(words) {
  const make = (tag, attributes, ...children) => {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    node.append(...children);
    return node;
  };
  return make("dialog", { class: "text-size-dialog", "aria-labelledby": "touch-title" },
    make("h2", { id: "touch-title" }, words ? `Confirm it is you: ${words}` : "Confirm it is you"),
    make("p", { class: "dialog-note" }, "Use your passkey."),
    make("form", { method: "dialog" }, make("button", { type: "submit", class: "secondary" }, "Cancel")));
}

// Gives { proof }, or { word } when there is none.
async function askTouch(words, publicKey) {
  const abort = new AbortController();
  const dialog = makeDialog(words);
  const closed = new Promise(resolve => {
    dialog.addEventListener("close", () => {
      abort.abort();
      resolve(null);
    });
  });
  try {
    document.body.append(dialog);
    dialog.showModal();
    const options = {
      ...publicKey, challenge: toBytes(publicKey.challenge),
      allowCredentials: (publicKey.allowCredentials ?? []).map(item => ({ ...item, id: toBytes(item.id) })),
    };
    const assertion = await Promise.race([navigator.credentials.get({ publicKey: options, signal: abort.signal }), closed]);
    // The event of a closed dialog comes a moment after it closed. A cancel wins over a touch in that moment.
    if (!dialog.open) return { word: "touch_cancelled" };
    return { proof: proofOf(assertion) };
  } catch (error) {
    // The browser gives a cancel and the end of its own time the same name.
    return { word: ["NotAllowedError", "AbortError"].includes(error?.name) ? "touch_cancelled" : "touch_failed" };
  } finally {
    // The browser gives the focus back where it was.
    if (dialog.open) dialog.close();
    dialog.remove();
  }
}

// --- One request ---

async function run(words, queued, send, clock) {
  try {
    if (queued) await takeTurn(clock);
    const before = turns;
    const [sent, out] = [proofs, proving];
    let result = await send();
    // A plain 401 for a request that was on its way while a proof was, can be of the old cookie alone. A 401 changed
    // nothing on the server, so it is safe to send the request once more, when the new cookie is here.
    if (!queued && result.response.status === 401 && !asksTouch(result) && (out || proofs !== sent)) {
      clock.stand();
      await proving;
      clock.go();
      if (!clock.over) result = await send();
    }
    if (asksTouch(result) && result.answer.publicKey && !queued && !clock.over) {
      // Nobody said that this act can need a touch, so it takes its turn now. When another one ended since, the challenge
      // can be for the old cookie. The server did nothing yet, so the page asks for a new one.
      await takeTurn(clock);
      if (turns !== before) result = await send();
    }
    // After the limit the page said that no answer came. The act must not happen later.
    if (asksTouch(result) && result.answer.publicKey && !clock.over) {
      clock.stand();
      const { proof, word } = await askTouch(words, result.answer.publicKey);
      clock.go();
      if (word) return withLine({ response: { ok: false } }, word);
      clock.sentProof = true;
      result = await prove(send, proof);
    }
    if (result.response.status === 403 && result.answer?.error === "passkey_needed") return withLine(result, "passkey_needed");
    return result;
  } finally {
    clock.release();
  }
}

// `send(proof)` sends the request, the second time with the proof of the touch, and gives { response, answer }. `finish` makes
// the result of the caller of it, or throws. `words` name the act.
// The promise carries `limit`, for `answered`.
export function withTouch(words, queued, send, finish) {
  const clock = makeClock();
  return Object.assign(run(words, queued, send, clock).then(finish), { limit: clock.limit });
}
