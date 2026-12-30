// The mark on a message of the person, in a room and in a one-on-one chat, and what every button of a message needs.
import { html } from "../vendor/preact-htm.js";

// A press on a button keeps the text selection and the focus where they are.
export function keepFocus(event) {
  event.preventDefault();
}

// The conversation cancels the click that ends a swipe (ui-messages.js), so a button must not act on it.
export function onPress(act) {
  return event => {
    if (!event.defaultPrevented) act(event.currentTarget);
  };
}

const RECEIPT_WORDS = { sent: "Sent", delivered: "Received", unsent: "Not sent", unsure: "Not sure" };

export const isMarked = delivery => delivery !== null && Object.hasOwn(RECEIPT_WORDS, delivery);

// The mark on the lower edge of the bubble, in a room too. messages.css draws the sign, so the text holds only the word. A
// message that did not arrive has a line below the bubble instead, and a press on it calls `again`. A line without `again` only
// says something, such as that the message waits in a queue. `more` is the underlined end of a line whose press opens a menu.
// With `sign` false only the word is there, for a screen reader.
export function Receipt({ delivery, line, again, more, sign = true }) {
  const word = RECEIPT_WORDS[delivery];
  return html`<span class="receipt" data-word=${word}>${sign && html`<span class="sign" aria-hidden="true"></span>`}${line && !again
    ? html`<span class="word visually-hidden">${word}. </span><span class="says" role="status">${line}</span>` : line
    ? html`<button type="button" class="again" aria-haspopup=${more ? "menu" : undefined} onMouseDown=${keepFocus}
      onClick=${onPress(again)}>${line}${more && html` <span class="more">${more}</span>`}</button>`
    : html`<span class="word visually-hidden">${word}</span>`}</span>`;
}
