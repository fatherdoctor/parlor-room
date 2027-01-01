// The small menu at a message that was not sent: the reason, and what the person can do now. It knows nothing of rooms. It has
// the look and the keys of the menu of a face (room-feed/member-menu.js): a modal dialog, so the browser keeps the focus in it,
// closes it on Escape and gives the focus back to the button that had it.
import { getState, subscribe } from "../core/store.js";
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

  // The focus is the one highlight, so it follows the mouse. A touch moves nothing.
  function point({ pointerType, target }) {
    if (pointerType === "mouse") target.closest("[role=menuitem]")?.focus({ preventScroll: true });
  }

  return html`
    <dialog class="member-menu desktop-panel" ref=${dialog} aria-label=${title} aria-describedby="not-sent-reason"
      onClose=${onClose} onKeyDown=${press}>
      <div class="menu-body">
        <div class="menu-why"><strong>${title}</strong><span id="not-sent-reason">${reason}</span></div>
        ${entries.length > 0 && html`<div class="menu-items" role="menu" aria-label=${title} onPointerMove=${point}>
          ${entries.map(entry => html`<button type="button" class="quiet" role="menuitem" key=${entry.words}
            onClick=${() => run(entry)}>${entry.words}</button>`)}
        </div>`}
        <p class="menu-note" role="status">${note}</p>
      </div>
    </dialog>
  `;
}

let closeOpen = null;

// The chat and room lists can replace rows while options are open, so the dialog stands outside the list of messages.
// It stays modal across refreshes, re-anchors if its row is rebuilt, closes when the message or chat is gone, and
// returns focus to the live button when closed without another action taking focus.
export function openNotSentMenu(opener, reason, entries, title) {
  closeOpen?.();
  opener.focus({ preventScroll: true });
  const row = opener.closest(".message");
  const list = row?.closest("#events, .feed") ?? row?.parentElement ?? null;
  const messageId = row?.dataset.messageId ?? null;
  const mount = opener.closest(".room") ?? opener.closest(".conversation") ?? document.body;
  const host = document.createElement("div");
  host.style.display = "contents";
  mount.append(host);

  let currentOpener = opener;
  let closed = false;
  const chat = getState().activeId;

  function findOpener() {
    if (currentOpener.isConnected) return currentOpener;
    if (!list?.isConnected || !messageId) return null;
    for (const item of list.querySelectorAll(".message[data-message-id]")) {
      if (item.dataset.messageId === messageId) return item.querySelector(".receipt .again");
    }
    return null;
  }

  function draw() {
    render(html`<${NotSentMenu} reason=${reason} title=${title} entries=${entries} opener=${currentOpener}
      onClose=${() => close(true)} />`, host);
  }

  function close(restoreFocus = false) {
    if (closed) return;
    closed = true;
    if (closeOpen === close) closeOpen = null;
    observer.disconnect();
    stop();
    const focused = document.activeElement;
    const lostFocus = !focused || focused === document.body || !focused.isConnected || host.contains(focused);
    render(null, host);
    host.remove();
    if (restoreFocus && lostFocus) findOpener()?.focus({ preventScroll: true });
  }

  const observer = new MutationObserver(() => {
    const live = findOpener();
    if (!live) return close();
    if (live !== currentOpener) {
      currentOpener = live;
      draw();
    }
  });
  const stop = subscribe(state => {
    if (state.activeId !== chat) close();
  });
  closeOpen = close;
  observer.observe(document.body, { childList: true, subtree: true });
  draw();
}
