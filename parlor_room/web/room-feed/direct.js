// A direct room: a one-on-one chat with one member (room design, section 9.3). It is the same view as a group room,
// with the member's label as its title, no mention picker and no Ask everyone.
import { html } from "../vendor/preact-htm.js";
import { memberName, providerWords, roster } from "./members.js";

// The `room` key of the snapshot decides. Before the first snapshot, the entry of the chat list does.
export function isDirect(entry, snapshot) {
  return (snapshot?.room?.form ?? entry?.form) === "direct";
}

// The title of a room. The page learns the member of a direct room from the snapshot.
export function roomLabel(entry, snapshot) {
  const label = isDirect(entry, snapshot) ? roster(snapshot)[0]?.label : null;
  return typeof label === "string" && label.trim() ? label : snapshot?.room?.label ?? entry.label;
}

// Keeps entries of the menu below the text (menu.js) out of a direct room. The view sets `direct` in their context.
export function groupOnly(entries) {
  entries.forEach((entry, index) => {
    entries[index] = {
      ...entry, available: context => context.direct !== true && (entry.available?.(context) ?? true),
    };
  });
}

// DirectRoom({ member }), in the head of the view: who the one member is, and that no handle is needed.
export function DirectRoom({ member }) {
  if (!member) return null;
  return html`<p class="direct-line">
    <span class="provider">${providerWords(member)}</span>, ${member.kind === "runner" ? "per-turn runner" : "live session"}.
    ${" "}Every message is for ${memberName(member)}: no @ is needed.
  </p>`;
}
