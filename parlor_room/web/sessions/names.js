// The name and the icon of each agent in the chat list, and what opens the dialog that changes them. The name belongs to
// the list: a room has a chat name of its own for the same agent. The icon is one, so an agent that is in a room has the
// face of that room here. The server keeps both (settings_api.py), and the dialog is the one of the rooms.
import { request } from "../core/api.js";
import { upcalls } from "../core/legacy-dom.js";
import { can } from "../core/me.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { currentLook, roomPictures } from "../looks.js";
import { agentLooks } from "../room-feed/members.js";
import { RenameDialog, loadRenameStyle } from "../room-feed/rename.js";
import { connectPictures } from "../rooms/room-menu.js";
import { usePerson } from "../settings/person.js";
import { adjacentMove } from "./arrange.js";
import { html, render, useLayoutEffect, useRef } from "../vendor/preact-htm.js";

// A call into ui-sessions.js, which holds the list (see core/legacy-dom.js).
const { chatNamed, moveChat } = upcalls("chatNamed", "moveChat");

const isRoom = entry => entry.kind === "room";
const isDirect = entry => isRoom(entry) && entry.form === "direct";

// The members of one room as the list draws them: the open room speaks from its stream, which is newer than the list.
const listed = (entry, live) => (live?.id === entry.id ? live.members : entry.members) ?? [];

// The agents of the list: { byEntry, all }. `byEntry` has the agent of each row that stands for one, by the ID of the row,
// and `all` has each agent once, also a member of a room without a row. `live` is { id, members } of the open room, whose
// stream is newer than the list. `person` is the face that the person chose, which no agent gets by itself. The faces and
// the colors are the ones that room-feed/members.js works out for the room, so one agent has one face everywhere.
export function listAgents(entries, look, live = null, person = null) {
  const { found } = agentLooks(entries, look, live, person);

  const byEntry = new Map();
  for (const entry of entries) {
    const member = listed(entry, live)[0];
    const id = isDirect(entry) ? member?.id : isRoom(entry) ? undefined : entry.id;
    const agent = found.get(id);
    if (!agent) continue;
    // The chat name comes from the agent's rooms (`agent.profile.name`), else from the site choice when in no room.
    // The formal name of the list is another one, and the label of the configuration stands apart from both.
    const row = { ...agent, label: entry.standard ?? entry.label, listName: entry.given?.name ?? null,
      profile: { ...agent.profile, name: agent.profile.name ?? entry.given?.room_name ?? null } };
    byEntry.set(entry.id, row);
    // The dialog says who has a face, by the name in the list.
    if (!isRoom(entry) || found.get(id).label === id) found.set(id, row);
  }
  return { byEntry, all: [...found.values()] };
}

// What the open room says of its members' icons, as text: a snapshot comes each time somebody works, and the list draws
// again only when an icon changed. The name in the room is there too, so a new one shows at once.
function liveIcons({ rooms, sessions = [], activeId }) {
  const members = rooms?.[activeId]?.members;
  if (!Array.isArray(members) || !sessions.some(entry => entry.id === activeId && isRoom(entry))) return "";
  return JSON.stringify({ id: activeId, members: members.filter(member => typeof member?.id === "string")
    .map(({ id, profile }) => ({ id, name: profile?.name ?? null, look: profile?.look ?? null, face: profile?.face ?? null })) });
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

function MoveButtons({ id }) {
  const entries = useStore(state => state.sessions) ?? [];
  const notice = useStore(state => state["ui.orderNotice"]);
  const button = (step, label) => {
    // A chat of another computer is no part of the order that the page can save (settings_api.py refuses it), so the
    // arrows look at the local rows alone.
    const before = adjacentMove(entries.filter(row => !row.host), id, step);
    return html`<button type="button" class="secondary" aria-disabled=${String(before === undefined)}
      onClick=${() => before !== undefined && moveChat(id, before)}>${label}</button>`;
  };
  return html`${button(-1, "Move up")} ${button(1, "Move down")}
    <p role="status" class=${notice.failed ? "order-note" : "visually-hidden"}>${notice.text}</p>`;
}

// The two names of one agent, as `/api/settings/chat` takes them: `list_name` is the formal name of the list and
// `room_name` the name in a room. The route calls the formal one `name`, and refuses a wrong one with `invalid_name`; the
// dialog reads that as the field of the list, so the word becomes `invalid_list_name` here.
async function saveChat(id, values) {
  const body = { chat: id };
  // Send only the keys that changed, so omitted fields keep what the server already stores.
  if ("list_name" in values) body.name = values.list_name;
  if ("name" in values) body.room_name = values.name;
  if ("look" in values) body.look = values.look;
  if ("face" in values) body.face = values.face;
  try {
    return await request("/api/settings/chat", body);
  } catch (error) {
    if (error?.error === "invalid_name") throw { ...error, error: "invalid_list_name" };
    throw error;
  }
}

// Saves the changed values of one agent. The row of the list and the rooms that hold the agent show the answer at once.
export async function nameAgent(id, values) {
  const answer = await saveChat(id, values);
  chatNamed(id, {
    ...("name" in values ? { room_name: values.name } : {}),
    ...("look" in values ? { look: values.look } : {}),
    ...("face" in values ? { face: values.face } : {}),
  }, answer);
  return answer;
}

// "Skip" at the question for a chat name (onboard/join-card.js). The server keeps it, so no device asks again.
export async function skipName(id) {
  chatNamed(id, {}, await request("/api/settings/chat", { chat: id, skip_name: true }));
}

function NameDialog() {
  const id = useStore(state => state["ui.naming"]);
  const wrapper = useRef(null);
  const entries = useStore(state => state.sessions) ?? [];
  const { byEntry, all } = useAgents(entries);
  const agent = byEntry.get(id);
  // The row of the list that the dialog is of. Its label is the name that the person gave, which is the formal name.
  const entry = entries.find(one => one.id === id);
  const names = useStore(canName);
  // It closes with the right, and does not come back by itself.
  useLayoutEffect(() => { if (id !== null && !names) slice.update(() => null); }, [id, names]);
  useLayoutEffect(() => {
    if (!agent || !names) return;
    // The shared dialog keeps its own form. Mount these chat-list controls beside its heading.
    const controls = document.createElement("div");
    controls.className = "order-actions";
    wrapper.current.querySelector(".dialog-head").after(controls);
    render(html`<${MoveButtons} id=${id} />`, controls);
    return () => { render(null, controls); controls.remove(); };
  }, [id, Boolean(agent), names]);
  if (!agent || !entry || !names) return null;
  return html`<div ref=${wrapper}><${RenameDialog} key=${id} subject=${agent} members=${all} onClose=${() => slice.update(() => null)}
    title=${`Name and icon of ${entry.label}`}
    save=${values => nameAgent(id, values)} /></div>`;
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

// The entry of the three-dot menu. The menu draws it each time it opens, so it holds no hook. A chat of another computer
// has no name and icon of its own here: the server does not hold it, so it would answer `unknown_chat`.
export function NameEntry() {
  const { sessions = [], activeId } = getState();
  const entry = sessions.find(({ id }) => id === activeId);
  if (!entry || !canName() || entry.host || (isRoom(entry) && !isDirect(entry))) return null;
  return html`<button type="button" role="menuitem" aria-haspopup="dialog" onClick=${() => {
    // The entry goes with the menu, so the dialog gives the focus back to the menu's own button.
    document.getElementById("open-menu").focus();
    openNames(entry.id);
  }}>Name and icon</button>`;
}
