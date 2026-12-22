// The name and the icon of each agent in the chat list, and what opens the dialog that changes them. The name belongs to
// the list: a room has a chat name of its own for the same agent. The icon is one, so an agent that is in a room has the
// face of that room here. The server keeps both (settings_api.py), and the dialog is the one of the rooms.
import { request } from "../core/api.js";
import { upcalls } from "../core/legacy-dom.js";
import { can } from "../core/me.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { colorWords, currentLook, faceWords, roomPictures } from "../looks.js";
import { RenameDialog, loadRenameStyle } from "../room-feed/rename.js";
import { connectPictures } from "../rooms/room-menu.js";
import { usePerson } from "../settings/person.js";
import { html, render, useLayoutEffect, useRef } from "../vendor/preact-htm.js";

// A call into ui-sessions.js, which holds the list (see core/legacy-dom.js).
const { chatNamed } = upcalls("chatNamed");

const isRoom = entry => entry.kind === "room";
const isDirect = entry => isRoom(entry) && entry.form === "direct";

// The agents of the list: { byEntry, all }. `byEntry` has the agent of each row that stands for one, by the ID of the row,
// and `all` has each agent once, also a member of a room without a row. `live` is { id, members } of the open room, whose
// stream is newer than the list. `person` is the face that the person chose, which no agent gets by itself.
export function listAgents(entries, look, live = null, person = null) {
  const found = new Map();
  const add = (rows, words, colors) => {
    for (const { id, face, color } of rows) {
      if (found.has(id)) continue;
      found.set(id, { id, label: id, profile: { name: null, look: color ?? null, face: face ?? null },
        face: words.get(id), color: colors.get(id) });
    }
  };
  const membersOf = room => (live?.id === room.id ? live.members : room.members ?? [])
    .map(({ id, look: color, face }) => ({ id, role: "agent", color, face }));
  // The group room first: when two rooms would draw one agent with two faces, the list has the one of the group. Each room
  // is worked out alone, as the room itself does it.
  const rooms = entries.filter(isRoom).sort((a, b) => isDirect(a) - isDirect(b));
  for (const room of rooms) {
    const members = membersOf(room);
    add(members, faceWords(members, look, person), colorWords(members));
  }
  // The others get what the agents of the rooms leave.
  const others = entries.filter(entry => !isRoom(entry) && !found.has(entry.id))
    .map(({ id, given }) => ({ id, role: "agent", color: given?.look, face: given?.face }));
  const everybody = [...[...found.values()].map(({ id, face, color }) => ({ id, role: "agent", face, color })), ...others];
  add(others, faceWords(everybody, look, person), colorWords(everybody));

  const byEntry = new Map();
  for (const entry of entries) {
    const id = isDirect(entry) ? membersOf(entry)[0]?.id : isRoom(entry) ? undefined : entry.id;
    const agent = found.get(id);
    if (!agent) continue;
    const row = { ...agent, label: entry.standard ?? entry.label,
      profile: { ...agent.profile, name: entry.given?.name ?? null } };
    byEntry.set(entry.id, row);
    // The dialog says who has a face, by the name in the list.
    if (!isRoom(entry) || found.get(id).label === id) found.set(id, row);
  }
  return { byEntry, all: [...found.values()] };
}

// What the open room says of its members' icons, as text: a snapshot comes each time somebody works, and the list draws
// again only when an icon changed.
function liveIcons({ rooms, sessions = [], activeId }) {
  const members = rooms?.[activeId]?.members;
  if (!Array.isArray(members) || !sessions.some(entry => entry.id === activeId && isRoom(entry))) return "";
  return JSON.stringify({ id: activeId, members: members.filter(member => typeof member?.id === "string")
    .map(({ id, profile }) => ({ id, look: profile?.look ?? null, face: profile?.face ?? null })) });
}

export function useAgents(entries) {
  const live = useStore(liveIcons);
  return listAgents(entries, useStore(currentLook), live ? JSON.parse(live) : null, usePerson().profile.face);
}

// --- The pictures of the group rooms ---

// { face, color } of each group room by its ID, as the list draws it. `without` leaves the choice of one room out.
function picturesOf(entries, look, without = null) {
  return roomPictures(entries.filter(entry => isRoom(entry) && !isDirect(entry))
    .map(({ id, given }) => ({ id, face: id === without ? null : given?.face })), look);
}

export const useRoomPictures = entries => picturesOf(entries, useStore(currentLook));

// What Rename of a room needs of the list (rooms/room-menu.js). It cannot import this file, which looks up page elements.
connectPictures({
  // `choice` is the picture that the person chose, or null, and `standard` the one that the room has without a choice. The
  // pictures that another room was given are `taken`. No picture at all is null.
  describe(state, id) {
    const { sessions = [] } = state;
    const look = currentLook(state);
    const pictures = look?.rooms ?? [];
    const room = sessions.find(entry => entry.id === id);
    const { face: standard, color } = picturesOf(sessions, look, id).get(id) ?? {};
    if (!pictures.length || !standard) return null;
    return { pictures, color, standard, choice: pictures.includes(room.given?.face) ? room.given.face : null,
      taken: new Map(sessions.filter(entry => entry.id !== id && isRoom(entry) && !isDirect(entry) && entry.given?.face)
        .map(entry => [entry.given.face, entry.label])) };
  },
  async save(id, face) {
    const values = { name: null, look: null, face };
    chatNamed(id, values, await request("/api/settings/chat", { chat: id, ...values }));
  },
});

// --- The dialog ---

const slice = createSlice("ui.naming", null);

function NameDialog() {
  const id = useStore(state => state["ui.naming"]);
  const { byEntry, all } = useAgents(useStore(state => state.sessions) ?? []);
  const agent = byEntry.get(id);
  const names = useStore(canName);
  // It closes with the right, and does not come back by itself.
  useLayoutEffect(() => { if (id !== null && !names) slice.update(() => null); }, [id, names]);
  if (!agent || !names) return null;
  return html`<${RenameDialog} key=${id} subject=${agent} members=${all} onClose=${() => slice.update(() => null)}
    hint=${`The name in this list. Standard: ${agent.label}.`}
    save=${async values => chatNamed(id, values, await request("/api/settings/chat", { chat: id, ...values }))} />`;
}

let host = null;

// A name in the list is the same for everybody, so it is for an owner. The server does not check the role yet
// (core/me.js).
export const canName = state => can("administer", state);

// Opens "Name and icon" for a row of the list. A room of several agents has none.
export function openNames(id) {
  loadRenameStyle();
  if (!host) {
    host = document.createElement("div");
    document.body.append(host);
    render(html`<${NameDialog} />`, host);
  }
  slice.update(() => id);
}

// The entry of the three-dot menu. The menu draws it each time it opens, so it holds no hook.
export function NameEntry() {
  const { sessions = [], activeId } = getState();
  const entry = sessions.find(({ id }) => id === activeId);
  if (!entry || !canName() || (isRoom(entry) && !isDirect(entry))) return null;
  return html`<button type="button" role="menuitem" aria-haspopup="dialog" onClick=${() => {
    // The entry goes with the menu, so the dialog gives the focus back to the menu's own button.
    document.getElementById("open-menu").focus();
    openNames(entry.id);
  }}>Name and icon</button>`;
}

// --- The long press ---

const HOLD_MS = 500;
const MOVED_PX = 10;

// { handlers, ended } of a row. A finger that stays opens the dialog, and `ended()` tells the click after it, once, that it
// does not select the row. A
// finger that moves scrolls. Some browsers report a long press as a request for a context menu, and so do the right
// button of a mouse and the menu key; all of them open the dialog.
export function useLongPress(open) {
  const press = useRef({ timer: null, x: 0, y: 0, done: false }).current;
  if (!open) return { handlers: {}, ended: () => false };
  const stop = () => clearTimeout(press.timer);
  const start = () => {
    stop();
    if (press.done) return;
    press.done = true;
    open();
  };
  const handlers = {
    onPointerDown: event => {
      stop();
      Object.assign(press, { x: event.clientX, y: event.clientY, done: false });
      if (event.pointerType !== "mouse") press.timer = setTimeout(start, HOLD_MS);
    },
    onPointerMove: event => {
      if (Math.hypot(event.clientX - press.x, event.clientY - press.y) > MOVED_PX) stop();
    },
    onPointerUp: stop,
    onPointerCancel: stop,
    onPointerLeave: stop,
    onContextMenu: event => {
      event.preventDefault();
      // A key has no press before it.
      if (event.pointerType !== "touch" && event.pointerType !== "pen") press.done = false;
      start();
    },
  };
  const ended = () => {
    const { done } = press;
    press.done = false;
    return done;
  };
  return { handlers, ended };
}
