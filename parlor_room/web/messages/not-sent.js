// The small menu at a message that was not sent: the reason, and what the person can do now. It knows nothing of rooms. It has
// the look and the keys of the menu of a face (room-feed/member-menu.js): a modal dialog, so the browser keeps the focus in it,
// closes it on Escape and gives the focus back to the button that had it.
import { anchorDialog } from "../lib/anchored-dialog.js";
import { html, render, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const FAILED = "This did not work. Try again.";

// `opener` is the button that was pressed; it has the focus when the menu opens. Each of `entries` is { words, act, then }:
// `act` does the work, and a line that it answers with, or that its promise gives, is a refusal and stays in the menu. Without
// one the menu closes, and `then` runs after that, when the page can take the focus again.
export function NotSentMenu({ reason, entries, opener, onClose, title = "Not sent" }) {
  const dialog = useRef(null);
  const busy = useRef(false);
  const [note, setNote] = useState("");

  useLayoutEffect(() => {
    dialog.current.showModal();
    dialog.current.querySelector("[role=menuitem]")?.focus();
  }, []);
  useLayoutEffect(() => anchorDialog(dialog.current, opener, { phoneBackdrop: true }), [opener]);

  // One act at a time, so a double press does its work once.
  async function run({ act, then }) {
    if (busy.current) return;
    busy.current = true;
    setNote("");
    let refusal;
    try {
      refusal = await act();
    } catch {
      refusal = FAILED;
    }
    busy.current = false;
    if (refusal) return setNote(refusal);
    if (dialog.current?.open) dialog.current.close();
    then?.();
  }

  function press(event) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const items = [...dialog.current.querySelectorAll("[role=menuitem]")];
    items.at((items.indexOf(document.activeElement) + step) % items.length)?.focus();
  }

  return html`
    <dialog class="member-menu desktop-panel" ref=${dialog} aria-label=${title} aria-describedby="not-sent-reason"
      onClose=${onClose} onKeyDown=${press}>
      <div class="menu-body">
        <div class="menu-why"><strong>${title}</strong><span id="not-sent-reason">${reason}</span></div>
        ${entries.length > 0 && html`<div class="menu-items" role="menu" aria-label=${title}>
          ${entries.map(entry => html`<button type="button" class="quiet" role="menuitem" key=${entry.words}
            onClick=${() => run(entry)}>${entry.words}</button>`)}
        </div>`}
        <p class="menu-note" role="status">${note}</p>
      </div>
    </dialog>
  `;
}

// The chat and room lists can replace a row while its options are open.
export function openNotSentMenu(opener, reason, entries, title) {
  opener.focus({ preventScroll: true });
  const row = opener.closest(".message");
  const host = document.createElement("div");
  host.style.display = "contents";
  row.append(host);
  const observer = new MutationObserver(() => {
    if (!opener.isConnected) close();
  });
  function close() {
    observer.disconnect();
    render(null, host);
    host.remove();
  }
  observer.observe(document.body, { childList: true, subtree: true });
  render(html`<${NotSentMenu} reason=${reason} title=${title} entries=${entries} opener=${opener} onClose=${close} />`, host);
}
