// The shared room's view, its row in the chat list and the mention picker. A stub: it holds the slots and draws nothing.
import { provide } from "../core/slots.js";

function RoomView() {
  return null;
}

function RoomRow() {
  return null;
}

function MentionPicker() {
  return null;
}

export function init() {
  provide("view:room", { id: "room-feed", order: 10, component: RoomView });
  provide("list-row:room", { id: "room-feed", order: 10, component: RoomRow });
  provide("composer-extra:room", { id: "room-feed", order: 10, component: MentionPicker });
}
