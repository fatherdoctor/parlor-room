// The shell: the header, the rail and the drawer, and the main area that shows the view of the active entry.
import { element } from "../core/legacy-dom.js";
import { useSlot } from "../core/slots.js";
import { getState, subscribe, useStore } from "../core/store.js";
import { closeView, currentView } from "../core/view.js";
import { html, render } from "../vendor/preact-htm.js";
import { initSessionDrawer } from "./ui-drawer.js";

// A session is the default: the server names a kind only for an entry that is something else.
function activeKind({ sessions = [], activeId = null }) {
  return sessions.find(entry => entry.id === activeId)?.kind === "room" ? "room" : "session";
}

// The slot of the main area: an open view has the place of the selected chat.
const activeSlot = state => `view:${currentView(state) ?? activeKind(state)}`;

// The conversation of a session is still the v0.1 markup in index.html, so this draws only the other views.
function ActiveView() {
  const slot = useStore(activeSlot);
  const banners = useSlot("banner");
  const views = useSlot(slot);
  if (slot === "view:session") return null;
  return html`
    <div>${banners.map(Banner => html`<${Banner} />`)}</div>
    <div class="active-view-body">${views.map(View => html`<${View} />`)}</div>
  `;
}

// Shows either the v0.1 conversation or the mounted view, never both.
function showKind(state) {
  const mounted = activeSlot(state) !== "view:session";
  for (const [node, hidden] of [[element("history"), mounted], [element("conversation-footer"), mounted],
    [element("active-view"), !mounted]]) {
    if (node.hidden !== hidden) node.hidden = hidden;
  }
}

// A person who selects another chat wants to see it, so the open view closes.
function followChat() {
  let { activeId } = getState();
  return state => {
    if (state.activeId === activeId) return;
    activeId = state.activeId;
    closeView();
  };
}

export function init() {
  initSessionDrawer();
}

// Called once, after every module has filled its slots.
export function mountView() {
  render(html`<${ActiveView} />`, element("active-view"));
  showKind(getState());
  subscribe(followChat());
  subscribe(showKind);
}
