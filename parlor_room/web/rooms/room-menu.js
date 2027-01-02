// The entries of a group room in the menu "More": Rename, Agents, Answers in order, Room limits, Messages without @ and
// Delete room (docs/designs/rooms-from-the-page.md, section 11), and what they open. index.js puts the entries into the menu,
// and room-feed/index.js draws the open part in the head or in the view of the room. `act` says which one is open: "rename",
// "agents", "order", "limits", "without-name", "delete" or null.
import { can } from "../core/me.js";
import { useSlot } from "../core/slots.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { currentView } from "../core/view.js";
import { currentLook } from "../looks.js";
import { isDirect } from "../room-feed/direct.js";
import { Face, formalName, memberName, text, useMembers } from "../room-feed/members.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { AgentList, FAILED, NOT_READ, RoomsDialog, ask, change, deletedHere, loadRooms, refreshUntil, refusal,
  roomsState } from "./new-room.js";

// The menu stands outside the view of the room, so the open part is in the store.
const actSlice = createSlice("ui.room-act", { roomId: null, act: null });
const actOf = (state, roomId) => state.roomId === roomId ? state.act : null;

// `next` is the new part, or a function of the current one.
function changeAct(roomId, next) {
  actSlice.update(state => {
    const current = actOf(state, roomId);
    const act = typeof next === "function" ? next(current) : next;
    return act === current ? state : { roomId, act };
  });
}

// For the view of a room: [act, setAct]. The open part goes with the view.
export function useAct(roomId) {
  const act = useStore(state => actOf(state["ui.room-act"], roomId));
  useLayoutEffect(() => () => changeAct(roomId, null), []);
  return [act, next => changeAct(roomId, next)];
}

const focusMore = () => document.getElementById("open-menu")?.focus();

// The room as the server has it now. Its `revision` goes with each change.
async function readRoom(roomId) {
  const answer = await loadRooms();
  return (Array.isArray(answer?.rooms) ? answer.rooms : []).find(room => room?.id === roomId) ?? null;
}

const isStale = error => error.status === 409 && error.answer?.error === "stale";

// --- The picture of the room in the list of chats ---

// The list owns the pictures (sessions/names.js), and that file looks up page elements, so it brings its part here.
// `describe(state, roomId)` gives { pictures, color, standard, choice, taken } or null, and `save(roomId, face)` asks the
// server to keep a choice, null for the standard.
let roomPictures = { describe: () => null, save: async () => {} };
export function connectPictures(functions) {
  roomPictures = functions;
}

const capital = word => `${word[0].toUpperCase()}${word.slice(1)}`;

function Pictures({ offer, chosen, onChoose }) {
  const { pictures, color, standard, taken } = offer;
  return html`
    <div class="room-pictures" role="group" aria-label="Picture in the list of chats">
      ${pictures.map(word => {
        const holder = word === chosen ? null : taken.get(word);
        const words = holder ? `${capital(word)}, used by ${holder}` : capital(word);
        return html`<button type="button" class="secondary" key=${word} title=${words} aria-label=${words}
          aria-pressed=${String(chosen === word)} disabled=${Boolean(holder)} onClick=${() => onChoose(word)}>
          <${Face} member=${{ face: word, color }} /></button>`;
      })}
      <button type="button" class="secondary standard" title=${`Standard: ${capital(standard)}`} aria-pressed=${String(chosen === null)}
        onClick=${() => onChoose(null)}>Standard</button>
    </div>
  `;
}

// --- The name, and Rename in a sheet of its own ---

function NameForm({ roomId, label, onDone }) {
  // Another device can take a picture, and the look can change, while the form is open.
  useStore(state => state.sessions);
  useStore(currentLook);
  const offer = roomPictures.describe(getState(), roomId);
  // Undefined until the person presses a picture: then the choice of the server stands.
  const [picked, setPicked] = useState(undefined);
  const chosen = picked === undefined ? offer?.choice ?? null : picked;
  const [name, setName] = useState(label);
  const [note, setNote] = useState("");
  const field = useRef(null);
  const windowBox = useRef(null);
  const sent = useRef(false);
  // The room as it was when the person began, so that a change of another device meanwhile is seen.
  const known = useRef(null);
  // The sheet is modal at both widths, so the page behind it is inert while the form is open. It opens once and stays:
  // a rotation changes the size of the sheet in rooms.css, and the name state keeps what the person typed.
  useLayoutEffect(() => {
    windowBox.current.showModal();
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
    sent.current = true;
    setNote("");
    try {
      // The picture first: a name that is refused then keeps the form open, and the picture is not sent again.
      if (offer && chosen !== offer.choice) await roomPictures.save(roomId, chosen);
      setPicked(undefined);
      if (next === label) onDone();
      else await send(next);
    } catch {
      setNote(FAILED);
    }
    sent.current = false;
  }

  // The form keeps the class `name-edit` beside `name-form`: the tests of the page hold on to it.
  return html`
    <dialog class="room-rename-window room-dialog rooms-dialog desktop-window desktop-compact" ref=${windowBox} aria-label="Rename room"
      onCancel=${event => { event.preventDefault(); onDone(); }}>
      <h2 class="room-rename-heading">Rename room</h2>
      <form class="name-form name-edit" noValidate onSubmit=${save} onKeyDown=${event => {
        if (event.key !== "Escape" || event.isComposing || event.defaultPrevented) return;
        // The shell leaves a handled Escape alone and keeps the chat list open.
        event.preventDefault();
        onDone();
      }}>
        <input type="text" aria-label="Name of the room" autocomplete="off" maxlength="60" ref=${field} value=${name}
          onInput=${event => setName(event.currentTarget.value)} />
        ${offer && html`<${Pictures} offer=${offer} chosen=${chosen} onChoose=${setPicked} />`}
        <p class="refusal" role="alert">${note}</p>
        <div class="actions desktop-actions">
          <button type="button" class="secondary" onClick=${onDone}>Cancel</button>
          <button type="submit" class="primary" disabled=${!name.trim()}>Save</button>
        </div>
      </form>
    </dialog>
  `;
}

export function RoomName({ roomId, label, act, setAct }) {
  const renaming = act === "rename";
  const extras = useSlot("title:room");
  return html`
    <div class="room-name">
      <h1 id="room-title" title=${label}>${label}</h1>
      ${extras.map(Part => html`<${Part} />`)}
      ${renaming && html`<${NameForm} roomId=${roomId} label=${label} onDone=${() => {
        setAct(null);
        focusMore();
      }} />`}
    </div>
  `;
}

// --- The settings of the room in the menu ---

// What a message without a name can do: the word of the server, the words of the choice and the line below them.
const WITHOUT_NAME = [
  ["wait", "Wait", "Wait until an agent checks in."],
  ["wake_everybody", "Wake everybody", "Asks every agent, as @everyone does."],
];

// An older server says nothing of a setting, and then the page offers no change of it.
const hasOrder = policy => typeof policy?.in_order === "boolean";
const hasWithoutName = policy => WITHOUT_NAME.some(([word]) => word === policy?.without_name);
// The pause and the handoffs belong to the limits of the room: a policy without `active` has no such settings.
const hasLimits = policy => typeof policy?.active === "boolean";

// --- The menu ---

// The entries of a room. They stand in "More", the one menu of the head (menu/ui-menu.js).
function Menu({ onChoose }) {
  // Without the routes of the rooms there is nothing to rename or to delete. Agents still brings one back.
  const full = useStore(state => roomsState(state).state === "ready");
  const ordered = useStore(state => roomsState(state).state !== "none" && hasOrder(state.rooms?.[state.activeId]?.policy));
  const limits = useStore(state => roomsState(state).state !== "none" && hasLimits(state.rooms?.[state.activeId]?.policy));
  const unnamed = useStore(state => roomsState(state).state !== "none" && hasWithoutName(state.rooms?.[state.activeId]?.policy));
  const item = (act, words) => html`<button type="button" role="menuitem" key=${act} onClick=${() => {
    // The entry goes with the menu. "More" has the focus before the next part opens, so that it gives the focus back there.
    focusMore();
    onChoose(act);
  }}>${words}</button>`;
  return html`
    <div class="room-entries" role="none">
      <div role="group" aria-label="Room">
        ${full && item("rename", "Rename")}
        ${item("agents", "Agents")}
        ${ordered && item("order", "Answers in order")}
        ${limits && item("limits", "Room limits")}
        ${unnamed && item("without-name", "Messages without @")}
        ${full && item("delete", "Delete room")}
      </div>
      <div role="separator"></div>
    </div>
  `;
}

// The ID of the open room when it has these entries for this person, else null. A direct room is a chat and has none.
function roomWithEntries(state) {
  const { sessions = [], activeId = null, rooms } = state;
  if (currentView(state) !== null || !can("administer", state)) return null;
  const entry = sessions.find(({ id, kind }) => id === activeId && kind === "room");
  return entry && !isDirect(entry, rooms?.[entry.id]) ? entry.id : null;
}

// "More" shows it above its own entries (index.js puts it there).
export function RoomEntries() {
  const roomId = useStore(roomWithEntries);
  return roomId === null ? null : html`<${Menu} key=${roomId} onChoose=${act => changeAct(roomId, act)} />`;
}

// --- Agents ---

// `alone` is true when one agent was in the room before: only then the rule of the @ is new. The answer has a `handle` only
// when the agent has another @ name in this room than its usual one.
function joined(name, answer, alone) {
  const handle = text(answer?.handle) ? ` Its @ name in this room is @${answer.handle}.` : "";
  const open = answer?.open_asks;
  const asks = open > 0 ? ` and will not answer the ${open} ${open === 1 ? "ask that is" : "asks that are"} open. Ask again to include it.` : ".";
  const both = alone && answer?.needs_mention === true ? " Two agents are here now. Write @name or @everyone to ask." : "";
  return `${name} joined.${handle} It starts at the newest message${asks}${both}`;
}

function Agents({ roomId, members, snapshot, onClose }) {
  const { sessions, read, state, line } = useStore(roomsState);
  const dialog = useRef(null);
  const [failed, setFailed] = useState(false);
  // What the person ticked and the stream does not show yet, and the words under a row. Both have one value for each ID.
  const [wanted, setWanted] = useState({});
  const [notes, setNotes] = useState({});
  const sent = useRef(new Set());
  useLayoutEffect(() => { void loadRooms().then(answer => setFailed(answer === null)); }, []);
  // The list is missing and should be there. An older server ("none") has no list, and an earlier list stays in use.
  const unread = !read && (state === "off" || (failed && state !== "none"));

  const inRoom = new Map(members.map(member => [member.id, member]));
  const listed = new Set(sessions.map(({ id }) => id));
  const out = Array.isArray(snapshot.removed) ? snapshot.removed.filter(agent => typeof agent?.id === "string") : [];
  // A runner is no session, and an older server has no list: then the room itself says who was taken out.
  const removed = read ? [] : out;
  // The list has the usual @ name of an agent. The room has the one that counts here, also for an agent that was taken out,
  // and until the stream shows a new agent the answer of its add has it.
  const here = new Map([...out, ...members].map(({ id, handle }) => [id, handle]));
  const handleOf = ({ id, handle }) => text(here.get(id)) ?? text(notes[id]?.handle) ?? handle;
  const all = [...sessions, ...members.filter(({ id }) => !listed.has(id)).map(member => ({ ...member, state: "ready" })),
    ...removed.filter(({ id }) => !inRoom.has(id))];
  // A member looks here as it does in the room.
  const rows = useMembers({ members: all.map(row => ({ ...row, handle: handleOf(row), profile: inRoom.get(row.id)?.profile ?? row.profile })) })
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
    const note = (words, refused = false, handle = null) => setNotes(current => ({ ...current, [id]: { words, refused, handle } }));
    sent.current.add(id);
    setWanted(current => ({ ...current, [id]: on }));
    note("");
    try {
      const answer = await ask(`/api/room/${on ? "add" : "remove"}`, { room: roomId, member: id });
      sent.current.delete(id);
      note(on ? joined(name, answer, alone) : `${name} left the room.`, false, on ? answer?.handle : null);
    } catch (error) {
      sent.current.delete(id);
      settle(id);
      note(refusal(error, () => name), true);
    }
  }

  return html`
    <${RoomsDialog} dialog=${dialog} title="Agents" onClose=${onClose}>
      ${unread && html`<p role="alert">${NOT_READ}${state === "off" && line ? ` ${line}` : ""}</p>`}
      ${(rows.length > 0 || !unread) && html`<${AgentList} rows=${rows} ticked=${new Set(rows.map(({ id }) => id).filter(isIn))}
        notes=${notes} onTick=${tick}
        locked=${new Set(members.filter(({ kind }) => kind === "runner").map(({ id }) => id))} />`}
      <div class="actions"><button type="button" class="secondary" onClick=${() => dialog.current.close()}>Close</button></div>
    </${RoomsDialog}>
  `;
}

// --- A dialog that changes a setting of the room ---

// The draft, the save and the refusal line. `current` is the setting as the stream has it: the revision and the fields
// that `route` takes, under the names of the server. `prepare`, when a route takes fewer keys than the dialog shows, gives
// the body of one save from the draft and `current`, or null when nothing of the draft is a change of the room.
function useSettingDraft(roomId, route, current, prepare = null) {
  const dialog = useRef(null);
  const sent = useRef(false);
  // What the person changed, with the revision that it is a change of. Until then the stream decides.
  const [draft, setDraft] = useState(null);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const shown = draft ?? current;
  const edit = part => {
    // A box or a radio button flips by itself, so the draw puts it back. A change now would go with the dialog.
    if (sent.current) return setDraft(current => ({ ...current }));
    setNote("");
    setDraft({ ...shown, ...part });
  };

  async function save(event) {
    event.preventDefault();
    if (sent.current) return;
    if (!draft) return dialog.current.close();
    // Nothing of the draft is a change of the room: the dialog closes, and the room keeps what it has. Before the save
    // starts, so that a dialog that stays open keeps its way of trying again.
    const body = prepare ? prepare(draft, current) : draft;
    if (!body) return dialog.current.close();
    sent.current = true;
    setSaving(true);
    setNote("");
    try {
      await ask(route, { room: roomId, ...body });
      dialog.current?.close();
    } catch (error) {
      const stale = error.answer?.error === "stale_revision";
      // A change of another device ends the draft, so the room as the stream has it shows again.
      if (stale) setDraft(null);
      setNote(stale ? "Another device changed this room. This is how it is now."
        // The server refuses the values themselves, so what the person chose stays for another try.
        : error.status === 422 ? "The room did not take these values." : refusal(error));
    }
    sent.current = false;
    setSaving(false);
  }

  return { dialog, sent, shown, edit, save, saving, note, setNote };
}

// --- Answers in order ---

// As the server reads it: an agent that is not in the list comes after it, in the order of the room.
function inOrder(members, order) {
  const place = ({ id }) => order?.includes(id) ? order.indexOf(id) : Infinity;
  return [...members].sort((one, other) => place(one) === place(other) ? 0 : place(one) - place(other));
}

function AnswersInOrder({ roomId, members, snapshot, onClose }) {
  const { revision, in_order, order } = snapshot.policy;
  const { dialog, sent, shown, edit, save, saving, note } = useSettingDraft(roomId, "/api/room/order", { revision, in_order, order });
  // The button that moved an agent: a browser takes the focus away with the row.
  const pressed = useRef(null);
  const rows = inOrder(members, shown.order);
  useLayoutEffect(() => {
    pressed.current?.focus();
    pressed.current = null;
  });

  function move(event, place, step) {
    const ids = rows.map(({ id }) => id);
    [ids[place], ids[place + step]] = [ids[place + step], ids[place]];
    pressed.current = event.currentTarget;
    edit({ order: ids });
  }

  // An end of the list keeps its button, so that the focus stays on it.
  const button = (row, place, step, word) => {
    const end = !rows[place + step];
    return html`<button type="button" class="secondary" aria-label=${`${word}: ${memberName(row)}`} aria-disabled=${String(end || saving)}
      onClick=${event => { if (!end && !sent.current) move(event, place, step); }}>${word}</button>`;
  };
  return html`
    <${RoomsDialog} dialog=${dialog} title="Answers in order" onClose=${onClose}>
      <form noValidate onSubmit=${save}>
        <label class="erase"><input type="checkbox" role="switch" checked=${shown.in_order} aria-disabled=${String(saving)}
          onChange=${event => edit({ in_order: event.currentTarget.checked })} /> One agent after another</label>
        <p>Each agent is asked when the one before it is done, and reads its answer first. @everyone uses this order. Specific
          @names reply as written.</p>
        <ol class="agent-order">${rows.map((row, place) => {
          // The chat name stands on the line, and the formal name beside it when the two differ.
          const chat = memberName(row);
          const formal = formalName(row);
          return html`
          <li key=${row.id} data-agent=${row.id}>
            <${Face} member=${row} />
            <span class="name">${chat}${formal && formal !== chat ? html` <small class="list-name">${formal}</small>` : ""}</span>
            ${button(row, place, -1, "Up")}
            ${button(row, place, 1, "Down")}
          </li>`;})}</ol>
        <p class="refusal" role="alert">${note}</p>
        <div class="actions">
          <button type="button" class="secondary" onClick=${() => dialog.current.close()}>Cancel</button>
          <button type="submit" class="primary">Save</button>
        </div>
      </form>
    </${RoomsDialog}>
  `;
}

// --- Room limits ---

// The numbers the server takes for the requests between agents: 0 is off, and 1 to 5 are rounds for each of your messages.
const HANDOFFS = [0, 1, 2, 3, 4, 5];

// The active hours: seven days, a start and an end time, and the zone they are read in. The browser's own zone is the
// first choice for a person who has not said otherwise.
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const browserZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const defaultWindow = () => ({ days: [0, 1, 2, 3, 4], start: "09:00", end: "17:00", zone: browserZone() });

// The browser's list of IANA names, or null when it has none: an older browser has no such call, one that refuses the
// call throws, and one whose list is empty has no names. All three answer null, so the select falls back to its few
// choices and the text field for another name stays.
function zoneList() {
  try {
    const list = Intl.supportedValuesOf("timeZone");
    return list.length ? list : null;
  } catch { return null; }
}

// The names the select offers: the browser's list when it has one, and always UTC, the device zone and the exact
// saved and draft names, because a browser may leave out an alias that a room stores. Sorted and distinct, and the
// select opens on the saved name whatever the list holds: a stored zone is never replaced quietly.
function zoneChoices(saved, draft, listed) {
  const keep = new Set(["UTC", browserZone()]);
  for (const name of [saved, draft]) if (typeof name === "string" && name) keep.add(name);
  return [...new Set([...(listed ?? []), ...keep])].sort();
}

// Two windows are the same when both are off, or both are on with the same start, end, zone and days (in any order).
function sameWindow(a, b) {
  if ((a == null) !== (b == null)) return false;
  if (a == null) return true;
  const days = one => JSON.stringify([...one.days].sort((x, y) => x - y));
  return a.start === b.start && a.end === b.end && a.zone === b.zone && days(a) === days(b);
}

// Only the keys that the person changed go with the revision, so the server sees one setting and not the other. A draft
// that differs from nothing sends nothing.
function limitsBody(draft, current) {
  const changed = {};
  for (const key of ["paused", "handoffs"]) if (draft[key] !== current[key]) changed[key] = draft[key];
  if (!sameWindow(draft.window, current.window)) {
    changed.window = draft.window ? { ...draft.window, days: [...draft.window.days].sort((one, other) => one - other) } : null;
  }
  return Object.keys(changed).length ? { revision: draft.revision, ...changed } : null;
}

function RoomLimits({ roomId, snapshot, onClose }) {
  const { revision, paused, handoffs, window } = snapshot.policy;
  const current = { revision, paused, window, handoffs };
  const { dialog, shown, edit, save, saving, note, setNote } = useSettingDraft(roomId, "/api/room/limits", current, limitsBody);
  // The zone select: the browser's list when it has one, and a text field for another IANA name when it lists none.
  // The field holds the zone when it is none of the few standard choices — UTC, the device zone and the saved name —
  // and stays empty otherwise, so the field and the select never disagree however the draft changes. Clearing the
  // field keeps the saved zone, or the device zone when the room has no window yet: an empty zone is none the server
  // takes, and the select has no option for it.
  const standard = new Set(["UTC", browserZone(), current.window?.zone]);
  const typed = shown.window && !standard.has(shown.window.zone) ? shown.window.zone : "";
  const listed = zoneList();
  const choices = zoneChoices(current.window?.zone, shown.window?.zone, listed);
  const policy = snapshot.policy;
  const wait = policy.reply_wait ?? 180;
  const waitWords = wait % 60 ? `${wait} seconds` : wait === 60 ? "1 minute" : `${wait / 60} minutes`;
  // As the server reads it: the preset "scheduled" never asks in order.
  const hoursWords = policy.in_order === true && policy.preset !== "scheduled"
    ? `Requests to one agent expire after 60 minutes unless active hours start. With several agents, each is skipped after ${waitWords} without an answer.`
    : "Requests expire after 60 minutes unless active hours start.";
  // The words describe the active hours, so the dialog shows them only while the Active hours switch is on.
  const hoursLine = `Messages save right away. Agents cannot answer outside active hours. ${hoursWords}`;

  function toggleDay(day) {
    if (saving) return;
    const days = shown.window.days.includes(day) ? shown.window.days.filter(one => one !== day)
      : [...shown.window.days, day].sort((one, other) => one - other);
    edit({ window: { ...shown.window, days } });
  }

  function submit(event) {
    // A window with no day would wake nobody, so the save waits for a day to be chosen.
    if (shown.window && shown.window.days.length === 0) {
      event.preventDefault();
      setNote("Choose at least one day.");
      return;
    }
    save(event);
  }

  // Each standing option also says `selected`, so that the handoff number and the zone name show on the first draw
  // whatever order the page puts the value of the select and its options in.
  return html`
    <${RoomsDialog} dialog=${dialog} title="Room limits" onClose=${onClose}>
      <form noValidate onSubmit=${submit}>
        <div class="room-limits">
          <label class="erase"><input type="checkbox" role="switch" checked=${shown.paused} aria-disabled=${String(saving)}
            onChange=${event => edit({ paused: event.currentTarget.checked })} /> Pause the room</label>
          <p>Nobody is asked while the room is paused, and the agents cannot answer. Open asks end at the save, and ending the
            pause brings none back. Your messages are still stored.</p>
          <label class="erase"><input type="checkbox" role="switch" checked=${Boolean(shown.window)} aria-disabled=${String(saving)}
            onChange=${event => edit({ window: event.currentTarget.checked ? defaultWindow() : null })} /> Active hours</label>
          ${shown.window && html`
            <div class="room-limits-days" role="group" aria-label="Active days">
              ${DAYS.map((name, day) => html`<button type="button" class="secondary" key=${day}
                aria-pressed=${String(shown.window.days.includes(day))} aria-label=${name}
                aria-disabled=${String(saving)}
                onClick=${() => toggleDay(day)}>${name.slice(0, 3)}</button>`)}
            </div>
            <div class="room-limits-times">
              <label class="room-limits-time">Start<input type="time" value=${shown.window.start} aria-disabled=${String(saving)}
                onChange=${event => edit({ window: { ...shown.window, start: event.currentTarget.value } })} /></label>
              <label class="room-limits-time">End<input type="time" value=${shown.window.end} aria-disabled=${String(saving)}
                onChange=${event => edit({ window: { ...shown.window, end: event.currentTarget.value } })} /></label>
            </div>
            ${shown.window.start && shown.window.end && shown.window.end <= shown.window.start && html`
              <p class="room-limits-next">Ends on the next day.</p>`}
            <div class="room-limits-zone">
              <label for="room-limits-zone">Time zone</label>
              <select id="room-limits-zone" value=${shown.window.zone} aria-disabled=${String(saving)}
                onChange=${event => edit({ window: { ...shown.window, zone: event.currentTarget.value } })}>
                ${choices.map(name => html`<option key=${name} value=${name} selected=${name === shown.window.zone}>${name}</option>`)}
              </select>
            </div>
            ${shown.window.zone !== browserZone() && html`<button type="button" class="secondary" aria-disabled=${String(saving)}
              onClick=${() => { if (!saving) edit({ window: { ...shown.window, zone: browserZone() } }); }}>Use this device's time zone</button>`}
            ${!listed && html`
              <div class="room-limits-zone">
                <label for="room-limits-zone-other">Another IANA name</label>
                <input id="room-limits-zone-other" type="text" value=${typed} aria-disabled=${String(saving)}
                  onInput=${event => edit({ window: { ...shown.window, zone: event.currentTarget.value || current.window?.zone || browserZone() } })} />
              </div>`}
            <p>${hoursLine}</p>
          `}
          <label class="room-limits-pick">Requests between agents
            <select value=${String(shown.handoffs)} aria-disabled=${String(saving)}
              onChange=${event => edit({ handoffs: Number(event.currentTarget.value) })}>
              ${HANDOFFS.map(one => html`<option key=${one} value=${String(one)}
                selected=${one === shown.handoffs}>${one ? String(one) : "Off"}</option>`)}
            </select>
          </label>
          <p>An agent that answers can ask another agent with its @ name, at most that many times for each of your messages.</p>
        </div>
        <p class="refusal" role="alert">${note}</p>
        <div class="actions">
          <button type="button" class="secondary" onClick=${() => dialog.current.close()}>Cancel</button>
          <button type="submit" class="primary">Save</button>
        </div>
      </form>
    </${RoomsDialog}>
  `;
}

// --- Messages without @ ---

function WithoutName({ roomId, snapshot, onClose }) {
  const { revision, without_name } = snapshot.policy;
  const { dialog, shown, edit, save, saving, note } = useSettingDraft(roomId, "/api/room/without-name", { revision, without_name });
  return html`
    <${RoomsDialog} dialog=${dialog} title="Messages without @" onClose=${onClose}>
      <form noValidate onSubmit=${save}>
        <div role="radiogroup" aria-labelledby="rooms-dialog-title">${WITHOUT_NAME.map(([word, words, line]) => html`
          <label class="room-choice" key=${word}>
            <input type="radio" name="without-name" value=${word} checked=${shown.without_name === word}
              autofocus=${shown.without_name === word} aria-disabled=${String(saving)}
              onChange=${() => edit({ without_name: word })} />
            <span>${words}<small>${line}</small></span>
          </label>`)}</div>
        <p>A message that names an agent asks only that agent.</p>
        <p class="refusal" role="alert">${note}</p>
        <div class="actions">
          <button type="button" class="secondary" onClick=${() => dialog.current.close()}>Cancel</button>
          <button type="submit" class="primary">Save</button>
        </div>
      </form>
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
    // The person chooses another chat when the room is out of the list.
    await refreshUntil(entries => !entries.some(({ id }) => id === roomId));
  }

  return html`
    <${RoomsDialog} dialog=${dialog} title=${`Delete "${label}"?`} question=${true} onClose=${onClose}>
      <p>The room closes for you and its agents. ${erase ? "Its messages are erased for good."
        : "The server keeps the room’s messages."}</p>
      <label class="erase"><input type="checkbox" checked=${erase}
        onChange=${event => setErase(event.currentTarget.checked)} /> Remove the messages too</label>
      <p class="refusal" role="alert">${note}</p>
      <div class="actions desktop-actions">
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
    if (!act && last.current && document.activeElement === document.body) focusMore();
    last.current = act;
  }, [act]);
  if (act === "agents") {
    return html`<${Agents} key="agents" roomId=${roomId} members=${members} snapshot=${snapshot} onClose=${closed("agents")} />`;
  }
  // A stream that begins again has no policy for a moment, or none any more.
  if (act === "order" && hasOrder(snapshot.policy)) {
    return html`<${AnswersInOrder} key="order" roomId=${roomId} members=${members} snapshot=${snapshot} onClose=${closed("order")} />`;
  }
  if (act === "limits" && hasLimits(snapshot.policy)) {
    return html`<${RoomLimits} key="limits" roomId=${roomId} snapshot=${snapshot} onClose=${closed("limits")} />`;
  }
  if (act === "without-name" && hasWithoutName(snapshot.policy)) {
    return html`<${WithoutName} key="without-name" roomId=${roomId} snapshot=${snapshot} onClose=${closed("without-name")} />`;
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
