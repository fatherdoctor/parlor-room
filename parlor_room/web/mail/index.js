// The mail that a person may read: its entry in the chat lists, and its view in place of the chat.
import { provide } from "../core/slots.js";
import { html, render } from "../vendor/preact-htm.js";
import { MailMenuItem, MailView } from "./view.js";

export function init() {
  // Onboarding inserts Add another agent immediately after the chats.
  for (const id of ["quick-links", "mobile-quick-links"]) {
    const links = document.getElementById(id);
    if (!links) continue;
    const host = document.createElement("div");
    host.className = "mail-entry";
    links.before(host);
    render(html`<${MailMenuItem} />`, host);
  }
  provide("view:mail", { id: "mail", component: MailView });
}
