// The room's Mute dialog, its banner and Active mutes. A stub: it holds the slots and draws nothing.
import { provide } from "../core/slots.js";

function MuteBanner() {
  return null;
}

function MuteMenu() {
  return null;
}

function ActiveMutes() {
  return null;
}

export function init() {
  provide("banner", { id: "room-mute", order: 10, component: MuteBanner });
  provide("menu:room", { id: "room-mute", order: 20, component: MuteMenu });
  provide("settings", { id: "room-mute", order: 20, component: ActiveMutes });
}
