// The first line of a room that was made on this page: whom a message asks, with the real @ names, and "@everyone " in the box
// when the room has two or more agents (docs/designs/first-install.md, section 5, step 10).
import { writeDraft } from "../composer/box.js";
import { createSlice, getState, subscribe } from "../core/store.js";
import { memberName, roster, text } from "../room-feed/members.js";

// For each room ID true from the moment it is made until it has a message.
const slice = createSlice("ui.first-line", {});

export function beginRoom(roomId, agents) {
  slice.update(rooms => ({ ...rooms, [roomId]: true }));
  if (agents > 1) writeDraft(roomId, draft => draft || "@everyone ");
}

export function firstLine(members) {
  const named = members.filter(member => text(member.handle));
  if (named.length < 2) return named.length ? `Every message is for ${memberName(named[0])}.` : "";
  const handles = named.map(({ handle }) => `@${handle}`);
  const last = handles.pop();
  return `Write @everyone to ask ${named.length === 2 ? "both" : "all"}, or ${handles.join(", ")} or ${last} to ask one.`;
}

// The feed draws its own rows and has no place for the line, so it is put beside them, as the heading of the rooms is in the
// chat list. Preact leaves elements alone that it did not make. `view` is the element that the view of a room is drawn in.
export function followFirstLine(view) {
  const node = document.createElement("p");
  node.className = "first-line";
  function place() {
    const { "ui.first-line": rooms, rooms: snapshots, activeId } = getState();
    if (!rooms[activeId]) return node.remove();
    // The store is a moment ahead of the page: the feed can still be the one of the room before.
    const drawn = view.contains(document.getElementById(`message-${encodeURIComponent(activeId)}`));
    const feed = drawn ? view.querySelector(".room > .feed") : null;
    if (feed?.querySelector(".message")) {
      slice.update(({ [activeId]: _, ...rest }) => rest);
      return node.remove();
    }
    const words = firstLine(roster(snapshots?.[activeId]));
    if (!feed || !words) return node.remove();
    if (node.textContent !== words) node.textContent = words;
    if (node.parentNode !== feed) feed.prepend(node);
    return undefined;
  }
  new MutationObserver(place).observe(view, { childList: true, subtree: true });
  subscribe(place);
}
