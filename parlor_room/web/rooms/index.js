// Rooms made on the page. This file connects new-room.js to the chat list: the heading "Rooms" with its button, and the
// refresh of the list after a change. room-menu.js is drawn by the view of the room.
import { lists, upcalls } from "../core/legacy-dom.js";
import { getState, subscribe } from "../core/store.js";
import { placeHeading } from "../room-feed/row.js";
import { html, render } from "../vendor/preact-htm.js";
import { NewRoom, connectList, loadRooms, roomsState } from "./new-room.js";

// Calls into the module above this one (see core/legacy-dom.js).
const { refreshSessionSummaries, renderSessions } = upcalls("refreshSessionSummaries", "renderSessions");

async function start() {
  await loadRooms();
  // The first draw of a list clears what is in it, and a site without a session was not drawn yet.
  renderSessions();
  const place = () => lists.forEach(placeHeading);
  place();
  // With no room in the list no row puts the heading below a chat that is new.
  for (const list of lists) new MutationObserver(() => placeHeading(list)).observe(list, { childList: true });
  let { state: shown } = roomsState(getState());
  subscribe(state => {
    if (roomsState(state).state === shown) return;
    shown = roomsState(state).state;
    place();
  });
}

export function init() {
  connectList(refreshSessionSummaries);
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
