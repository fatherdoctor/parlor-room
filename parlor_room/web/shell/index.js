// The shell: the header, the rail and the drawer, and the main area that shows the view of the active entry.
import { element } from "../core/legacy-dom.js";
import { useSlot } from "../core/slots.js";
import { getState, subscribe, useStore } from "../core/store.js";
import { html, render } from "../vendor/preact-htm.js";
import { initSessionDrawer } from "./ui-drawer.js";

// A session is the default: the server names a kind only for an entry that is something else.
function activeKind({ sessions = [], activeId = null }) {
  return sessions.find(entry => entry.id === activeId)?.kind === "room" ? "room" : "session";
}

// The conversation of a session is still the v0.1 markup in index.html, so this draws only the view of a room.
function ActiveView() {
  const kind = useStore(activeKind);
  const banners = useSlot("banner");
  const views = useSlot(`view:${kind}`);
  if (kind === "session") return null;
  return html`
    <div>${banners.map(Banner => html`<${Banner} />`)}</div>
    <div class="active-view-body">${views.map(View => html`<${View} />`)}</div>
  `;
}

// Shows either the v0.1 conversation or the mounted view, never both.
function showKind(state) {
  const room = activeKind(state) === "room";
  for (const [node, hidden] of [[element("history"), room], [element("conversation-footer"), room],
    [element("active-view"), !room]]) {
    if (node.hidden !== hidden) node.hidden = hidden;
  }
}

export function init() {
  initSessionDrawer();
}

// Called once, after every module has filled its slots.
export function mountView() {
  render(html`<${ActiveView} />`, element("active-view"));
  showKind(getState());
  subscribe(showKind);
}
