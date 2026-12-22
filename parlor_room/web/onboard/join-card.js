// The agents that ask to join (docs/designs/first-install.md, sections 4.1 to 4.3): what the server says about them, the four
// changes, the card "… wants to join" and the two switches. This file knows no page element, so the dialog "New room" can
// import it in a test without a page; index.js puts the parts in their places and says when to ask.
import { answered } from "../core/api.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { text } from "../room-feed/members.js";
import { ask, refreshUntil, refusal } from "../rooms/new-room.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const ANSWER_MS = 8000;

export const PROGRAMS = { claude: "Claude Code", codex: "Codex", agy: "Antigravity", gemini: "Gemini CLI" };
const WHY = { no_terminal: "It runs in a plain terminal.", owner_says_no: "Its owner did not allow this." };
const POWERS = { write: "You can write to it", wake: "The room can wake it" };
// The words of the dialog "Name and icon" (room-feed/rename.js).
const HANDLE_REFUSED = {
  invalid_handle: "2 to 20 letters, digits or -, with a letter or digit at both ends; not everyone, all, operator, you, room or notice.",
  handle_taken: "Another agent has this @ name. Choose another one.",
};

// --- What the server says ---

// `state` is "loading", "ready", "off" (503: `line` says why) or "none" (404 or 403: the page is as before). `drafts` has for
// the ID of an agent what the person did in its card: { handle, write, wake, note }. The card can stand in two places at
// once, and both show the same.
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
    // With no answer the page keeps what it knew, and asks again with the next refresh.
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
  else return { field: "", words: refusal(error) };
  void loadAgents({ again: true });
  return { field: "", words: "" };
}

// `route` is "allow", "not-now", "powers" or "take-back". The answer is null while another change of this agent runs, `{ done: true }`,
// or the refusal.
export async function changeAgent(route, id, fields = {}) {
  if (sending.has(id)) return null;
  sending.add(id);
  try {
    const answer = await ask(`/api/agents/${route}`, { agent: id, ...fields });
    putRow(answer?.agent);
    void loadAgents({ again: true });
    return { done: true };
  } catch (error) {
    return settleRefusal(error, id, fields);
  } finally {
    sending.delete(id);
  }
}

async function openChat(id) {
  if (!await refreshUntil(entries => entries.some(entry => entry.id === id))) return;
  location.hash = `s=${encodeURIComponent(id)}`;
  // The card took the focus with it.
  if (document.activeElement === document.body) document.getElementById("history")?.focus({ preventScroll: true });
}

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
    const result = await changeAgent("powers", agent.id, { [power]: value });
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

// `onDone` runs when the server took an answer. `focus` is true when a press of the person opened the card.
export function JoinCard({ agent, onDone, focus = false }) {
  const { id, label } = agent;
  const draft = useStore(state => agentsState(state).drafts[id]) ?? {};
  const part = useId();
  const root = useRef(null);
  const field = useRef(null);
  useLayoutEffect(() => { if (focus) root.current.focus(); }, []);

  const handle = draft.handle ?? text(agent.handle) ?? "";
  const isOn = power => agent[`can_${power}`] === true && draft[power] !== false;
  const note = draft.note ?? { field: "", words: "" };

  function refuse(result) {
    setDraft(id, { note: result });
    if (result.field === "handle") field.current?.focus();
  }

  async function allow(event) {
    event.preventDefault();
    const name = typedHandle(handle);
    if (!name) return refuse({ field: "handle", words: HANDLE_REFUSED.invalid_handle });
    setDraft(id, { note: undefined });
    const result = await changeAgent("allow", id, { handle: name, write: isOn("write"), wake: isOn("wake") });
    if (!result) return undefined;
    if (!result.done) return result.words ? refuse(result) : undefined;
    setDraft(id, null);
    onDone?.();
    return openChat(id);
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
        <p class="join-where"><span>${PROGRAMS[agent.program] ?? agent.program}</span> · <span class="folder">${agent.folder}</span></p>
        <label class="join-label" for=${`${part}-handle`}>@ name</label>
        <div class="join-handle">
          <span aria-hidden="true">@</span>
          <input id=${`${part}-handle`} type="text" ref=${field} autocomplete="off" autocapitalize="none" spellcheck=${false} required
            value=${handle} aria-invalid=${note.field === "handle" ? "true" : "false"} aria-describedby=${`${part}-note`}
            onInput=${event => setDraft(id, { handle: event.currentTarget.value })} />
        </div>
        <p class="join-refusal" id=${`${part}-note`} role="alert">${note.field === "handle" ? note.words : ""}</p>
        ${Object.entries(POWERS).map(([power, words]) => html`<${Switch} key=${power} words=${words} on=${isOn(power)}
          can=${agent[`can_${power}`] === true} why=${agent.why}
          onChange=${event => setDraft(id, { [power]: event.currentTarget.checked })} />`)}
        <p class="join-refusal" role="alert">${note.field ? "" : note.words}</p>
        <div class="join-actions">
          <button type="button" class="secondary" onClick=${event => { if (event.detail <= 1) void notNow(); }}>Not now</button>
          <button type="submit" class="primary" onClick=${once}>Allow</button>
        </div>
      </form>
    </section>
  `;
}

// The cards of all agents that ask, or the quiet line while the answers cannot be read.
export function JoinCards({ onDone }) {
  const { state, line, agents } = useStore(agentsState);
  if (state === "off") return html`<p class="agents-line">${line}</p>`;
  return agents.filter(isAsking).map(agent => html`<${JoinCard} key=${agent.id} agent=${agent} onDone=${onDone} />`);
}
