// The exchange room of the page (docs/designs/v05-exchange-room.md): the entry in the room's
// menu, a section of the Settings dialog, and the banner above a shared room.
// The menu entry opens the window of the open shared room (exchange/people.js) with its people, the
// cut and the removal, and the banner says a fault of the link (exchange/status.js). A part draws only where the exchange
// has a place: the menu entry and the banner only in the shared room that is open, and the section while the site
// has a shared room, as Settings is of the whole site. A local room draws nothing of the exchange.
//
// The exchange of a room is managed in that room, in the window of the menu entry, so the Settings section holds no
// control of its own and only says where it stands. The menu offers no act whose route is not wired today: the people
// of the pairing and nothing else.
import { provide } from "../core/slots.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { html, render, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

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

// Each part of the folder is asked for when the page first needs it, and not at the start: the status when a shared
// room is open, and the people when the menu entry is pressed, as core/me.js asks for legacy-dom.js by the act that
// reaches it. So a room that is not shared asks for nothing of the exchange beyond the entry of the folder and the
// stylesheet that index.html links, and each part is asked for once.
let peoplePart = null;
let statusPart = null;
const loadPeople = () => peoplePart ??= import("./people.js");
const loadStatus = () => statusPart ??= import("./status.js");

// The room whose people the dialog holds, by its ID, or null while it is closed. The menu draws its entry each time
// it opens, so the entry holds no hook; the dialog stands in one place of the page and goes with the room it shows,
// as the trophies dialog does (trophies/window.js).
const shown = createSlice("ui.exchange", null);
let stand = null;

// The dialog of the people: one heading, one close button, and the list of exchange/people.js inside.
function ExchangeWindows() {
  const room = useStore(state => state["ui.exchange"]);
  const [People, setPeople] = useState(null);
  const box = useRef(null);
  // The dialog opens with its heading, and the list comes with the part that draws it.
  useEffect(() => {
    if (room) void loadPeople().then(({ ExchangePeople }) => setPeople(() => ExchangePeople));
  }, [room]);
  // The entry gives the focus to the menu's own button before it opens, so closing the dialog gives it back there.
  useLayoutEffect(() => { if (room && box.current) box.current.showModal(); }, [room]);
  if (!room) return null;
  return html`<dialog class="room-dialog" ref=${box} aria-labelledby="exchange-title"
      onClose=${() => shown.update(() => null)}>
    <div class="dialog-head">
      <h2 id="exchange-title">Exchange</h2>
      <button type="button" class="icon-button" aria-label="Close" onClick=${() => box.current.close()}>
        <span class="close-cross" aria-hidden="true"></span></button>
    </div>
    ${People && html`<${People} room=${room} />`}
  </dialog>`;
}

// Opens the people of one shared room. The routes take the room by its ID, and another room is another pairing, so
// the list starts again for each one.
function openPeople(room) {
  if (!stand) {
    stand = document.createElement("div");
    document.body.append(stand);
    render(html`<${ExchangeWindows} />`, stand);
  }
  shown.update(() => room.id);
}

// The entry in the room's menu: the people of the open shared room. The menu draws it each time it opens, so it
// holds no hook, as the other room entries do (sessions/names.js, trophies/window.js).
function ExchangeMenuEntry() {
  const room = activeShared(getState());
  if (!room) return null;
  return html`<button type="button" role="menuitem" aria-haspopup="dialog" onClick=${() => {
    // The entry goes with the menu, so the dialog gives the focus back to the menu's own button.
    document.getElementById("open-menu").focus();
    openPeople(room);
  }}>Exchange</button>`;
}

// The section of the Settings dialog. It follows the list, so it appears with the first shared room. It has no control
// of its own: the exchange of a room is managed in that room, and the section says where (docs/using-the-page.md).
function ExchangeSetting() {
  if (!useStore(hasShared)) return null;
  return html`
    <h3>Exchange</h3>
    <p class="dialog-note">Each shared room is managed in the room itself. Open the room's menu and select Exchange.</p>
  `;
}

// The banner above the open room. It follows the open room, so it comes and goes with a switch between rooms. It says
// what is wrong with the link (exchange/status.js). While the link works, and until the first snapshot of the room
// carries its `exchange` key, it draws nothing, so the place above the chat stays empty and takes no height.
function ExchangeBanner() {
  const room = useStore(activeShared);
  const exchange = useStore(state => (room ? state.rooms?.[room.id]?.exchange ?? null : null));
  const [Status, setStatus] = useState(null);
  // The status comes with the part that draws it.
  useEffect(() => {
    if (room) void loadStatus().then(({ ExchangeStatusBanner }) => setStatus(() => ExchangeStatusBanner));
  }, [room]);
  return room && Status && exchange ? html`<${Status} />` : null;
}

export function init() {
  provide("menu:room", { id: "exchange", order: 5, component: ExchangeMenuEntry });
  provide("settings", { id: "exchange", order: 70, component: ExchangeSetting });
  provide("banner", { id: "exchange", component: ExchangeBanner });
}
