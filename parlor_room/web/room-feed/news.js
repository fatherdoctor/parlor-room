// What is new in a chat, at its row in the list: the number of the lines for the person, or else a dot for other talk.
// The looks reach both by their class.
import { html } from "../vendor/preact-htm.js";

export function News({ forYou, other }) {
  if (forYou > 0) {
    const words = `${forYou > 99 ? "More than 99" : forYou} unread ${forYou === 1 ? "message" : "messages"} for you`;
    return html`<span class="unread" data-new="true"><span class="visually-hidden">${words}</span><span
      aria-hidden="true">${forYou > 99 ? "99+" : forYou}</span></span>`;
  }
  return other ? html`<span class="new-notes"><span class="visually-hidden">new messages</span></span>` : null;
}
