// The chat list. app.js gives it the first answer of /api/sessions, so `init` only fills the slots of a
// session's row and of the header menu.
import { provide } from "../core/slots.js";
import { SessionRow } from "./chat-list.js";
import { LinksSetting } from "./links.js";
import { NameEntry } from "./names.js";
import "./ui-sessions.js";

export function init() {
  provide("settings", { id: "quick-links", order: 25, needs: "administer", component: LinksSetting });
  provide("list-row:session", { id: "sessions", order: 10, component: SessionRow });
  provide("menu:session", { id: "names", order: 3, component: NameEntry });
  provide("menu:room", { id: "names", order: 3, component: NameEntry });
}
