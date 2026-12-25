// The mail that a person may read: its entry in the three-dot menu, and its view in place of the chat.
import { provide } from "../core/slots.js";
import { MailMenuItem, MailView } from "./view.js";

export function init() {
  provide("menu:all", { id: "mail", order: 50, needs: "read", component: MailMenuItem });
  provide("view:mail", { id: "mail", component: MailView });
}
