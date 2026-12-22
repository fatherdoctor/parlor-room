// A direct room: a one-on-one chat with one member (room design, section 9.3). It is the same view as a group room,
// with the member's label as its title and no mention picker.
import { roster } from "./members.js";

// The `room` key of the snapshot decides. Before the first snapshot, the entry of the chat list does.
export function isDirect(entry, snapshot) {
  return (snapshot?.room?.form ?? entry?.form) === "direct";
}

// The title of a room. The page learns the member of a direct room from the snapshot.
export function roomLabel(entry, snapshot) {
  // The name that the person gave the row (sessions/names.js).
  if (entry.given?.name) return entry.given.name;
  const label = isDirect(entry, snapshot) ? roster(snapshot)[0]?.label : null;
  return typeof label === "string" && label.trim() ? label : snapshot?.room?.label ?? entry.label;
}
