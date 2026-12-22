// The menu of a group room beside its name: Rename, Agents and Delete room (docs/designs/rooms-from-the-page.md, section 11).
// room-feed/index.js draws these parts in the head and in the view of the room. `act` says which one is open: "menu",
// "rename", "agents", "delete" or null.
import { useStore } from "../core/store.js";
import { isSheet } from "../room-feed/member-menu.js";
import { memberName, text, useMembers } from "../room-feed/members.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { AgentList, FAILED, RoomsDialog, ask, change, deletedHere, loadRooms, refreshUntil, refusal, roomsState } from "./new-room.js";

// The room as the server has it now. Its `revision` goes with each change.
async function readRoom(roomId) {
  const answer = await loadRooms();
  return (Array.isArray(answer?.rooms) ? answer.rooms : []).find(room => room?.id === roomId) ?? null;
}

const isStale = error => error.status === 409 && error.answer?.error === "stale";

// --- The name, and Rename in its place ---

function NameForm({ roomId, label, onDone }) {
  const [name, setName] = useState(label);
  const [note, setNote] = useState("");
  const field = useRef(null);
  const sent = useRef(false);
  // The room as it was when the person began, so that a change of another device meanwhile is seen.
  const known = useRef(null);
  useLayoutEffect(() => {
    field.current.focus();
    field.current.select();
    known.current = readRoom(roomId);
  }, []);

  async function send(next, again = true) {
    let room = await known.current;
    if (!room) {
      known.current = readRoom(roomId);
      room = await known.current;
    }
    if (!room) return setNote(FAILED);
    try {
      await ask("/api/rooms/rename", { room: roomId, revision: room.revision, label: next });
    } catch (error) {
      if (!isStale(error)) return setNote(refusal(error));
      known.current = readRoom(roomId);
      const now = await known.current;
      if (!now) return setNote(FAILED);
      // An agent came or went: the name that the person saw is still the one that changes.
      if (again && now.label === room.label) return send(next, false);
      setName(now.label);
      return setNote(`Another device changed this room. Its name is now "${now.label}".`);
    }
    return onDone();
  }

  async function save(event) {
    event.preventDefault();
    const next = name.trim();
    if (!next || sent.current) return;
    if (next === label) return onDone();
    sent.current = true;
    setNote("");
    await send(next);
    sent.current = false;
  }

  return html`
    <form class="name-form name-edit" noValidate onSubmit=${save} onKeyDown=${event => {
      if (event.key !== "Escape" || event.isComposing) return;
      // The shell leaves a handled Escape alone and keeps the chat list open.
      event.preventDefault();
      onDone();
    }}>
      <input type="text" aria-label="Name of the room" autocomplete="off" maxlength="60" ref=${field} value=${name}
        onInput=${event => setName(event.currentTarget.value)} />
      <p class="refusal" role="alert">${note}</p>
      <div class="actions">
        <button type="button" class="secondary" onClick=${onDone}>Cancel</button>
        <button type="submit" class="primary" disabled=${!name.trim()}>Save</button>
      </div>
    </form>
  `;
}

export function RoomName({ roomId, label, group, act, setAct }) {
  const dots = useRef(null);
  const renaming = act === "rename";
  // A hidden title still names the region of the room.
  return html`
    <div class="room-name">
      <h1 id="room-title" hidden=${renaming}>${label}</h1>
      ${renaming && html`<${NameForm} roomId=${roomId} label=${label} onDone=${() => {
        setAct(null);
        dots.current?.focus();
      }} />`}
      ${group && html`<button type="button" class="quiet room-dots" title="Room menu" aria-label="Room menu" aria-haspopup="menu"
        ref=${dots} onClick=${event => {
          event.currentTarget.focus();
          setAct("menu");
        }}><span class="menu-dots" aria-hidden="true"></span></button>`}
    </div>
  `;
}

// --- The menu ---

function Menu({ onChoose, onClose }) {
  const dialog = useRef(null);
  // Without the routes of the rooms there is nothing to rename or to delete. Agents still brings one back.
  const full = useStore(state => roomsState(state).state === "ready");
  useLayoutEffect(() => {
    const node = dialog.current;
    // Before showModal, which gives the focus to the menu.
    const at = document.activeElement.getBoundingClientRect();
    node.showModal();
    if (isSheet()) return; // room-feed.css puts it at the lower edge of a phone.
    // The margin of the menu keeps it away from the edges.
    const edge = parseFloat(getComputedStyle(node).marginLeft);
    const free = document.documentElement.clientWidth - node.offsetWidth - edge;
    node.style.left = `${Math.max(0, Math.min(at.left, free) - edge)}px`;
    node.style.top = `${Math.max(0, at.bottom + 4 - edge)}px`;
  }, []);

  function press(event) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const items = [...dialog.current.querySelectorAll("[role=menuitem]")];
    items.at((items.indexOf(document.activeElement) + step) % items.length).focus();
  }
  const item = (act, words) => html`<button type="button" class="quiet" role="menuitem" key=${act} onClick=${() => {
    // The dots have the focus again before the next part opens, so that it gives the focus back there.
    dialog.current.close();
    onChoose(act);
  }}>${words}</button>`;
  return html`
    <dialog class="member-menu" ref=${dialog} aria-label="Room menu" onClose=${onClose} onKeyDown=${press}
      onClick=${event => event.target === dialog.current && dialog.current.close()}>
      <div class="menu-body"><div class="menu-items" role="menu" aria-label="Room menu">
        ${full && item("rename", "Rename")}
        ${item("agents", "Agents")}
        ${full && item("delete", "Delete room")}
      </div></div>
    </dialog>
  `;
}

// --- Agents ---

// `alone` is true when one agent was in the room before: only then the rule of the @ is new.
function joined(name, answer, alone) {
  const open = answer?.open_asks;
  const asks = open > 0 ? ` and will not answer the ${open} ${open === 1 ? "ask that is" : "asks that are"} open. Ask again to include it.` : ".";
  const both = alone && answer?.needs_mention === true ? " Two agents are here now. Write @name or @everyone to ask." : "";
  return `${name} joined. It starts at the newest message${asks}${both}`;
}

function Agents({ roomId, members, snapshot, onClose }) {
  const { sessions, read } = useStore(roomsState);
  const dialog = useRef(null);
  // What the person ticked and the stream does not show yet, and the words under a row. Both have one value for each ID.
  const [wanted, setWanted] = useState({});
  const [notes, setNotes] = useState({});
  const sent = useRef(new Set());
  useLayoutEffect(() => { void loadRooms(); }, []);

  const inRoom = new Map(members.map(member => [member.id, member]));
  const listed = new Set(sessions.map(({ id }) => id));
  // A runner is no session, and an older server has no list: then the room itself says who was taken out.
  const removed = !read && Array.isArray(snapshot.removed) ? snapshot.removed.filter(agent => typeof agent?.id === "string") : [];
  const all = [...sessions, ...members.filter(({ id }) => !listed.has(id)).map(member => ({ ...member, state: "ready" })),
    ...removed.filter(({ id }) => !inRoom.has(id))];
  // A member looks here as it does in the room.
  const rows = useMembers({ members: all.map(row => ({ ...row, profile: inRoom.get(row.id)?.profile ?? row.profile })) })
    .map(row => inRoom.has(row.id) ? { ...row, face: inRoom.get(row.id).face, color: inRoom.get(row.id).color } : row);
  const isIn = id => wanted[id] ?? inRoom.has(id);

  const settle = id => setWanted(({ [id]: _, ...rest }) => rest);
  // From the moment that the stream agrees it decides again, so the tick of another device shows too.
  useLayoutEffect(() => {
    for (const [id, on] of Object.entries(wanted)) if (!sent.current.has(id) && on === inRoom.has(id)) settle(id);
  });

  async function tick(row, on) {
    const { id } = row;
    // The box flips by itself, so the draw puts it back while the first press is on its way.
    if (sent.current.has(id)) return setNotes(current => ({ ...current }));
    const name = memberName(row);
    const alone = rows.filter(other => other.id !== id && isIn(other.id)).length === 1;
    const note = (words, refused = false) => setNotes(current => ({ ...current, [id]: { words, refused } }));
    sent.current.add(id);
    setWanted(current => ({ ...current, [id]: on }));
    note("");
    try {
      const answer = await ask(`/api/room/${on ? "add" : "remove"}`, { room: roomId, member: id });
      sent.current.delete(id);
      note(on ? joined(name, answer, alone) : `${name} left the room.`);
    } catch (error) {
      sent.current.delete(id);
      settle(id);
      note(refusal(error, () => name), true);
    }
  }

  return html`
    <${RoomsDialog} dialog=${dialog} title="Agents" onClose=${onClose}>
      <${AgentList} rows=${rows} ticked=${new Set(rows.map(({ id }) => id).filter(isIn))} notes=${notes} onTick=${tick}
        locked=${new Set(members.filter(({ kind }) => kind === "runner").map(({ id }) => id))} />
      <div class="actions"><button type="button" class="secondary" onClick=${() => dialog.current.close()}>Close</button></div>
    </${RoomsDialog}>
  `;
}

// --- Delete room ---

function DeleteRoom({ roomId, label, onClose }) {
  const dialog = useRef(null);
  const cancel = useRef(null);
  const known = useRef(null);
  const sent = useRef(false);
  const [erase, setErase] = useState(false);
  const [note, setNote] = useState("");
  useLayoutEffect(() => {
    cancel.current.focus();
    known.current = readRoom(roomId);
  }, []);

  async function remove() {
    if (sent.current) return;
    sent.current = true;
    setNote("");
    deletedHere.add(roomId);
    try {
      let room = await known.current;
      if (!room) {
        known.current = readRoom(roomId);
        room = await known.current;
      }
      if (!room) throw new Error("The room was not read");
      const answer = await ask("/api/rooms/delete", { room: roomId, revision: room.revision, remove_messages: erase });
      // The files can wait for a next try of the server. The room is gone all the same.
      if (answer?.files_pending === true) change({ pending: text(answer.line) ?? "A room is deleted. Its files follow later." });
    } catch (error) {
      // 404: another device was faster, and the room is gone as the person wants.
      if (error.answer?.error === "files_pending") change({ pending: refusal(error) });
      else if (error.status !== 404) {
        sent.current = false;
        deletedHere.delete(roomId);
        if (isStale(error)) known.current = readRoom(roomId);
        return setNote(isStale(error) ? "Another device changed this room. Press Delete again to delete it." : refusal(error));
      }
    }
    dialog.current?.close();
    // The page opens another entry when the room is out of the list.
    await refreshUntil(entries => !entries.some(({ id }) => id === roomId));
  }

  return html`
    <${RoomsDialog} dialog=${dialog} title=${`Delete "${label}"?`} onClose=${onClose}>
      <p>The room closes for you and its agents. ${erase ? "Its messages are erased for good."
        : "Its messages are moved aside on the server, not erased."}</p>
      <label class="erase"><input type="checkbox" checked=${erase}
        onChange=${event => setErase(event.currentTarget.checked)} /> Remove the messages too</label>
      <p class="refusal" role="alert">${note}</p>
      <div class="actions">
        <button type="button" class="secondary" ref=${cancel} onClick=${() => dialog.current.close()}>Cancel</button>
        <button type="button" class="delete" onClick=${remove}>Delete</button>
      </div>
    </${RoomsDialog}>
  `;
}

// --- The parts in the view ---

export function RoomActs({ roomId, label, members, snapshot, act, setAct }) {
  // The close of one part can be told after the next one opened.
  const closed = name => () => setAct(current => current === name ? null : current);
  // The button "Agents" of an empty room goes with the first agent, and the focus with it. Only here, when the dialog is out
  // of the page, is it sure that nothing has the focus: at its close a button inside can still have it.
  const last = useRef(act);
  useLayoutEffect(() => {
    if (!act && last.current && document.activeElement === document.body) document.querySelector(".room-dots")?.focus();
    last.current = act;
  }, [act]);
  if (act === "menu") return html`<${Menu} key="menu" onChoose=${setAct} onClose=${closed("menu")} />`;
  if (act === "agents") {
    return html`<${Agents} key="agents" roomId=${roomId} members=${members} snapshot=${snapshot} onClose=${closed("agents")} />`;
  }
  if (act === "delete") return html`<${DeleteRoom} key="delete" roomId=${roomId} label=${label} onClose=${closed("delete")} />`;
  return null;
}

export function NoAgents({ setAct }) {
  return html`
    <div class="empty-room no-agents">
      <p>No agent is in this room</p>
      <div class="choices"><button type="button" class="secondary" aria-haspopup="dialog" onClick=${event => {
        event.currentTarget.focus();
        setAct("agents");
      }}>Agents</button></div>
    </div>
  `;
}
