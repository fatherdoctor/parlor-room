// The chat list. app.js gives it the first answer of /api/sessions, so `init` only fills the slot of a session's row.
import { provide } from "../core/slots.js";
import { SessionRow } from "./chat-list.js";
import "./ui-sessions.js";

export function init() {
  provide("list-row:session", { id: "sessions", order: 10, component: SessionRow });
}
