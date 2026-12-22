// The one menu button in the row below the text. It shows the entries that image.js and turn.js export, and is not in
// the page while there is none.
//
// An entry is { id, label, order, run(context), available(context) }; `available` is optional. The context is
//   roomId, snapshot, draft      the room, its last snapshot and the text in the field
//   writeDraft(change)           change the text: a new one, or a function of the current one
//   field(), focus()             the text field, and a call that puts the focus there
//   changed()                    the draft is another message now, so its next send gets a new `client_msg_id`
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { entries as imageEntries } from "./image.js";
import { entries as turnEntries } from "./turn.js";

export function EntryMenu({ context }) {
  const [open, setOpen] = useState(false);
  const root = useRef(null);
  const shown = [...imageEntries, ...turnEntries]
    .filter(entry => entry.available?.(context) ?? true)
    .sort((a, b) => (a.order ?? 0) - (b.order ?? 0));

  useLayoutEffect(() => {
    if (open) root.current?.querySelector("[role=menuitem]")?.focus();
  }, [open]);
  useEffect(() => {
    if (!open) return undefined;
    const outside = event => {
      if (!root.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  if (!shown.length) return null;

  // Escape is marked as handled: the shell closes the chat list on an Escape that nobody took.
  function press(event) {
    if (!open) return;
    const items = [...root.current.querySelectorAll("[role=menuitem]")];
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (event.key === "Escape") {
      event.preventDefault();
      setOpen(false);
      context.focus();
    } else if (step) {
      event.preventDefault();
      items.at((items.indexOf(document.activeElement) + step) % items.length)?.focus();
    }
  }

  function choose(entry) {
    setOpen(false);
    context.focus();
    entry.run(context);
  }

  return html`
    <div class="entry-anchor" ref=${root} onKeyDown=${press}>
      <button type="button" class="icon-button" title="Add to the message" aria-label="Add to the message"
        aria-haspopup="menu" aria-expanded=${String(open)} onClick=${() => setOpen(!open)}>
        <span aria-hidden="true">+</span>
      </button>
      ${open && html`<div class="entry-menu" role="menu" aria-label="Add to the message">
        ${shown.map(entry => html`<button type="button" class="quiet" role="menuitem" key=${entry.id}
          onClick=${() => choose(entry)}>${entry.label}</button>`)}
      </div>`}
    </div>
  `;
}
