// The shared room's view, its row in the chat list, and what the room adds to the message box.
import { provide } from "../core/slots.js";
import { getState } from "../core/store.js";
import { html, useEffect, useState } from "../vendor/preact-htm.js";
import { RoomRow } from "./row.js";

// feed.js looks up elements of the page while it loads (through messages/row.js). So it loads when a room is first
// shown, and this entry file can be read without a page.
let feed = null;

function LoadedView() {
  const [state, setState] = useState(feed ? "ready" : "loading");
  useEffect(() => {
    if (feed) return undefined;
    let mounted = true;
    const show = next => { if (mounted) setState(next); };
    import("./feed.js").then(module => {
      feed = module;
      show("ready");
    }, () => show("failed"));
    return () => { mounted = false; };
  }, []);
  if (state === "ready") return html`<${feed.RoomFrame} />`;
  return html`<p class="empty" role="status">
    ${state === "failed" ? "Could not load the room. Reload the page to try again." : "Loading the room…"}
  </p>`;
}

// The shell shows this slot only while a room is the active entry.
function RoomView() {
  return getState().activeId == null ? null : html`<${LoadedView} />`;
}

// Draws nothing yet: the mention picker is a task of its own.
function MentionPicker() {
  return null;
}

function ComposerExtra({ viewId, text, field }) {
  if (!viewId || !feed) return null;
  return html`
    <${MentionPicker} viewId=${viewId} text=${text} field=${field} />
    <${feed.SendLine} viewId=${viewId} text=${text} />
  `;
}

export function init() {
  provide("view:room", { id: "room-feed", order: 10, component: RoomView });
  provide("list-row:room", { id: "room-feed", order: 10, component: RoomRow });
  provide("composer-extra:room", { id: "room-feed", order: 10, component: ComposerExtra });
}
