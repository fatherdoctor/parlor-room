// The header menu: open and close, its entries with the `menu:*` slots, and the Connection details of the selected
// session.
import { element } from "../core/legacy-dom.js";
import { useSlot } from "../core/slots.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { sessionStatus } from "../messages/ui-messages.js";
import { html, render, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { detailRows } from "./session-details.js";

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

function DetailRows({ rows }) {
  return rows.map(([term, value]) => html`<dt>${term}</dt><dd>${String(value)}</dd>`);
}

// The rows are those of the moment the dialog opens; they do not change while a person reads them.
function showDetails() {
  const active = selectedEntry(getState());
  const state = active && getState().chats?.[active.id];
  const rows = active ? detailRows(active, state, sessionStatus(state, active.label)[1])
    : [["Status", element("session-status-text").textContent]];
  render(html`<${DetailRows} rows=${rows} />`, element("connection-details"));
  element("details-dialog").showModal();
}

// The first draw takes over the same markup in index.html and keeps its nodes, because the settings module listens on
// the Text size and Theme buttons. So the menu's own buttons stay first, with the attributes index.html gives them.
// A slot filled after that draw shows at the latest when the menu opens, because opening draws again.
function Menu() {
  const open = useStore(menuOpen);
  const kind = useStore(menuKind);
  const panel = useRef();
  useLayoutEffect(() => {
    if (open) panel.current.querySelector("button").focus();
  }, [open]);
  const closeAfterChoice = event => {
    if (event.target.closest("button")) setMenuOpen(false);
  };
  return html`
    <button type="button" id="open-menu" class="icon-button" title="More" aria-label="More" aria-haspopup="menu"
            aria-expanded=${String(open)} aria-controls="app-menu"
            onClick=${() => setMenuOpen(!menuOpen(getState()))}><span class="menu-dots" aria-hidden="true"></span></button>
    <div id="app-menu" class="app-menu" role="menu" hidden=${!open} ref=${panel} onClick=${closeAfterChoice}>
      <button type="button" id="open-text-size" role="menuitem" aria-haspopup="dialog"
              aria-controls="text-size-dialog">Text size</button>
      <button type="button" id="open-theme" role="menuitem" aria-haspopup="dialog"
              aria-controls="theme-dialog">Theme</button>
      <button type="button" id="open-details" role="menuitem" aria-haspopup="dialog"
              aria-controls="details-dialog" onClick=${showDetails}>Connection details</button>
      ${useSlot(`menu:${kind}`).map(Entry => html`<${Entry} />`)}
      ${useSlot("menu:all").map(Entry => html`<${Entry} />`)}
    </div>
  `;
}

export function initMenu() {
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
