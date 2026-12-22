// The header menu: open and close, and the Connection details of the selected session.
import { element, followSessions, textElement } from "../core/legacy-dom.js";
import { sessionStatus } from "../messages/ui-messages.js";
import { detailRows } from "./session-details.js";

// The selected entry and the per-session states, read from the store. sessions/ui-sessions.js owns and writes them.
let active;
let states;
followSessions((entry, chats) => {
  active = entry;
  states = chats;
});

export function initMenu() {
  const menu = element("app-menu");
  const toggle = element("open-menu");
  const setOpen = open => {
    menu.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
  };
  toggle.addEventListener("click", () => {
    setOpen(menu.hidden);
    if (!menu.hidden) menu.querySelector("button").focus();
  });
  menu.addEventListener("click", event => {
    if (event.target.closest("button")) setOpen(false);
  });
  document.addEventListener("click", event => {
    if (!menu.hidden && !event.target.closest(".menu-anchor")) setOpen(false);
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !menu.hidden) {
      event.preventDefault();
      setOpen(false);
      toggle.focus();
    }
  });
  element("open-details").addEventListener("click", () => {
    const state = active && states.get(active.id);
    const rows = active ? detailRows(active, state, sessionStatus(state, active.label)[1])
      : [["Status", element("session-status-text").textContent]];
    element("connection-details").replaceChildren(...rows.flatMap(([term, value]) =>
      [textElement("dt", term), textElement("dd", String(value))]));
    element("details-dialog").showModal();
  });
}
