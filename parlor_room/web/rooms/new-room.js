// "New room": its button, its dialog, and the list of agents that the room's own menu shows too
// (docs/designs/rooms-from-the-page.md, section 11). On a phone the button stands in the heading of the chat list, on a
// wide page in a row above the list. This file looks for no page element when it is imported, so the room's view can import
// it in a test without a page; index.js connects it.
import { answered, exchange } from "../core/api.js";
import { can } from "../core/me.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { Face, formalName, memberName, text, useMembers } from "../room-feed/members.js";
import { html, render, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { beginRoom } from "./first-line.js";

const DOCS = "https://github.com/fatherdoctor/parlor-room/blob/main/docs/linking-agents.md";
const MAX_LABEL = 60;
// The limit of the server for one room.
const MAX_AGENTS = 8;
export const FAILED = "This did not work. Try again.";

// --- What the server says about its rooms ---

// `state` is "loading", "ready", "off" (503: `line` says why) or "none" (404: an older server). `read` is true once
// `sessions`, the agents that can be ticked, came from the server. `takes` is true when an agent can read in a room that is
// made here: until the server says so (`takes_agents`), nothing offers a new room. `open` is true while the dialog is open.
// `deleted` is { name, unsent } of the open room that another device deleted, and `pending` a line about the files of a deleted one.
const slice = createSlice("ui.rooms", { state: "loading", line: "", read: false, takes: false, sessions: [], open: false,
  deleted: null, pending: "" });
export const roomsState = state => state["ui.rooms"];
const offered = ({ state, takes }) => state === "off" || (state === "ready" && takes);
// Making a room is for an owner. The server does not check the role yet (core/me.js).
export const canMakeRooms = (state = getState()) => can("administer", state) && offered(roomsState(state));
export const change = part => slice.update(rooms => ({ ...rooms, ...part }));

// A refusal of these routes names more than its word: the line, the limit, the agent. So this one has its own error, with
// `status` and the whole `answer`, which `request` of core/api.js keeps on `error.answer` too. `words` name an act that can
// need a touch, as for `request`.
export function ask(path, body, words) {
  return exchange(path, body, words, ({ response, answer, line }) => {
    if (response.ok) return answer;
    throw Object.assign(new Error(line ?? "Parlor Room request failed"), { status: response.status, answer: answer ?? {} });
  });
}

// A refusal in one sentence. `nameOf` gives the name of an agent by its ID.
export function refusal(error, nameOf) {
  const { status, answer = {} } = error;
  const word = text(answer.error) ?? "";
  if (text(answer.line)) return answer.line;
  // The server names the limit it hit (`limit` and `most`, catalog.py); an older one says only the word, and then all
  // three stand, as before.
  if (word === "limit") {
    const most = Number.isSafeInteger(answer.most) ? answer.most : MAX_AGENTS;
    if (answer.limit === "rooms") return `This is over a limit: ${most} rooms on a site.`;
    if (answer.limit === "agents") return `This is over a limit: ${most} agents in a room.`;
    if (answer.limit === "rooms_of_agent") return `This is over a limit: ${most} rooms for one agent.`;
    return "This is over a limit: 8 rooms on a site, 8 agents in a room, 8 rooms for one agent.";
  }
  if (status === 410 || word === "unknown_room") return "This room was deleted.";
  if (word === "not_linked") return `${nameOf?.(answer.agent) ?? "An agent"} is not linked now.`;
  if (word === "handle_taken") return `${nameOf?.(answer.agent) ?? "An agent"} has the same @ name as another agent here.`;
  if (/taken/.test(word)) return "Another room has this name. Choose another one.";
  if (/label|name/.test(word)) return `A name has 1 to ${MAX_LABEL} visible characters.`;
  if (status === 401) return "This device has no access now.";
  // An answer that already is a sentence and no word for a program.
  return status === 503 && /\s/.test(word) ? word : FAILED;
}

let newest = 0;

// Reads the rooms and the agents. The answer is also given back, or null when there was none.
export async function loadRooms() {
  const turn = ++newest;
  try {
    const answer = await ask("/api/rooms");
    const sessions = (Array.isArray(answer?.sessions) ? answer.sessions : [])
      .filter(session => typeof session?.id === "string" && session.kind !== "runner");
    if (turn === newest) change({ state: "ready", line: "", read: true, takes: answer?.takes_agents === true, sessions });
    return answer;
  } catch (error) {
    if (turn !== newest) return null;
    if (error.status === 404 || error.status === 401) change({ state: "none", line: "", read: false, sessions: [] });
    else if (error.status === 503) {
      const line = refusal(error);
      change({ state: "off", line: line === FAILED ? "Rooms cannot be made now." : line, read: false, sessions: [] });
    }
    // A read that failed for any other reason: the page keeps what it has, and the dialogs say that the list is not
    // there. Each of them asks again when it opens, so "Close this and try again" is a way, not a dead end.
    else change({ state: "ready", line: "", read: false });
    return null;
  }
}

// --- The chat list after a change ---

let refreshList = async () => {};
let showList = () => {};
export function connectList(refresh, show) {
  refreshList = refresh;
  showList = show;
}

// The rooms that this device deletes: their end is no news here.
export const deletedHere = new Set();

// Asks for the list until `done(sessions)`. The page skips a refresh while another one runs, and that one can have an older
// answer on its way. It ends after 20 tries, and after 5 seconds also when a try gets no answer.
export async function refreshUntil(done) {
  const check = () => done(getState().sessions ?? []);
  const deadline = performance.now() + 5000;
  for (let tries = 0; tries < 20 && !check() && performance.now() < deadline; tries++) {
    try {
      await answered(refreshList(), Math.max(0, deadline - performance.now()));
    } catch {
      break;
    }
    if (!check()) {
      await new Promise(resolve => { setTimeout(resolve, Math.min(250, Math.max(0, deadline - performance.now()))); });
    }
  }
  return check();
}

// --- The button ---

function openNewRoom(event) {
  // Not every browser gives a pressed button the focus, and the dialog gives it back at the end.
  event.currentTarget.focus();
  change({ open: true });
}

// The row above the chat list. rooms.css shows it on a wide page only. Why it is dim stands in the heading "Rooms" too.
function NewRoomRow() {
  const { state, line } = useStore(roomsState);
  const off = state === "off";
  return useStore(canMakeRooms) && html`
    <button type="button" class="new-room-row" title=${off ? line : undefined} aria-haspopup="dialog" disabled=${off}
      onClick=${openNewRoom}><span class="plus" aria-hidden="true">+</span>New room</button>`;
}

// What stands in the heading "Rooms" of the chat list. room-feed/row.js makes the heading and puts it in its place.
// Its button is there for a phone; on a wide page rooms.css hides it.
export function RoomsHeading() {
  const { state, line, pending } = useStore(roomsState);
  const makes = useStore(canMakeRooms);
  const off = state === "off";
  return html`
    <span>Rooms</span>
    ${makes && html`<button type="button" class="new-room" title="New room" aria-label="New room"
      aria-haspopup="dialog" disabled=${off} onClick=${openNewRoom}><span class="plus" aria-hidden="true">+</span></button>`}
    ${makes && (off ? line : pending) && html`<span class="rooms-line">${off ? line : pending}</span>`}
  `;
}

// --- The parts that both dialogs use ---

// `dialog` is a ref of the caller, who closes it. The browser gives the focus back to the button that opened it.
// `named` is the name of the room that the window is about. It stands in the `title` of the window, which a mouse reads as
// a hint and a screen reader does not, because `aria-labelledby` gives the window the name of its heading. The name stays
// out of the words of the window because a row of its list can hold the same name, and then a person looking for it would
// find it twice in one window. Only the window of the agents passes it; the heading is the word of the entry that opened.
export function RoomsDialog({ dialog, title, named, onClose, onCancel, children, compact = false, question = false }) {
  useLayoutEffect(() => { dialog.current.showModal(); }, []);
  return html`
    <dialog class=${`room-dialog rooms-dialog${compact ? " desktop-window desktop-compact new-room-dialog" : question ? " desktop-window desktop-question" : ""}`} ref=${dialog} title=${named} aria-labelledby="rooms-dialog-title" onClose=${onClose} onCancel=${onCancel}>
      <h2 id="rooms-dialog-title">${title}</h2>
      ${children}
    </dialog>
  `;
}

const isLinked = row => row.state !== "not_linked";

// One row for each agent. `ticked` and `locked` are sets of IDs, and `notes` has for an ID { words, refused }. An agent that
// is not linked has no box, but one that is in the room keeps it, so that it can be taken out. Its line links to the guide
// of the room access. `extra(row)` draws more below a row, outside its label.
export function AgentList({ rows, ticked, locked, notes = {}, onTick, extra }) {
  if (!rows.some(row => isLinked(row) || ticked.has(row.id))) {
    return html`<p>No agents can join rooms yet. <a href=${DOCS} target="_blank" rel="noopener noreferrer">How to add one</a></p>`;
  }
  return html`<div role="list">${rows.map(row => {
    const on = ticked.has(row.id);
    const box = isLinked(row) || on;
    // The formal name stands on the line; the chat name joins the small line when it differs, beside the "@ handle".
    const formal = formalName(row);
    const chat = memberName(row);
    const showChat = Boolean(chat && chat !== formal);
    const words = html`
      <${Face} member=${row} />
      <span class="name">${formal}</span>
      ${(showChat || text(row.handle)) && html`<small>${[showChat && chat, text(row.handle) && `@${row.handle}`]
        .filter(Boolean).join(" · ")}</small>`}
      ${text(row.line) && html`<small class="agent-line">${row.state === "not_linked"
        ? html`<a href=${DOCS} target="_blank" rel="noopener noreferrer">${row.line}</a>` : row.line}</small>`}`;
    const note = notes[row.id];
    return html`
      <div role="listitem" key=${row.id} data-agent=${row.id}>
        ${box ? html`<label class="member agent-row" data-state=${row.state}>${words}
            <input type="checkbox" checked=${on} disabled=${Boolean(locked?.has(row.id))}
              onChange=${event => onTick(row, event.currentTarget.checked)} /></label>`
          : html`<div class="member agent-row" data-state="not_linked">${words}</div>`}
        ${extra?.(row)}
        <p class="agent-note" role="status" data-refused=${note?.refused ? "true" : undefined}>${note?.words}</p>
      </div>`;
  })}</div>`;
}

// --- The dialog ---

// onboard/ imports this file, and imports run one way. So what the server says about the agents comes from the store, and
// onboard/index.js brings the switch.
const NO_AGENTS = { state: "loading", agents: [] };
const agentsState = state => state["ui.agents"] ?? NO_AGENTS;
let PowerSwitch = () => null;
export function connectPowers(component) {
  PowerSwitch = component;
}

function NewRoomDialog() {
  const { sessions, read, state, line } = useStore(roomsState);
  const rows = useMembers({ members: sessions });
  const dialog = useRef(null);
  const busy = useRef(false);
  const saved = useRef(null);
  const recoveryButton = useRef(null);
  const [pending, setPending] = useState(false);
  const [created, setCreated] = useState(false);
  const [name, setName] = useState("");
  // What the person ticked or cleared, by ID. The others have the tick that the page gives them.
  const [choices, setChoices] = useState({});
  const [note, setNote] = useState("");
  useLayoutEffect(() => { void loadRooms(); }, []);
  useLayoutEffect(() => { if (created && !pending) recoveryButton.current?.focus(); }, [created, pending]);

  const { state: tapState, agents } = useStore(agentsState);
  const entries = useStore(({ sessions: list }) => list) ?? [];
  const taps = new Map(agents.filter(agent => agent.state === "allowed").map(agent => [agent.id, agent]));

  // Ticked already: an agent that can be written to and woken. A server without the switches ticks nobody.
  const answers = ({ id, state: word }) => {
    if (tapState !== "ready" || word !== "ready") return false;
    const tap = taps.get(id);
    return tap ? tap.write && tap.wake : entries.some(entry => entry.id === id && entry.send === true);
  };
  const given = new Set(rows.filter(answers).slice(0, MAX_AGENTS).map(({ id }) => id));
  // An agent can lose its link while its tick stands.
  const chosen = rows.filter(row => (choices[row.id] ?? given.has(row.id)) && isLinked(row)).map(({ id }) => id);
  const label = name.trim();

  const tick = ({ id }, on) => setChoices(current => ({ ...current, [id]: on }));

  const shown = rows.map(row => {
    const tap = taps.get(row.id);
    if (!tap || (tap.write && tap.wake)) return row;
    return { ...row, line: tap.write ? null : "Reads only: the page cannot write to it." };
  });
  // An agent that can only read has its line. A second one about waking, with a switch that cannot move, would say nothing.
  const wakeSwitch = row => {
    const tap = taps.get(row.id);
    if (!tap || tap.wake || (!tap.write && !tap.can_wake)) return null;
    return html`<div class="room-power">
      <p>${memberName(row)} is not woken in team chats</p>
      <${PowerSwitch} agent=${tap} power="wake" onDone=${() => {
        // The switch goes now, and the focus must not go with it.
        dialog.current?.querySelector(`[data-agent="${CSS.escape(row.id)}"] .agent-row input`)?.focus();
        void loadRooms();
      }} />
    </div>`;
  };

  function finish() {
    busy.current = false;
    setPending(false);
  }

  async function openSavedRoom() {
    const id = saved.current;
    if (id && await refreshUntil(list => list.some(entry => entry.id === id)) && dialog.current?.open) {
      dialog.current.close();
      location.hash = `s=${encodeURIComponent(id)}`;
    } else {
      setCreated(true);
    }
    finish();
  }

  function retry() {
    if (busy.current || !saved.current) return;
    busy.current = true;
    setPending(true);
    void openSavedRoom();
  }

  async function create(event) {
    event.preventDefault();
    if (busy.current || saved.current || created || !label || !chosen.length) return;
    busy.current = true;
    setPending(true);
    setNote("");
    let room;
    try {
      room = await ask("/api/rooms", { label, agents: chosen });
    } catch (error) {
      finish();
      setNote(refusal(error, id => {
        const row = rows.find(item => item.id === id);
        return row && memberName(row);
      }));
      if (error.status === 409) void loadRooms();
      return;
    }
    saved.current = room?.id;
    if (tapState === "ready" && saved.current) beginRoom(saved.current, chosen.length);
    await openSavedRoom();
  }

  return html`
    <${RoomsDialog} dialog=${dialog} title="New room" compact=${true} onClose=${() => change({ open: false })}
      onCancel=${event => { if (busy.current) event.preventDefault(); }}>
      ${created ? html`<div class="name-form">
        <p role="status">${pending ? "Room created. Refreshing the chat list…" : "Room created, but it did not open yet."}</p>
        <div class="actions desktop-actions">
          <button type="button" class="secondary" disabled=${pending} onClick=${() => dialog.current.close()}>Close</button>
          ${saved.current && html`<button type="button" class="primary" disabled=${pending}
            ref=${recoveryButton} onClick=${retry}>Refresh and open room</button>`}
        </div>
      </div>` : html`<form class="name-form" noValidate onSubmit=${create}>
        <label for="new-room-name">Name</label>
        <input id="new-room-name" type="text" autocomplete="off" maxlength=${MAX_LABEL} value=${name}
          onInput=${event => setName(event.currentTarget.value)} />
        <div role="group" aria-labelledby="new-room-agents">
          <h3 id="new-room-agents">Agents</h3>
          ${read ? html`<${AgentList} rows=${shown} ticked=${new Set(chosen)} onTick=${tick} extra=${wakeSwitch} />`
            : state === "ready" && html`<p>The agents could not be read. Close this and try again.</p>`}
        </div>
        <p class="refusal" role="alert">${note || (state === "off" ? line : "")}</p>
        <div class="actions desktop-actions">
          <button type="button" class="secondary" disabled=${pending} onClick=${() => dialog.current.close()}>Cancel</button>
          <button type="submit" class="primary" disabled=${pending || !label || !chosen.length} onClick=${event => {
            // The second press of a double click sends nothing, also when the first one was refused at once.
            if (event.detail > 1) event.preventDefault();
          }}>Create</button>
        </div>
      </form>`}
    </${RoomsDialog}>
  `;
}

// Another device deleted the room that was open here. The page shows another entry already.
function DeletedDialog({ name, unsent }) {
  const dialog = useRef(null);
  return html`
    <${RoomsDialog} dialog=${dialog} title="This room was deleted" onClose=${() => {
      change({ deleted: null });
      showList();
    }}>
      <p>Another device deleted "${name}".${unsent && " Your text that was not sent went with it."}</p>
      <div class="actions"><button type="button" class="primary" onClick=${() => dialog.current.close()}>Go to the list</button></div>
    </${RoomsDialog}>
  `;
}

export function NewRoom() {
  const { open, deleted } = useStore(roomsState);
  const makes = useStore(state => can("administer", state));
  // index.js draws this once, when the page starts, and the row has its own place in the side menu.
  useLayoutEffect(() => {
    const place = document.getElementById("rail-new-room");
    if (place) render(html`<${NewRoomRow} />`, place);
  }, []);
  // It does not come back by itself with the right.
  useLayoutEffect(() => { if (open && !makes) change({ open: false }); }, [open, makes]);
  if (deleted !== null) return html`<${DeletedDialog} ...${deleted} />`;
  return open && makes ? html`<${NewRoomDialog} />` : null;
}
