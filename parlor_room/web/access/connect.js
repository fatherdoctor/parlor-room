// The card "New device wants to connect": an owner lets a new computer in by the number that it shows. Only for an owner of
// a site in passkey mode; for everybody else nothing is asked and nothing is drawn.
//
//   GET  /api/connect/waiting                        -> {waiting: [{id, kind, name, age_seconds, expires_in, choices}],
//                                                        accounts: [{id, label}], default_account}
//   POST /api/connect/approve  {id, number, account} -> takes a touch (core/touch.js)
//   POST /api/connect/deny     {id}                  -> "Not me", without a touch
//
// Only a press on a number approves, and it approves one request. The page never does it by itself.
import { answered, readWithin, request } from "../core/api.js";
import { conversationHistory, drawer, lists, rail, sessionsButton } from "../core/legacy-dom.js";
import { can, me, refreshMe } from "../core/me.js";
import { createSlice, getState, subscribe, useStore } from "../core/store.js";
import { HISTORY_FULL, touchRefusal } from "../core/touch.js";
import { PHONE } from "../shell/phone.js";
import { html, render, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { kindColor, listOf } from "./devices_parts.js";
import { ANSWER_MS } from "./link-once.js";

const TITLE = "New device wants to connect";
const RULE = "Tap the number on the screen in front of you. If you did not just press Connect, tap Not me.";
const APPROVED = "The computer can now make its passkey.";
const NO_ROOM = "No account has room for another passkey. Remove one in Settings first.";
const NOT_DENIED = "“Not me” may not have reached the server. If the request is still here, tap it again.";
const SAID_MS = 60000;
const ANNOUNCE_MS = 100;

// --- What the server says ---

// `acts` has for the ID of a request what the person did with its card: { account, busy, gone }. `said` is the line about the
// last answer. A card can stand in several places at once, and all of them show the same.
const slice = createSlice("ui.connect", { waiting: [], accounts: [], chosen: null, acts: {}, said: "" });
const connectState = (state = getState()) => state["ui.connect"];
const update = part => slice.update(current => ({ ...current, ...part }));
const setAct = (id, part) => slice.update(current =>
  ({ ...current, acts: { ...current.acts, [id]: { ...current.acts[id], ...part } } }));

const isAsked = (state = getState()) => can("administer", state) && me(state).mode === "passkey";
const wordOf = ({ name }) => (typeof name === "string" && name ? name : "New device");

const announced = new Set();

function show(answer) {
  const waiting = listOf(answer?.waiting).filter(({ choices }) => Array.isArray(choices));
  const fresh = waiting.filter(({ id }) => !announced.has(id));
  for (const { id } of fresh) announced.add(id);
  update({ waiting, accounts: listOf(answer?.accounts), chosen: answer?.default_account ?? null });
  announce(fresh.map(row => `${TITLE}: ${wordOf(row)}.`).join(" "));
}

let newest = 0;
let running = 0;

// One question at a time. A tap makes each answer that is still on its way old, and an old answer is dropped.
async function loadWaiting({ again = false } = {}) {
  if (!isAsked() || document.hidden || (running && !again)) return;
  const turn = ++newest;
  running = turn;
  try {
    const answer = await readWithin("/api/connect/waiting", ANSWER_MS);
    if (turn === newest) show(answer);
  } catch (error) {
    // With no answer the page keeps what it knew, and asks again with the next refresh.
    if (turn === newest && [401, 403, 404].includes(error.status)) update({ waiting: [], accounts: [], chosen: null });
  } finally {
    if (running === turn) running = 0;
  }
}

// Asks now and then again and again: with each refresh of the list of sessions, or every `pace` milliseconds when a view
// wants its own pace. The answer is a function that ends it.
export function followWaiting(pace) {
  void loadWaiting();
  if (pace) {
    const timer = setInterval(() => void loadWaiting(), pace);
    return () => clearInterval(timer);
  }
  // The list is a new array after each refresh, every 10 seconds, and there is none while the page is hidden.
  let { sessions } = getState();
  return subscribe(state => {
    if (state.sessions === sessions) return;
    ({ sessions } = state);
    void loadWaiting();
  });
}

// --- What is said ---

let region = null;
let queued = [];
let announceTimer;

// For a screen reader, once and politely. The cards say nothing by themselves, because each one can stand in two places.
// While a dialog is open a screen reader hears only what is inside it.
function announce(words) {
  if (!words) return;
  if (!region) {
    region = document.createElement("p");
    region.className = "visually-hidden connect-announcer";
    region.setAttribute("role", "status");
  }
  queued.push(words);
  const place = [...document.querySelectorAll("dialog[open]")].at(-1) ?? document.body;
  region.textContent = "";
  if (region.parentNode !== place) place.append(region);
  clearTimeout(announceTimer);
  // A region that comes with its words is often not read.
  announceTimer = setTimeout(() => {
    region.textContent = queued.join(" ");
    queued = [];
  }, ANNOUNCE_MS);
}

let saidTimer;

// The line above the cards. It goes with the next tap, or after a minute.
function say(words) {
  clearTimeout(saidTimer);
  update({ said: words });
  if (words) saidTimer = setTimeout(() => update({ said: "" }), SAID_MS);
  announce(words);
}

// --- The two answers of the person ---

// What a refusal of an approval means: `ends` when the request is over, and the words for the person.
function refusal({ status, error, message }) {
  const ended = {
    wrong_number: "That was not the number. The request ended: press Connect again on the computer.",
    unknown_request: "This request is gone. Press Connect again on the computer.",
    history_full: HISTORY_FULL,
    passkeys_full: "Not connected: this account has no room for another passkey. Remove one, then press Connect again on the computer.",
    account_off: "Not connected: this account is turned off. Press Connect again on the computer.",
  };
  if (Object.hasOwn(ended, error ?? "")) return { ends: true, words: ended[error] };
  const stays = words => ({ ends: false, words });
  if (error === "touch_cancelled") return stays("");
  // core/touch.js has the words for these.
  if (error === "touch_failed" || error === "passkey_needed") return stays(message);
  if (touchRefusal(error)) return stays(touchRefusal(error));
  if (error === "connect_closed") {
    return stays("Too many tries in this hour. A one-time link still works: Settings, Devices, Add a device.");
  }
  if (error === "link_mode") return stays("Not connected: passkeys are off on this site now.");
  if (status === 401) return stays("Not connected: this device has no access now.");
  if (status === 403) return stays("Not connected: you may not connect a device.");
  if (status === 429) return stays("Too many tries. Wait a little, then try again.");
  if (status === undefined) return stays("No answer came. Look at the computer before you try again.");
  return stays("Could not connect the device. Try again.");
}

const sending = new Set();

// False while another answer of this card is on its way.
function begin(id) {
  if (sending.has(id)) return false;
  sending.add(id);
  newest += 1;
  setAct(id, { busy: true });
  say("");
  return true;
}

function finish(id, { ends, words }) {
  sending.delete(id);
  setAct(id, { busy: false, gone: ends });
  if (words) say(words);
  void loadWaiting({ again: true });
}

async function approve(row, number, account) {
  if (!account) {
    say(NO_ROOM);
    return;
  }
  if (!begin(row.id)) return;
  const whose = account.id === me(getState()).account ? "" : ` for ${account.label || "No name"}`;
  let result = { ends: true, words: APPROVED };
  try {
    await answered(request("/api/connect/approve", { id: row.id, number, account: account.id },
      `connect ${wordOf(row)} (${number})${whose}`), ANSWER_MS);
  } catch (error) {
    result = refusal(error);
    if (error.status === 401) void refreshMe();
  }
  finish(row.id, result);
}

async function deny(id) {
  if (!begin(id)) return;
  setAct(id, { gone: true });
  let result = { ends: true, words: "" };
  try {
    await answered(request("/api/connect/deny", { id }), ANSWER_MS);
  } catch (error) {
    // 404: the request was over already.
    if (error.status !== 404) result = { ends: false, words: NOT_DENIED };
  }
  finish(id, result);
}

// --- The card ---

function pictureOf(kind) {
  if (kind === "computer") return html`<rect x="3" y="4" width="18" height="12" rx="2" /><path d="M8 20h8M12 16v4" />`;
  if (kind === "phone") return html`<rect x="6" y="2.5" width="12" height="19" rx="2.5" /><path d="M10.5 18h3" />`;
  if (kind === "tablet") return html`<rect x="4" y="3" width="16" height="18" rx="2" /><path d="M10.5 17.5h3" />`;
  return html`<rect x="5" y="6" width="14" height="12" rx="2.5" /><circle cx="12" cy="12" r="1.5" />`;
}

function ageWords(seconds) {
  if (!(seconds >= 1)) return "just now";
  const [count, unit] = seconds < 60 ? [Math.floor(seconds), "second"] : [Math.floor(seconds / 60), "minute"];
  return `${count} ${unit}${count === 1 ? "" : "s"} ago`;
}

let lastId = 0;
function useId() {
  const id = useRef(null);
  return id.current ??= `connect-${++lastId}`;
}

// The second press of a double click sends nothing, also when the first one was refused at once.
const once = act => event => { if (event.detail <= 1) act(); };

function ConnectCard({ row, act, accounts, chosen }) {
  const part = useId();
  const root = useRef(null);
  // The card goes with the button that has the focus.
  useLayoutEffect(() => {
    const node = root.current;
    return () => {
      if (node.contains(document.activeElement)) node.closest(".connect-cards")?.focus({ preventScroll: true });
    };
  }, []);
  const account = accounts.find(({ id }) => id === act.account) ?? accounts.find(({ id }) => id === chosen) ?? accounts[0];
  const off = act.busy ? "true" : undefined;
  // The device word is a hint that the other browser gave about itself. It is only ever the text of a node, never markup.
  return html`
    <section class="connect-card" ref=${root} data-request=${row.id} aria-labelledby=${`${part}-title ${part}-device`}>
      <div class="connect-head">
        <div class="tile" data-color=${kindColor(row.kind)} aria-hidden="true">
          <svg viewBox="0 0 24 24">${pictureOf(row.kind)}</svg>
        </div>
        <div class="connect-words">
          <h2 id=${`${part}-title`}>${TITLE}</h2>
          <p class="connect-device" id=${`${part}-device`}>${`${wordOf(row)} · ${ageWords(row.age_seconds)}`}</p>
        </div>
      </div>
      <p class="connect-rule" id=${`${part}-rule`}>${RULE}</p>
      ${accounts.length > 1 ? html`
        <label class="connect-account">
          <span>Account that gets the passkey</span>
          <select disabled=${Boolean(act.busy)} value=${account.id}
                  onChange=${event => setAct(row.id, { account: event.currentTarget.value })}>
            ${accounts.map(({ id, label }) => html`
              <option key=${id} value=${id} selected=${id === account.id}>${label || "No name"}</option>
            `)}
          </select>
        </label>
      ` : null}
      <div class="connect-numbers" role="group" aria-labelledby=${`${part}-rule`}>
        ${row.choices.map(number => html`
          <button type="button" key=${number} aria-disabled=${off}
                  onClick=${once(() => void approve(row, number, account))}>${number}</button>
        `)}
      </div>
      <div class="connect-actions">
        <button type="button" class="secondary" aria-disabled=${off} aria-describedby=${`${part}-device`}
                onClick=${once(() => void deny(row.id))}>Not me</button>
      </div>
    </section>
  `;
}

// The line about the last answer, and one card for each request that waits. The box stays when it is empty, so that it can
// take the focus of a card that goes.
export function ConnectCards() {
  const { waiting, accounts, chosen, acts, said } = useStore(connectState);
  if (!useStore(isAsked)) return null;
  return html`
    <div class="connect-cards" tabindex="-1" role="group" aria-label="Devices that want to connect">
      ${said ? html`<p class="connect-said" key="said">${said}</p>` : null}
      ${waiting.filter(({ id }) => !acts[id]?.gone).map(row => html`
        <${ConnectCard} key=${row.id} row=${row} act=${acts[row.id] ?? {}} accounts=${accounts} chosen=${chosen} />
      `)}
    </div>
  `;
}

// --- The button above an open chat of a phone ---

// On a phone the chat lists are out of sight while a chat or another view is open, and the cards with them. Without a chat
// the list is the page (shell/layout.css), and then the card itself is in sight.
const OPEN_VIEW = ".workspace:is(:not([data-fresh]), :has(> .conversation > .active-view:not([hidden])))";
const WAITING_CSS = `
.connect-waiting { display: none; }
@media ${PHONE} {
  ${OPEN_VIEW}:has(> .connect-waiting:not(:empty)) { grid-template-rows: auto minmax(0, 1fr) auto; }
  ${OPEN_VIEW} > .connect-waiting:not(:empty) {
    display: grid;
    grid-row: 1;
    padding: max(.25rem, var(--corner-top)) max(.5rem, var(--corner-side)) .25rem;
    background: var(--panel);
  }
  ${OPEN_VIEW} > .connect-waiting:not(:empty) ~ .conversation { grid-row: 2; }
  ${OPEN_VIEW} > .connect-waiting:not(:empty) ~ .passkey-note { grid-row: 3; }
}`;

function showCards() {
  // The text of an earlier search keeps the results in the place of the cards.
  const field = document.getElementById("drawer-search-field");
  if (field?.value) {
    field.value = "";
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }
  if (!drawer.open) sessionsButton.click();
  drawer.querySelector(".connect-cards")?.focus();
}

function WaitingButton() {
  const { waiting, acts } = useStore(connectState);
  const shown = useStore(isAsked) && waiting.some(({ id }) => !acts[id]?.gone);
  const button = useRef(null);
  const returnFocus = !shown && button.current === document.activeElement;
  // The button takes its room from the chat. Who reads the end stays there, so this is measured before the change.
  const { scrollHeight, scrollTop, clientHeight } = conversationHistory;
  const atEnd = scrollHeight - scrollTop - clientHeight < 4;
  useLayoutEffect(() => {
    if (atEnd) conversationHistory.scrollTop = conversationHistory.scrollHeight;
    // A request can expire while someone is on the button.
    if (returnFocus) sessionsButton.focus({ preventScroll: true });
  }, [shown]);
  if (!shown) return null;
  return html`<button ref=${button} type="button" aria-haspopup="dialog" aria-controls="session-drawer"
                     onClick=${showCards}>${TITLE}</button>`;
}

function startWaitingButton() {
  // The styles come this way because the page allows no inline style.
  if (!document.adoptedStyleSheets) return;
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(WAITING_CSS);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  const host = document.createElement("div");
  host.className = "connect-waiting";
  rail.before(host);
  render(html`<${WaitingButton} />`, host);
}

// --- The places ---

// The cards stand before each chat list and not in it: the join cards of onboard/index.js go to the top of the list itself,
// so the order of the two is the same after every refresh.
function start() {
  for (const list of lists) {
    const host = document.createElement("div");
    host.className = "connect-place";
    list.before(host);
    render(html`<${ConnectCards} />`, host);
  }
  startWaitingButton();
  followWaiting();
  window.addEventListener("focus", () => void loadWaiting());
}

export function startConnect() {
  // Before the first list nobody is signed in.
  const stop = subscribe(({ site }) => {
    if (!site) return;
    stop();
    queueMicrotask(start);
  });
}
