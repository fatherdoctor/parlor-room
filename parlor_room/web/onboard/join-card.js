// The agents that ask to join (docs/designs/first-install.md, sections 4.1 to 4.3): what the server says about them, the four
// changes, the card "… wants to join", the two switches, and the status of an allowed agent whose chat is late. index.js puts
// these parts in their places, brings the switch to the dialog "New room", and says when to ask. The last part is the
// question for a chat name in the chat of a new agent.
import { answered } from "../core/api.js";
import { conversationHistory, events, lists, message } from "../core/legacy-dom.js";
import { me } from "../core/me.js";
import { createSlice, getState, subscribe, useStore } from "../core/store.js";
import { touchRefusal } from "../core/touch.js";
import { isStep } from "../messages/transcript-view.js";
import { text } from "../room-feed/members.js";
import { PitchCard, loadPitchStyle, parse, withRequest } from "../room-feed/pitch.js";
import { isAllowed } from "../room-feed/rename.js";
import { ask, refreshUntil, refusal } from "../rooms/new-room.js";
import { canName, nameAgent, openNames, skipName, useAgents } from "../sessions/names.js";
import { html, render, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

import { offerRulesAfterJoin } from "./rule-choice.js";

const DOCS = "https://github.com/fatherdoctor/parlor-room/blob/main/docs/linking-agents.md";
const ANSWER_MS = 8000;
// A read that gave nothing at all. The page cannot say then who asks, so it says that it cannot read them and that it
// asks again; it does not say that there are none, because the terminal of the agent tells its owner to press Allow.
const NO_ANSWER = "The requests to join cannot be read now. The page tries again.";

export const PROGRAMS = { claude: "Claude Code", codex: "Codex", agy: "Antigravity", gemini: "Gemini CLI" };
const WHY = { no_terminal: "It runs in a plain terminal.", owner_says_no: "Its owner did not allow this." };
const POWERS = { write: "You can write to it", wake: "Let rooms wake this agent" };
// The words of the dialog "Name and icon" (room-feed/rename.js).
const HANDLE_REFUSED = {
  invalid_handle: "2 to 20 letters, digits or -, with a letter or digit at both ends; not everyone, all, operator, you, room or notice.",
  handle_taken: "Another agent has this @ name. Choose another one.",
};

// --- What the server says ---

// `state` is "loading", "ready", "off" (the answers cannot be read, and `line` says why: the word of the server, or the
// words of a read that gave no answer) or "none" (404 or 403: the page is as before). `drafts` has for the ID of an agent
// what the person did in its card: { handle, write, wake, note }. The card can stand in two places at once, and both show
// the same.
const slice = createSlice("ui.agents", { state: "loading", line: "", agents: [], drafts: {} });
export const agentsState = (state = getState()) => state["ui.agents"];
const update = part => slice.update(current => ({ ...current, ...part }));

const STATES = ["asks", "not_now", "allowed", "taken_back"];
const isRow = row => typeof row?.id === "string" && typeof row.label === "string" && STATES.includes(row.state);

export const isAsking = agent => agent.state === "asks";
export const isPutOff = agent => agent.state === "not_now" || agent.state === "taken_back";

// The row of the chat that is open, when the person allowed its agent.
export const openAgent = state =>
  agentsState(state).agents.find(({ id, state: word }) => id === state.activeId && word === "allowed") ?? null;

let newest = 0;
let running = 0;

// One question at a time. After a change of its own the page asks at once (`again`), and an older answer on its way is dropped.
export async function loadAgents({ again = false } = {}) {
  if (running && !again) return;
  const turn = ++newest;
  running = turn;
  try {
    const answer = await answered(ask("/api/agents"), ANSWER_MS);
    if (turn !== newest) return;
    const agents = (Array.isArray(answer?.agents) ? answer.agents : []).filter(isRow);
    if (Array.isArray(answer?.agents) && answer.agents.every(isRow)) checkWaiting(agents, turn);
    const { state, agents: before, drafts } = agentsState();
    // The same answer draws nothing again.
    if (state === "ready" && JSON.stringify(agents) === JSON.stringify(before)) return;
    const open = new Set(agents.filter(agent => agent.state !== "allowed").map(({ id }) => id));
    update({ state: "ready", line: "", agents, drafts: Object.fromEntries(Object.entries(drafts).filter(([id]) => open.has(id))) });
  } catch (error) {
    if (turn !== newest) return;
    if ([401, 403, 404].includes(error.status)) update({ state: "none", line: "", agents: [], drafts: {} });
    // What the person typed stays until the answers can be read again.
    else if (error.status === 503) update({ state: "off", line: refusal(error), agents: [] });
    // No answer at all: the read took too long, or its connection broke. The page says so, asks again at the next read,
    // and a good answer clears the line. It keeps what it knew and what the person typed.
    else update({ state: "off", line: NO_ANSWER });
  } finally {
    if (running === turn) running = 0;
  }
}

function putRow(row) {
  if (isRow(row)) slice.update(current => ({ ...current, agents: current.agents.map(agent => agent.id === row.id ? row : agent) }));
}

function setDraft(id, part) {
  slice.update(current => {
    const { [id]: draft, ...rest } = current.drafts;
    return { ...current, drafts: part === null ? rest : { ...rest, [id]: { ...draft, ...part } } };
  });
}

// --- The four changes ---

const sending = new Set();

const listed = names => names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : names[0];

// The words of the dialog of the touch: who joins, and only what is on.
function joinWords(cards) {
  const gives = one => Object.entries({
    write: ["you can write to it", "you can write to"],
    wake: ["the room can wake it", "the room can wake"],
  }).map(([power, [it, names]]) => {
    const on = cards.filter(card => card[power]);
    return on.length ? (one ? it : `${names} ${listed(on.map(card => card.label))}`) : null;
  }).filter(Boolean).join(one ? ", " : "; ");
  const given = gives(cards.length === 1);
  return `allow ${listed(cards.map(card => card.label))} to join${given ? `: ${given}` : ""}`;
}

const POWER_WORDS = { write: label => `let the page write to ${label}`, wake: label => `let the room wake ${label}` };

const refusedWords = error => touchRefusal(error.answer?.error) ?? refusal(error);

// What a refusal means for the page: { field, words }. Without words the row says it all.
function settleRefusal(error, id, fields) {
  const word = error.answer?.error;
  const row = agentsState().agents.find(agent => agent.id === id);
  if (word === "answered" && isRow(error.answer.agent)) putRow(error.answer.agent);
  else if (error.status === 404) slice.update(current => ({ ...current, agents: current.agents.filter(agent => agent.id !== id) }));
  else if (Object.hasOwn(WHY, word ?? "") && row) {
    // The answer does not say which of the two it is. The next answer of the server does.
    const off = Object.fromEntries(Object.keys(POWERS).filter(key => fields[key] === true).flatMap(key => [[key, false], [`can_${key}`, false]]));
    putRow({ ...row, ...off, why: word });
  } else if (Object.hasOwn(HANDLE_REFUSED, word ?? "")) return { field: "handle", words: HANDLE_REFUSED[word] };
  else return { field: "", words: refusedWords(error) };
  void loadAgents({ again: true });
  return { field: "", words: "" };
}

// `route` is "allow", "not-now", "powers" or "take-back". The answer is null while another change of this agent runs, `{ done: true }`,
// or the refusal. `words` name an act that gives something.
export async function changeAgent(route, id, fields = {}, words) {
  if (sending.has(id)) return null;
  sending.add(id);
  try {
    const answer = await ask(`/api/agents/${route}`, { agent: id, ...fields }, words);
    const agent = agentsState().agents.find(agent => agent.id === id) ?? answer?.agent;
    if (route === "allow" && isRow(agent)) markWaiting([agent]);
    putRow(answer?.agent);
    void loadAgents({ again: true });
    return { done: true };
  } catch (error) {
    return settleRefusal(error, id, fields);
  } finally {
    sending.delete(id);
  }
}

// Several agents in one request, all or none. `cards` are { agent, label, handle, write, wake }. The answer is as of
// `changeAgent`; a refusal that names one of them stands at its card.
async function allowAll(cards) {
  if (cards.some(card => sending.has(card.agent))) return null;
  cards.forEach(card => sending.add(card.agent));
  try {
    const answer = await ask("/api/agents/allow", { agents: cards.map(({ label, ...card }) => card) }, joinWords(cards));
    markWaiting(cards.map(({ agent, label }) => ({ id: agent, label })));
    (answer?.agents ?? []).forEach(putRow);
    void loadAgents({ again: true });
    return { done: true };
  } catch (error) {
    const card = cards.find(({ agent }) => agent === error.answer?.refused);
    if (!card) return { words: refusedWords(error) };
    const result = settleRefusal(error, card.agent, card);
    if (result.words) setDraft(card.agent, { note: result });
    return { words: "" };
  } finally {
    cards.forEach(card => sending.delete(card.agent));
  }
}

// --- The chat that is late ---

// An agent that was allowed but whose chat did not come into view during the refresh. Its card is gone by then, so the
// status stands in its place — in the view of the first agent, or above the chat list where the cards stand — and its
// button reads the chat list again.
const waiting = createSlice("ui.agents.waiting", []);
export const waitingChats = (state = getState()) => state["ui.agents.waiting"];

function markWaiting(agents) {
  const ids = new Set(agents.map(({ id }) => id));
  // Only a read started after this approval can show that the link is gone.
  const approvedAfter = newest;
  waiting.update(rows => [
    ...rows.filter(row => !ids.has(row.id)),
    ...agents.map(({ id, label }) => ({ id, label, approvedAfter, gone: false })),
  ]);
}

function checkWaiting(agents, turn) {
  waiting.update(rows => {
    const next = rows.flatMap(row => {
      if (turn <= row.approvedAfter) return [row];
      const agent = agents.find(({ id }) => id === row.id);
      if (agent) return row.gone || agent.state === "taken_back" ? [] : [row];
      return [row.gone ? row : { ...row, gone: true }];
    });
    return next.length === rows.length && next.every((row, index) => row === rows[index]) ? rows : next;
  });
}

function dropWaiting(id) {
  waiting.update(rows => rows.filter(row => row.id !== id));
}

// Opens the chat of an allowed agent when its row is in the list. Answers false when the row did not arrive during
// the refresh.
async function openChat(id) {
  const gone = () => waitingChats().some(row => row.id === id && row.gone);
  const found = await refreshUntil(entries => gone() || entries.some(entry => entry.id === id));
  if (!found || gone()) return false;
  location.hash = `s=${encodeURIComponent(id)}`;
  // The card took the focus with it.
  if (document.activeElement === document.body) document.getElementById("history")?.focus({ preventScroll: true });
  return true;
}

// The status that stands after the card of an allowed agent is gone and its chat is not in the list yet. The button
// reads the chat list again and opens the chat when its row arrives; the allowance is not sent again.
export function WaitingChats() {
  const rows = useStore(waitingChats);
  const [busy, setBusy] = useState(false);
  if (!rows.length) return null;
  const lines = rows.map(({ id, label, gone }) =>
    html`<p key=${id} class="join-where" role="status">${gone
      ? `${label} is no longer linked. Join again to open its chat.`
      : `${label} was allowed. Its chat is not in the list yet.`}</p>`);

  async function refresh(event) {
    if (event.detail > 1 || busy) return;
    setBusy(true);
    try {
      const pending = waitingChats().filter(row => !row.gone);
      await loadAgents({ again: true });
      for (const { id } of pending) {
        const stillWaiting = waitingChats().some(row => row.id === id && !row.gone);
        const listed = getState().sessions?.some(entry => entry.id === id);
        if ((stillWaiting || listed) && await openChat(id)) dropWaiting(id);
      }
    } finally {
      setBusy(false);
    }
  }

  return html`
    <div class="join-waiting">
      ${lines}
      ${rows.some(row => !row.gone) && html`<button type="button" class="secondary" aria-disabled=${busy ? "true" : undefined}
        onClick=${refresh}>Refresh chat list</button>`}
    </div>
  `;
}

// The status must stand where the cards stand, also when the view of the first agent is not there: the card of a second
// agent stands above the chat list, and the dialog "Add another agent" goes at once after the Allow. The hosts below
// stand above the two chat lists while a row stands and the list is not empty; first-agent.js draws the status in its
// own view while the list is empty. A row goes as soon as its chat is in the list, also when the page's own refresh
// brings it in.
const hosts = lists.map(list => (list ? document.createElement("div") : null));
let drawn = false;

function waitingPlace(state = getState()) {
  const { sessions = [] } = state;
  const rows = waitingChats(state);
  const left = rows.filter(row => row.gone || !sessions.some(({ id }) => id === row.id));
  if (left.length !== rows.length) {
    waiting.update(() => left);
    return;
  }
  const stand = left.length > 0 && sessions.length > 0;
  if (stand && !drawn) {
    drawn = true;
    for (const host of hosts) if (host) render(html`<${WaitingChats} />`, host);
  }
  hosts.forEach((host, index) => {
    const list = lists[index];
    if (!list || !host) return;
    if (stand && !host.parentNode) list.insertBefore(host, list.firstChild);
    else if (!stand && host.parentNode === list) list.removeChild(host);
  });
}
subscribe(waitingPlace);

// --- The switches ---

let lastId = 0;
function useId() {
  const id = useRef(null);
  return id.current ??= `onboard-${++lastId}`;
}

function Switch({ words, on, can, why, onChange }) {
  const id = useId();
  const line = can ? null : WHY[why];
  return html`
    <div class="power">
      <label data-dim=${can ? undefined : "true"}>
        <input type="checkbox" role="switch" checked=${on} disabled=${!can} aria-describedby=${line ? id : undefined} onChange=${onChange} />
        <span>${words}</span>
      </label>
      ${line && html`<p class="power-line" id=${id}>${line}</p>`}
    </div>
  `;
}

// One switch of an agent that is allowed. `power` is "write" or "wake", and `onDone` runs after the server took the change.
export function PowerSwitch({ agent, power, onDone }) {
  const [wanted, setWanted] = useState(null);
  const [note, setNote] = useState("");
  const can = agent[`can_${power}`] === true;
  const on = can && (wanted ?? agent[power] === true);

  async function press(event) {
    const value = event.currentTarget.checked;
    // The box flips by itself, so it goes back while the first press is on its way.
    if (wanted !== null) {
      event.currentTarget.checked = on;
      return;
    }
    setWanted(value);
    setNote("");
    const result = await changeAgent("powers", agent.id, { [power]: value }, value ? POWER_WORDS[power](agent.label) : undefined);
    setWanted(null);
    if (result?.done) onDone?.();
    else setNote(result?.words ?? "");
  }

  return html`
    <div class="power-switch">
      <${Switch} words=${POWERS[power]} on=${on} can=${can} why=${agent.why} onChange=${press} />
      <p class="join-refusal" role="alert">${note}</p>
    </div>
  `;
}

// --- The card ---

const typedHandle = value => value.trim().replace(/^@+/, "").toLowerCase();

// A raw folder path would show the folder of the account of the agent, so the card shows the name of the folder alone.
const folderName = folder => String(folder ?? "").split("/").filter(Boolean).at(-1) ?? "";

// What a card shows now: the @ name, typed or proposed, and the two switches.
function shown(agent, draft = {}) {
  const isOn = power => agent[`can_${power}`] === true && draft[power] !== false;
  return { handle: draft.handle ?? text(agent.handle) ?? "", write: isOn("write"), wake: isOn("wake") };
}

// `onDone` runs when the server took an answer. `focus` is true when a press of the person opened the card.
export function JoinCard({ agent, onDone, focus = false }) {
  const { id, label } = agent;
  const draft = useStore(state => agentsState(state).drafts[id]) ?? {};
  const part = useId();
  const root = useRef(null);
  const field = useRef(null);
  useLayoutEffect(() => { if (focus) root.current.focus(); }, []);

  const now = shown(agent, draft);
  const { handle } = now;
  const note = draft.note ?? { field: "", words: "" };
  const folder = folderName(agent.folder);

  function refuse(result) {
    setDraft(id, { note: result });
    if (result.field === "handle") field.current?.focus();
  }

  async function allow(event) {
    event.preventDefault();
    const name = typedHandle(handle);
    if (!name) return refuse({ field: "handle", words: HANDLE_REFUSED.invalid_handle });
    setDraft(id, { note: undefined });
    const fields = { ...now, handle: name };
    const result = await changeAgent("allow", id, fields, joinWords([{ label, ...fields }]));
    if (!result) return undefined;
    if (!result.done) return result.words ? refuse(result) : undefined;
    setDraft(id, null);
    onDone?.();
    await offerRulesAfterJoin(agent);
    await openChat(id);
  }

  async function notNow() {
    setDraft(id, { note: undefined });
    const result = await changeAgent("not-now", id);
    if (!result) return;
    if (!result.done) {
      if (result.words) refuse(result);
      return;
    }
    setDraft(id, null);
    onDone?.();
  }

  // The second press of a double click sends nothing, also when the first one was refused at once.
  const once = event => { if (event.detail > 1) event.preventDefault(); };
  return html`
    <section class="join-card" ref=${root} tabindex="-1" data-agent=${id} aria-labelledby=${`${part}-title`}>
      <form noValidate onSubmit=${allow}>
        <h2 id=${`${part}-title`}>${label} wants to join</h2>
        <p class="join-where"><span>${PROGRAMS[agent.program] ?? agent.program}</span>${folder && html` · <span
          class="folder">${folder}</span>`}</p>
        <label class="join-label" for=${`${part}-handle`}>@ name</label>
        <div class="join-handle">
          <span aria-hidden="true">@</span>
          <input id=${`${part}-handle`} type="text" ref=${field} autocomplete="off" autocapitalize="none" spellcheck=${false} required
            value=${handle} aria-invalid=${note.field === "handle" ? "true" : "false"} aria-describedby=${`${part}-note`}
            onInput=${event => setDraft(id, { handle: event.currentTarget.value })} />
        </div>
        <p class="join-refusal" id=${`${part}-note`} role="alert">${note.field === "handle" ? note.words : ""}</p>
        ${Object.entries(POWERS).map(([power, words]) => html`<${Switch} key=${power} words=${words} on=${now[power]}
          can=${agent[`can_${power}`] === true} why=${agent.why}
          onChange=${event => setDraft(id, { [power]: event.currentTarget.checked })} />`)}
        <p class="join-refusal" role="alert">${note.field ? "" : note.words}</p>
        <div class="join-actions">
          <button type="button" class="secondary" onClick=${event => { if (event.detail <= 1) void notNow(); }}>Not now</button>
          <button type="submit" class="primary" onClick=${once}>Allow</button>
        </div>
      </form>
      ${isAsking(agent) && agent.permission_guide === true && html`<p class="join-where">
        <a href=${DOCS} target="_blank" rel="noopener noreferrer">To answer its permission questions here, its owner turns this on once on that computer.</a>
      </p>`}
    </section>
  `;
}

// One answer for all the cards, with one touch.
function AllowAll({ agents, onDone }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  async function press(event) {
    if (event.detail > 1 || busy) return;
    const { drafts } = agentsState();
    const cards = agents.map(agent => {
      const card = shown(agent, drafts[agent.id]);
      return { agent: agent.id, label: agent.label, ...card, handle: typedHandle(card.handle) };
    });
    // A name that is missing is not guessed, and then nothing is sent.
    const unnamed = cards.filter(card => !isAllowed(card.handle));
    for (const { agent } of cards) setDraft(agent, { note: undefined });
    for (const { agent } of unnamed) setDraft(agent, { note: { field: "handle", words: HANDLE_REFUSED.invalid_handle } });
    setNote(unnamed.length ? `Give ${listed(unnamed.map(card => card.label))} a valid @ name first.` : "");
    if (unnamed.length) return;
    setBusy(true);
    const result = await allowAll(cards);
    setBusy(false);
    if (!result) return;
    if (!result.done) {
      setNote(result.words);
      return;
    }
    for (const { agent } of cards) setDraft(agent, null);
    onDone?.();
    // The list of chats shows them now, as after one "Allow". No chat opens.
    await refreshUntil(entries => cards.every(card => entries.some(entry => entry.id === card.agent)));
  }

  return html`
    <div class="join-all">
      <button type="button" class="primary" aria-disabled=${busy ? "true" : undefined}
        onClick=${press}>Allow all ${agents.length}</button>
      <p class="join-where">${agents.map(agent => agent.label).join(", ")}</p>
      <p class="join-refusal" role="alert">${note}</p>
    </div>
  `;
}

// The cards of all agents that ask, or the quiet line while the answers cannot be read.
export function JoinCards({ onDone }) {
  const { state, line, agents } = useStore(agentsState);
  const passkeys = useStore(state => me(state).mode === "passkey");
  if (state === "off") return html`<p class="agents-line">${line}</p>`;
  const asking = agents.filter(isAsking);
  return [
    passkeys && asking.length > 1 ? html`<${AllowAll} key="all" agents=${asking} onDone=${onDone} />` : null,
    ...asking.map(agent => html`<${JoinCard} key=${agent.id} agent=${agent} onDone=${onDone} />`),
  ];
}

// --- The question for a chat name ---

// "Give NAME a chat name?" in the agent's own chat. `writes` says that the page can write to the agent, so it can be asked.
function NameQuestion({ entry, writes }) {
  const title = useId();
  const root = useRef(null);
  const skipping = useRef(false);
  const [note, setNote] = useState("");
  // The card can go with the button that has the focus.
  useLayoutEffect(() => {
    const node = root.current;
    return () => { if (node.contains(document.activeElement)) conversationHistory.focus({ preventScroll: true }); };
  }, []);

  function askForPitch() {
    message.value = withRequest(message.value);
    message.dispatchEvent(new Event("input", { bubbles: true }));
    message.focus();
  }

  function nameIt() {
    // The dialog gives the focus back to what had it, and a saved name takes this card away.
    conversationHistory.focus({ preventScroll: true });
    openNames(entry.id);
  }

  async function skip(event) {
    if (skipping.current || event.detail > 1) return;
    skipping.current = true;
    setNote("");
    try {
      await skipName(entry.id);
    } catch {
      setNote("This did not work. Try again.");
    } finally {
      skipping.current = false;
    }
  }

  return html`
    <section class="name-question" ref=${root} aria-labelledby=${title}>
      <h2 id=${title}>Give ${entry.label} a chat name?</h2>
      <div>
        ${writes && html`<button type="button" class="secondary" onClick=${askForPitch}>Ask for a pitch</button>`}
        <button type="button" class="secondary" aria-haspopup="dialog" onClick=${nameIt}>Name it yourself</button>
        <button type="button" class="secondary" onClick=${skip}>Skip</button>
      </div>
      <p role="alert">${note}</p>
    </section>
  `;
}

// The state of a chat is changed in place, so the store tells nobody. Each draw of the messages writes to #events.
function useTalk() {
  const [, redraw] = useState(0);
  useEffect(() => {
    const observer = new MutationObserver(() => redraw(count => count + 1));
    observer.observe(events, { childList: true });
    return () => observer.disconnect();
  }, []);
  return useStore(({ chats, activeId }) => chats?.[activeId]) ?? null;
}

const NEAR_END = 100;

// Under the messages of an agent's own chat: the pitch of its last reply, and the question while the server says that it
// stands (`given.ask_name`).
function ChatName() {
  const talk = useTalk();
  const entries = useStore(state => state.sessions) ?? [];
  const activeId = useStore(state => state.activeId);
  const names = useStore(canName);
  const agent = useStore(openAgent);
  const { byEntry } = useAgents(entries);
  const entry = entries.find(({ id, kind }) => id === activeId && kind !== "room");
  const member = entry && byEntry.get(entry.id);
  // A window of older messages around a search result is not the end of the talk.
  const shown = names && Boolean(member) && !talk?.found;
  const reply = shown ? (talk?.events ?? []).findLast(item => item.role === "assistant" && !isStep(item)) : null;
  const pitch = reply ? parse(reply.text) : null;
  const asks = shown && entry.given?.ask_name === true;
  const pitched = pitch ? reply.id : null;
  // Measured before this draw changes the height. A reader who is further up stays there.
  const { scrollHeight, scrollTop, clientHeight } = conversationHistory;
  const nearEnd = scrollHeight - scrollTop - clientHeight < NEAR_END;
  useLayoutEffect(() => {
    if (nearEnd && (asks || pitched !== null)) conversationHistory.scrollTop = conversationHistory.scrollHeight;
  }, [activeId, asks, pitched]);
  return [
    pitch && html`<${PitchCard} key=${`pitch ${activeId} ${pitched}`} member=${{ ...member, handle: agent?.handle ?? member.handle }}
      pitch=${pitch} save=${values => nameAgent(entry.id, values)} />`,
    asks && html`<${NameQuestion} key=${`question ${activeId}`} entry=${entry} writes=${agent?.write === true && entry.send === true} />`,
  ];
}

if (conversationHistory) {
  // Before the first list nobody is signed in.
  const stop = subscribe(({ site }) => {
    if (!site) return;
    stop();
    queueMicrotask(() => {
      loadPitchStyle();
      const host = document.createElement("div");
      host.className = "chat-name";
      conversationHistory.append(host);
      render(html`<${ChatName} />`, host);
    });
  });
}
