// One message as a Preact component. A session and a room draw their messages with it (docs/architecture.md, section 5.4).
import { renderMarkdown } from "../lib/markdown.js";
import { html, render, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { elapsedLabel, rowClock, rowDate } from "./transcript-view.js";
import { copyReply, playMessage } from "./ui-actions.js";

// The time of an item, or null when it has none that can be shown.
export function rowTime(item) {
  if (!Number.isSafeInteger(item.timestamp) || item.timestamp <= 0) return null;
  const date = new Date(item.timestamp * 1000);
  if (!Number.isFinite(date.getTime())) return null;
  const title = (item.time_source === "turn_start" ? "Turn started " : "") + rowDate.format(date);
  return html`<time class="row-time" dateTime=${date.toISOString()} title=${title}>${rowClock.format(date)}</time>`;
}

// A press on a button keeps the text selection and the focus where they are.
function keepFocus(event) {
  event.preventDefault();
}

// The conversation cancels the click that ends a swipe (ui-messages.js), so a button must not act on it.
function onPress(act) {
  return event => {
    if (!event.defaultPrevented) act(event.currentTarget);
  };
}

function addCodeBar(pre) {
  const copy = button => {
    const code = button.closest("pre")?.querySelector("code");
    if (code) copyReply(button, code.textContent, code);
  };
  const bar = document.createElement("div");
  bar.className = "code-bar";
  render(html`<button type="button" class="code-copy" aria-label="Copy code"
    onMouseDown=${keepFocus} onClick=${onPress(copy)}>Copy</button>`, bar);
  pre.prepend(bar);
}

// lib/markdown.js builds DOM nodes, so Preact owns only the box around them. They are replaced only when the text
// changes: another redraw of the row leaves a selection in the text alone.
export function Markdown({ text, literal = false, codeBars = false }) {
  const box = useRef(null);
  useLayoutEffect(() => {
    box.current.replaceChildren(...renderMarkdown(text, { literal }).childNodes);
    if (codeBars) for (const pre of box.current.querySelectorAll("pre")) addCodeBar(pre);
  }, [text, literal, codeBars]);
  return html`<div class="copy markdown" ref=${box}></div>`;
}

function PlayButton() {
  const [label, setLabel] = useState("Play");
  // Playback writes the label of the button it was given. Through this object the write becomes state, so a redraw
  // of the row while it is read aloud keeps "Stop".
  const control = useRef({ set textContent(text) { setLabel(text); } }).current;
  const play = button => playMessage(control, button.closest(".message").querySelector(".copy").innerText);
  return html`<button type="button" class="message-play" onClick=${onPress(play)}>${label}</button>`;
}

const RECEIPT_WORDS = { sent: "Sent", delivered: "Received", unconfirmed: "Not confirmed" };

// The mark on the lower edge of the bubble. messages.css draws the sign, so the text holds only the word. Only "Not
// confirmed" is also shown as a word, below the bubble, because the user has to act on it.
function Receipt({ delivery }) {
  const word = RECEIPT_WORDS[delivery];
  return html`<span class="receipt" data-word=${word}><span class="sign" aria-hidden="true"></span><span
    class=${delivery === "unconfirmed" ? "word" : "word visually-hidden"}>${word}</span></span>`;
}

// `item` has the keys of an Event of snapshot.py: `id`, `kind`, `role`, `text` and `timestamp`. A message that the user
// sent in this page also has `delivery` (ui-messages.js). `sender` is shown above the first line and `chip` under the
// text. Each is text or a Preact node; a session gives neither.
export function MessageRow({ item, sender, chip }) {
  const text = typeof item.text === "string" ? item.text : "";
  const role = item.role === "user" || item.role === "assistant" ? item.role : "system";
  const delivery = role === "user" ? item.delivery ?? (item.sent === true ? "sent" : null) : null;
  const sent = delivery === "sent";
  const marked = delivery !== null && Object.hasOwn(RECEIPT_WORDS, delivery);
  const stamp = rowTime(item);
  const body = role === "system" ? html`<p class="copy system-copy">${text}</p>`
    : html`<${Markdown} text=${text} codeBars=${role === "assistant"} />`;
  const duration = role === "assistant" && Number.isFinite(item.duration_seconds)
    && item.duration_seconds >= 0 && item.duration_seconds <= Number.MAX_SAFE_INTEGER
    ? `Worked for ${elapsedLabel(Math.floor(item.duration_seconds))}` : null;
  return html`
    <article class=${`message ${role}${sent ? " sent" : ""}`} data-sent=${sent ? "true" : undefined}
      data-message-id=${item.id != null ? String(item.id) : undefined} data-raw-text=${text}>
      ${sender != null && html`<div class="message-sender">${sender}</div>`}
      ${(stamp || duration) && html`
        <p class="row-meta">
          ${stamp}
          ${duration && html`<span>${duration}</span>`}
        </p>
      `}
      ${marked ? html`<div class="marked">${body}<${Receipt} delivery=${delivery} /></div>` : body}
      ${role !== "system" && text !== "" && html`
        <div class="message-actions" onMouseDown=${keepFocus}>
          <button type="button" class="message-copy" onClick=${onPress(button => copyReply(button, text))}>Copy</button>
          <${PlayButton} />
        </div>
      `}
      ${chip != null && html`<div class="message-chip">${chip}</div>`}
    </article>
  `;
}
