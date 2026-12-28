// The exchange room of the page (docs/designs/v05-exchange-room.md, section 7, task 25): the entry in the room's
// menu, a section of the Settings dialog, and the banner above a shared room. This is the skeleton of the folder;
// the later tasks of the design give the three parts their words. A part draws only where the exchange has a place:
// the menu entry and the banner only in the shared room that is open, and the section while the site has a shared
// room, as Settings is of the whole site. A local room draws nothing of the exchange.
import { provide } from "../core/slots.js";
import { getState, useStore } from "../core/store.js";
import { html } from "../vendor/preact-htm.js";

// The open chat, when it is a room of the one kind the exchange serves, or null. The kind comes from the snapshot of
// the open room first and from the list after it, as the row in the chat list reads it; the head reads its snapshot
// alone.
function activeShared({ sessions = [], activeId = null, rooms = {} }) {
  const entry = sessions.find(row => row.id === activeId);
  if (entry?.kind !== "room") return null;
  const kind = rooms[activeId]?.room?.kind ?? entry.room_kind;
  return kind === "shared" ? entry : null;
}

// The site has a room of the shared kind: the Settings section shows while any room is shared, whatever is open.
const hasShared = ({ sessions = [] }) =>
  sessions.some(({ kind, room_kind }) => kind === "room" && room_kind === "shared");

// The entry in the room's menu. The menu draws it each time it opens, so it holds no hook, as the other room
// entries do. Until the later tasks give it a place to open, it opens nothing.
function ExchangeMenuEntry() {
  if (!activeShared(getState())) return null;
  return html`<button type="button" role="menuitem">Exchange</button>`;
}

// The section of the Settings dialog. It follows the list, so it appears with the first shared room.
function ExchangeSetting() {
  if (!useStore(hasShared)) return null;
  return html`
    <h3>Exchange</h3>
    <p class="dialog-note">The exchange of this site will be managed here.</p>
  `;
}

// The banner above the open room. It follows the open room, so it comes and goes with a switch between rooms.
function ExchangeBanner() {
  if (!useStore(activeShared)) return null;
  return html`<p class="exchange-note">This room is shared with another site.</p>`;
}

export function init() {
  provide("menu:room", { id: "exchange", order: 5, component: ExchangeMenuEntry });
  provide("settings", { id: "exchange", order: 70, component: ExchangeSetting });
  provide("banner", { id: "exchange", component: ExchangeBanner });
}
