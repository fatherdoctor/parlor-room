// Rooms made on the page. This file connects new-room.js to the chat list: the heading "Rooms" with its button, and the
// refresh of the list after a change. It puts the entries of room-menu.js into the menu "More"; the view of the room draws
// what they open.
import { lists, upcalls } from "../core/legacy-dom.js";
import { getState, subscribe } from "../core/store.js";
import { setRoomPart } from "../menu/ui-menu.js";
import { forgetSeen } from "../room-feed/feed.js";
import { forgetPosts } from "../room-feed/outbox.js";
import { placeHeading } from "../room-feed/row.js";
import { html, render } from "../vendor/preact-htm.js";
import { NewRoom, ask, canMakeRooms, change, connectList, deletedHere, loadRooms, roomsState } from "./new-room.js";
import { RoomEntries } from "./room-menu.js";

const AGAIN_MS = 10000;

// Calls into the module above this one (see core/legacy-dom.js).
const { refreshSessionSummaries, renderSessions } = upcalls("refreshSessionSummaries", "renderSessions");

const isUnknown = () => roomsState(getState()).state === "loading";

// What this browser keeps for a room that was deleted. The answer is true when a text was not sent.
function forgetRoom(roomId) {
  forgetSeen(roomId);
  return forgetPosts(roomId);
}

// The open room can end on another device. Its stream ends then, and the list says it without the page's usual wait. A room
// that left the list was deleted when its routes answer 410: a changed configuration can take one away too.
// A refused cookie empties the list as well, and then nothing is asked. sessions/links.js counts each refusal in `person`,
// in the same call but after the list is empty, so the count is compared when that call is over.
const signOuts = state => state["ui.quickLinks"].person;

function askIfDeleted({ id, label }) {
  const before = signOuts(getState());
  queueMicrotask(() => {
    if (signOuts(getState()) !== before) return;
    ask(`/api/room/summary?room=${encodeURIComponent(id)}`).catch(({ status }) => {
      if (status === 410) change({ deleted: { name: label, unsent: forgetRoom(id) } });
    });
  });
}

function followOpenRoom() {
  let open = null;
  let asked = false;
  return ({ sessions = [], activeId, rooms = {} }) => {
    if (open && !sessions.some(({ id }) => id === open.id)) {
      const gone = open;
      open = null;
      if (deletedHere.has(gone.id)) forgetRoom(gone.id);
      else askIfDeleted(gone);
    }
    const entry = sessions.find(({ id }) => id === activeId);
    if (entry?.kind !== "room") {
      open = null;
      return;
    }
    if (open?.id !== entry.id) asked = false;
    open = { id: entry.id, label: rooms[entry.id]?.room?.label ?? open?.label ?? entry.label };
    const connection = rooms[entry.id]?.connection;
    if (connection === "connected") asked = false;
    else if (connection === "disconnected" && !asked) {
      asked = true;
      void refreshSessionSummaries();
    }
  };
}

async function start() {
  await loadRooms();
  if (isUnknown()) {
    const again = setInterval(async () => {
      if (!document.hidden) await loadRooms();
      if (!isUnknown()) clearInterval(again);
    }, AGAIN_MS);
  }
  // The first draw of a list clears what is in it, and a site without a session was not drawn yet.
  renderSessions();
  const place = () => lists.forEach(placeHeading);
  place();
  // With no room in the list no row puts the heading below a chat that is new.
  for (const list of lists) new MutationObserver(() => placeHeading(list)).observe(list, { childList: true });
  const heading = state => { const { state: word, pending } = roomsState(state); return `${word} ${canMakeRooms(state)} ${pending}`; };
  let shown = heading(getState());
  subscribe(state => {
    if (heading(state) === shown) return;
    shown = heading(state);
    place();
  });
  subscribe(followOpenRoom());
}

export function init() {
  setRoomPart(RoomEntries);
  // On a wide page the list is always there, and its button is not.
  connectList(refreshSessionSummaries, () => {
    const button = document.getElementById("open-sessions");
    // Without a list there is nothing to open: the sign-in closes every dialog, and it stays in front.
    if (getState().sessions?.length && document.querySelector("#session-rail")?.offsetWidth === 0) button.click();
  });
  const host = document.createElement("div");
  document.body.append(host);
  render(html`<${NewRoom} />`, host);
  // A new device is let in after the modules start, so the first read waits for the first list.
  const stop = subscribe(({ site }) => {
    if (!site) return;
    stop();
    void start();
  });
}
