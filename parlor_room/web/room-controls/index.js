// The room's Reply controls, Participants and menu sections. A stub: it holds the slots and draws nothing.
import { provide } from "../core/slots.js";

function RoomMenu() {
  return null;
}

function RoomSettings() {
  return null;
}

export function init() {
  provide("menu:room", { id: "room-controls", order: 10, component: RoomMenu });
  provide("settings", { id: "room-controls", order: 10, component: RoomSettings });
}
