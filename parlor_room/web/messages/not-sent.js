// The small menu at a message that was not sent: the reason, and what the person can do now. It has the look and the keys of
// the menu of a face (room-feed/member-menu.js): a modal dialog, so the browser keeps the focus in it, closes it on Escape
// and gives the focus back to the button that had it.
//
// A dialog that leaves the document for a moment is not modal any more, and a refresh of the list moves its rows. So the
// dialog never stands in a row: it has a place of its own beside the list.
import { getState } from "../core/store.js";
import { anchorDialog } from "../lib/anchored-dialog.js";
import { html, render, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const FAILED = "This did not work. Try again.";

// The place of the dialog: still inside the view, whose styles and sizes it takes, and outside of the list of messages.
function addHost(opener) {
  const host = document.createElement("div");
  host.style.display = "contents";
  (opener.closest(".room") ?? opener.closest(".conversation") ?? document.body).append(host);
  return host;
}

function removeHost(host) {
  render(null, host);
  host.remove();
}

// `opener` is the button that was pressed; it has the focus when the menu opens. Each of `entries` is { words, act, then }:
// `act` does the work, and a line that it answers with, or that its promise gives, is a refusal and stays in the menu. Without
// one the menu closes, and `then` runs after that, when the page can take the focus again.
// A row can draw this component: the row says how long the menu lives, and the dialog still stands outside of the list.
export function NotSentMenu(props) {
  const host = useRef(null);
  useLayoutEffect(() => {
    host.current = addHost(props.opener);
    return () => removeHost(host.current);
  }, []);
  useLayoutEffect(() => { render(html`<${MenuDialog} ...${props} />`, host.current); });
  return null;
}

function MenuDialog({reason, entries, opener, onClose, title = "Not sent" }) {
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

  // The entry under a moving mouse takes the focus, so the mouse and the keys have one highlight. A touch only presses.
  function point(event) {
    if (event.pointerType === "mouse") event.currentTarget.focus({ preventScroll: true });
  }

  return html`
    <dialog class="member-menu desktop-panel" ref=${dialog} aria-label=${title} aria-describedby="not-sent-reason"
      onClose=${onClose} onKeyDown=${press}>
      <div class="menu-body">
        <div class="menu-why"><strong>${title}</strong><span id="not-sent-reason">${reason}</span></div>
        ${entries.length > 0 && html`<div class="menu-items" role="menu" aria-label=${title}>
          ${entries.map(entry => html`<button type="button" class="quiet" role="menuitem" key=${entry.words}
            onPointerMove=${point} onClick=${() => run(entry)}>${entry.words}</button>`)}
        </div>`}
        <p class="menu-note" role="status">${note}</p>
      </div>
    </dialog>
  `;
}

// The chat and room lists can move a row while its options are open, or draw it anew with another button. The menu then
// belongs to the new button. It closes when the message is gone, or when it says something else now.
export function openNotSentMenu(opener, reason, entries, title) {
  opener.focus({ preventScroll: true });
  const host = addHost(opener);
  const { messageId } = opener.closest(".message").dataset;
  const words = opener.textContent;
  // The IDs of the messages on their way are counted in each chat, so another chat can have the same one.
  const chat = getState().activeId;

  function currentOpener() {
    if (getState().activeId !== chat) return null;
    if (opener.isConnected) return opener;
    const button = document.querySelector(`.message[data-message-id="${CSS.escape(messageId)}"] .receipt .again`);
    return button?.textContent === words ? button : null;
  }
  function close() {
    observer.disconnect();
    removeHost(host);
  }
  function closed() {
    const button = currentOpener();
    close();
    // The browser gives the focus back only to the button that had it, and that one can be gone. An entry of the menu can
    // have set the focus somewhere else already.
    if (document.activeElement === document.body) button?.focus({ preventScroll: true });
  }
  function draw() {
    render(html`<${MenuDialog} reason=${reason} title=${title} entries=${entries} opener=${opener} onClose=${closed} />`, host);
  }
  const observer = new MutationObserver(() => {
    const button = currentOpener();
    if (!button) return close();
    if (button === opener) return;
    opener = button;
    draw();
  });
  observer.observe(document.body, { childList: true, subtree: true });
  draw();
}
