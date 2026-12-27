// The bubble of a message, the one part that a room and a one-on-one chat draw their messages with. A room puts a face
// before it and a line with the sender into it; a chat with one agent has neither. bubble.css has the layout and a look
// has the ground, the corners and the text, once for both.
import { html, useLayoutEffect, useRef } from "../vendor/preact-htm.js";

// `role` is "operator" for the person and "agent" for an agent. `face` stands before the body and `after` behind it.
// `head` is the first line in the body, and `foot` stands below the text. Everything else in `states` becomes an attribute.
export function Bubble({ id, kind = "message", role, name = "", face, head, foot, after, children, ...states }) {
  return html`
    <article class=${`message ${name}`.trim()} data-kind=${kind} data-role=${role} data-message-id=${id} ...${states}>
      ${face}
      <div class="body">${head}${children}${foot}</div>
      ${after}
    </article>
  `;
}

// --- The time in the last line ---

const GAP = 12; // between the text and the time

// The place of the last letter of the text, or null when the text ends with something else than a line of words.
function endOfText(copy) {
  const walker = document.createTreeWalker(copy, NodeFilter.SHOW_TEXT);
  let last = null;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) if (node.data.trim()) last = node;
  if (!last || last.parentElement.closest("pre, table")) return null;
  const range = document.createRange();
  range.selectNodeContents(last);
  return [...range.getClientRects()].at(-1) ?? null;
}

// The time takes the end of the last line where that line has room for it. Else it costs no line either: it waits for a
// tap (bubble.css). All places are read before the first one is written, so a long list is laid out once.
function placeStamps(bodies) {
  const places = bodies.map(body => {
    const stamp = body.querySelector(".stamp"), copy = body.querySelector(".copy");
    if (!stamp || !copy) return null;
    // The box of a file stands below the text, so the last line is not the end of the bubble.
    const end = body.querySelector(".file-box") ? null : endOfText(copy), words = document.createRange();
    words.selectNodeContents(stamp);
    const start = stamp.getBoundingClientRect().right - words.getBoundingClientRect().width;
    return [stamp, end && end.right + GAP <= start ? "line" : "tap"];
  });
  for (const place of places) if (place && place[0].dataset.place !== place[1]) place[0].dataset.place = place[1];
}

// A row is drawn before it is in the page, and a page gets another width or text size. The observer reports both.
let watcher = null;

export function Stamp({ time, duration }) {
  const node = useRef(null);
  useLayoutEffect(() => {
    if (!globalThis.ResizeObserver) return;
    watcher ??= new ResizeObserver(entries => placeStamps(entries.map(entry => entry.target)));
    const body = node.current.closest(".body");
    // Again after each draw: a last line can grow while the bubble keeps its size.
    watcher.unobserve(body);
    watcher.observe(body);
  });
  return html`<span class="stamp" ref=${node}>${duration && html`<span title=${`Worked for ${duration}`}><span
    class="visually-hidden">Worked for </span>${duration}</span>`}${duration && time && " · "}${time}</span>`;
}
