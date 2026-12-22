// The conversation of a session: its rows, the working row, and the reply and code actions. `init` wires the gestures;
// the buttons of a row work by themselves, so a room can use MessageRow (row.js) with no setup.
import { initReplyActions } from "./ui-messages.js";

export function init() {
  initReplyActions();
}
