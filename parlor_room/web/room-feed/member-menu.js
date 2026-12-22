// The one menu of a face: the same in the head, in the list of the members and at a message. It is a modal dialog, so the
// browser keeps the focus in it, closes it on Escape and gives the focus back to the button that opened it.
import { request } from "../core/api.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Face, memberName, providerWords, stateWords } from "./members.js";

const NUDGED = {
  sent: "Nudged.", busy: "Busy. It gets the message when it is done.", nothing: "It has read everything.",
  later: "Nudged a moment ago. Try again soon.",
};
const FAILED = "This did not work. Try again.";

// Sends one change of a member. The answer is { answer }, or { note } with the reason in words.
export async function changeMember(action, roomId, memberId, extra) {
  try {
    return { answer: await request(`/api/room/${action}`, { room: roomId, member: memberId, ...extra }) };
  } catch (error) {
    if (error.status === 404) return { note: "Not available yet." };
    return { note: action === "nudge" && error.status === 409 ? "Muted: it gets no nudge." : FAILED };
  }
}

// Below the face, or above it near the end of the page, and never beyond an edge.
function place(node, at) {
  const { width, height } = node.getBoundingClientRect();
  const { clientWidth, clientHeight } = document.documentElement;
  const below = at.bottom + 4;
  node.style.left = `${Math.max(8, Math.min(at.left, clientWidth - width - 8))}px`;
  node.style.top = `${Math.max(8, below + height > clientHeight - 8 ? at.top - height - 4 : below)}px`;
}

// `at` is the box of the face or name that was pressed. `openChat` is null for a member without a chat in the list.
export function MemberMenu({ roomId, member, at, direct, openChat, onClose }) {
  const dialog = useRef(null);
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const sent = useRef(false);
  const name = memberName(member);

  useLayoutEffect(() => { dialog.current.showModal(); }, []);
  useLayoutEffect(() => { place(dialog.current, at); });
  useLayoutEffect(() => { dialog.current.querySelector("button").focus(); }, [asking]);

  async function run(action, extra, words) {
    if (sent.current) return;
    sent.current = true;
    setNote("");
    const { answer, note: refused } = await changeMember(action, roomId, member.id, extra);
    sent.current = false;
    if (action === "remove" && !refused) return dialog.current?.close();
    setNote(refused ?? words ?? NUDGED[answer?.state] ?? FAILED);
  }

  function press(event) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step || asking) return;
    event.preventDefault();
    const items = [...dialog.current.querySelectorAll("[role=menuitem]")];
    items.at((items.indexOf(document.activeElement) + step) % items.length).focus();
  }

  const item = (words, onClick) => html`<button type="button" class="quiet" role="menuitem" onClick=${onClick}>${words}</button>`;
  // A press beside the menu lands on the dialog itself.
  return html`
    <dialog class="member-menu" ref=${dialog} aria-label=${name} onClose=${onClose} onKeyDown=${press}
      onClick=${event => event.target === dialog.current && dialog.current.close()}>
      <div class="menu-body">
        <div class="member" data-color=${member.color}>
          <${Face} member=${member} state />
          <span class="name">${name}<span class="visually-hidden">${stateWords(member)}</span></span>
          <small>${member.handle && html`<span class="handle">@${member.handle}</span> · `}${providerWords(member)}</small>
        </div>
        ${asking ? html`
          <p>Remove ${name} from this room? Its session goes on.</p>
          <div class="actions">
            <button type="button" class="secondary" onClick=${() => { setAsking(false); setNote(""); }}>Cancel</button>
            <button type="button" class="primary" onClick=${() => run("remove")}>Remove</button>
          </div>` : html`
          <div class="menu-items" role="menu" aria-label=${name}>
            ${openChat && item("Open session", openChat)}
            ${item("Nudge", () => run("nudge"))}
            ${item(member.muted ? "Unmute" : "Mute", () => run("mute", { muted: !member.muted }, member.muted ? "Unmuted." : "Muted."))}
            ${!direct && item("Remove from room", () => { setAsking(true); setNote(""); })}
          </div>`}
        <p class="menu-note" role="status">${note}</p>
      </div>
    </dialog>
  `;
}
