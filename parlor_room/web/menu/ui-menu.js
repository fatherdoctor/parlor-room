// The header menu: open and close, its entries with the `menu:*` slots, and the Connection details of the selected
// session.
import { PHONE } from "../shell/phone.js";
import { element } from "../core/legacy-dom.js";
import { me } from "../core/me.js";
import { provide, useSlot } from "../core/slots.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { sessionStatus } from "../messages/ui-messages.js";
import { html, render, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { SettingValue, startSettingsDetails } from "./live-settings.js";
import { detailRows, setPhoneOpener, shortModel } from "./session-details.js";
import { SettingList } from "./setting-list.js";

const menuSlice = createSlice("ui.menu", { open: false });
const menuOpen = state => state["ui.menu"].open;

function setMenuOpen(open) {
  menuSlice.update(menu => menu.open === open ? menu : { ...menu, open });
}

function selectedEntry({ sessions = [], activeId = null }) {
  return sessions.find(entry => entry.id === activeId) ?? null;
}

// A session is the default: the server names a kind only for an entry that is something else.
function menuKind(state) {
  return selectedEntry(state)?.kind === "room" ? "room" : "session";
}

const settingFields = new Map([["Model", "model"], ["Permissions", "permission_mode"]]);

function DetailRows({ rows, session, choices }) {
  return rows.map(([term, value]) => {
    const field = choices && settingFields.get(term);
    // The phone bar shows a known model name short; the dialog shows it the same way, also when it changes live.
    const content = field ? html`<${SettingValue} key=${session} session=${session} field=${field} value=${value}
      short=${field === "model" ? shortModel : undefined} />` : String(value);
    return html`<dt>${term}</dt><dd>${content}</dd>`;
  });
}

// The rows are those of the moment the dialog opens. On a phone, a value that the session lets a user change follows it
// and has its choices here. A wide page has them at the labels under the message box.
// `field` is what a tap on the phone bar asked for: startSettingsDetails checks the chat and its offer again, and the
// list opens here when it still stands. A choice or a question never goes along to another chat.
let detailsOpener = null;

function showDetails(field, sessionId) {
  const store = getState();
  const active = selectedEntry(store);
  const state = active && store.chats?.[active.id];
  const narrow = matchMedia(PHONE).matches;
  const requested = narrow && sessionId === active?.id ? field : null;
  const rows = active ? detailRows(active, state, sessionStatus(state, active.label)[1], narrow)
    : [["Status", element("session-status-text").textContent]];
  startSettingsDetails(active, state, requested);
  render(html`<${DetailRows} rows=${rows} session=${active?.id} choices=${narrow} />`, element("connection-details"));
  const options = requested
    ? element("connection-details").querySelector(`[data-field="${requested}"] .live-setting-options`) : null;
  detailsOpener = field === null ? "summary" : field ?? null;
  // The dialog gives the focus back where it stood when it opened: the target of the bar, or the More button.
  closeTarget()?.focus();
  element("details-dialog").showModal();
  if (options) {
    // Keep keyboard navigation on the choices, even when the rows above them are tall.
    options.scrollIntoView({ block: "nearest" });
    const choice = options.querySelector('[aria-current="true"]') ?? options.querySelector("button");
    choice?.focus();
  }
}

// Where closing gives the focus back: the target of the bar that opened the dialog, or the More button. The bar is
// rebuilt when what it says changes, so its node is looked up again; a hidden node cannot take the focus.
function closeTarget() {
  const node = detailsOpener && document.querySelector(`.phone-context [data-field="${detailsOpener}"]`);
  return node && node.offsetParent !== null ? node : element("open-menu");
}

function closeDetails() {
  closeTarget()?.focus();
}

// The part above the page's own entries: the entries of the open room (rooms/room-menu.js). It draws nothing without such a
// room or without the right, and decides that itself. rooms/index.js gives it, so this module does not know the rooms.
let RoomPart = null;
export function setRoomPart(component) {
  RoomPart = component;
}

// Name and trophies apply to both sessions and direct rooms. Keep those shared actions
// together before the details, with the entries specific to one kind after them.
function Actions({ actions = [] }) {
  return html`
    ${RoomPart && html`<${RoomPart} />`}
    ${actions.map(Entry => html`<${Entry} />`)}
  `;
}

function Details({ details = [] }) {
  return html`
    <button type="button" id="open-details" role="menuitem" aria-haspopup="dialog"
            aria-controls="details-dialog" onClick=${() => showDetails()}>Connection details</button>
    ${details.map(Entry => html`<${Entry} />`)}
  `;
}

// A slot filled after that draw, and the part of the room, show at the latest when the menu opens, because opening draws again.
function Menu() {
  const open = useStore(menuOpen);
  const kind = useStore(menuKind);
  // useSlot leaves out what the person may not use, but it does not draw again by itself.
  const rights = useStore(state => me(state).capabilities.join(" "));
  const entries = useSlot(`menu:${kind}`);
  const other = useSlot(kind === "room" ? "menu:session" : "menu:room");
  const actions = entries.filter(Entry => other.includes(Entry));
  const details = entries.filter(Entry => !other.includes(Entry));
  const panel = useRef();
  useLayoutEffect(() => {
    if (open) panel.current.querySelector("button").focus();
  }, [open]);
  // The entry with the focus can go with its right while the menu is open.
  useLayoutEffect(() => {
    if (open && document.activeElement === document.body) panel.current.querySelector("button").focus();
  }, [rights]);
  const closeAfterChoice = event => {
    if (event.target.closest("button")) setMenuOpen(false);
  };
  const walk = event => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const items = [...panel.current.querySelectorAll("button")];
    items.at((items.indexOf(document.activeElement) + step) % items.length).focus();
  };
  return html`
    <button type="button" id="open-menu" class="icon-button" title="More" aria-label="More" aria-haspopup="menu"
            aria-expanded=${String(open)} aria-controls="app-menu"
            onClick=${() => setMenuOpen(!menuOpen(getState()))}><span class="menu-dots" aria-hidden="true"></span></button>
    <div id="app-menu" class="app-menu" role="menu" hidden=${!open} ref=${panel} onClick=${closeAfterChoice}
         onKeyDown=${walk}>
      ${useSlot("menu:all").map(Entry => html`<${Entry} actions=${actions} details=${details} />`)}
    </div>
    <${SettingList} />
  `;
}

export function initMenu() {
  provide("menu:all", { id: "actions", order: -20, component: Actions });
  provide("menu:all", { id: "details", order: -10, component: Details });
  // The bar of a phone opens the dialog with the field a tap asked for (session-details.js).
  setPhoneOpener(showDetails);
  element("details-dialog")?.addEventListener("close", closeDetails);
  render(html`<${Menu} />`, document.querySelector(".menu-anchor"));
  document.addEventListener("click", event => {
    if (menuOpen(getState()) && !event.target.closest(".menu-anchor")) setMenuOpen(false);
  });
  // Added here and not in an effect: this listener must come before the shell's (see modules.js).
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && menuOpen(getState())) {
      event.preventDefault();
      setMenuOpen(false);
      element("open-menu").focus();
    }
  });
}
