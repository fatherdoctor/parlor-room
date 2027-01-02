// The one menu of a face: the same in the head, in the list of the members and at a message. It is a modal dialog, so the
// browser keeps the focus in it, closes it on Escape and gives the focus back to the button that opened it. The room draws
// it beside the feed and never in a row (index.js), so a refresh of the messages does not move it.
import { PHONE } from "../lib/phone.js";
import { request } from "../core/api.js";
import { anchorDialog } from "../lib/anchored-dialog.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { SiteName } from "./external.js";
import { Face, formalName, memberName, providerWords, stateWords } from "./members.js";
import { loadRenameStyle } from "./rename.js";

const NUDGED = {
  sent: "Asked to look.", busy: "Busy. It gets the message when it is done.", nothing: "It has read everything.",
  later: "Asked a moment ago. Try again soon.",
};
// What the endpoint of the agent said afterwards: the answer of a nudge comes before anybody asked it.
const REFUSED = {
  off: "Its wakes are switched off.", unavailable: "It cannot be woken now. Look at its chat.",
  unknown: "It cannot be woken now. Look at its chat.",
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

// What says that a member belongs to the other site where no mark stands: the words for a title and a screen reader.
// `site` is the label of that site, or null for a local member. The mark itself is SiteMark of external.js.
export const siteWords = site => site ? `, External, ${site}` : "";

export const isSheet = () => matchMedia(PHONE).matches;

// `opener` is the face or name that was pressed, and `offers` has the words of the entries that work here.
// `openChat` is null for a member without a chat in the list, `listName` is the name of the same agent in the chat list, and
// `rename` is null when the server cannot rename. With no entry left, the menu only says who the member is. The formal
// name stands in the menu whenever it differs from the chat name, also for a member the list has not named yet.
// `refused` is the word of its endpoint when it could not wake the member. `site` is the label of the other site for a
// member that belongs to it, and null for a local one.
export function MemberMenu({ roomId, member, site, opener, offers, refused: word, openChat, listName, rename, onClose }) {
  const dialog = useRef(null);
  const [sheet, setSheet] = useState(isSheet);
  // While the question stands, the side of its Remove: "start" or "end".
  const [asking, setAsking] = useState(null);
  const [note, setNote] = useState("");
  const sent = useRef(false);
  // The press that asked the question: its place and its time.
  const asked = useRef(null);
  const name = memberName(member);
  const formal = listName ?? formalName(member);

  useLayoutEffect(() => {
    dialog.current.showModal();
    if (rename) loadRenameStyle();
    const media = matchMedia(PHONE);
    const update = () => setSheet(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  useLayoutEffect(() => {
    if (!asking && !sheet) return anchorDialog(dialog.current, opener);
    dialog.current.style.removeProperty("left");
    dialog.current.style.removeProperty("top");
  }, [asking, opener, sheet]);
  useLayoutEffect(() => { (dialog.current.querySelector(".cancel") ?? dialog.current.querySelector("button"))?.focus(); }, [asking]);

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
    items.at((items.indexOf(document.activeElement) + step) % items.length)?.focus();
  }

  // The entry under a moving mouse takes the focus, so the mouse and the keys have one highlight. A touch only presses.
  function point(event) {
    if (event.pointerType === "mouse") event.currentTarget.focus({ preventScroll: true });
  }

  // A second press by habit lands where the first one was. So Remove stands on the other half of the menu, and the second
  // press does nothing. The question is lower than the entries, so that press can also land on Cancel or beside the menu.
  function ask(event) {
    const { left, width } = dialog.current.getBoundingClientRect();
    asked.current = { x: event.clientX, y: event.clientY, time: event.timeStamp };
    setAsking(event.clientX > left + width / 2 ? "start" : "end");
    setNote("");
  }
  // Not every browser counts two touches as a double click, so the same place within a second counts too. A key has no
  // count and no place: it always does its work.
  function byHabit(event) {
    if (!asking || !event.detail) return false;
    const { x, y, time } = asked.current;
    return event.detail > 1 || (event.timeStamp - time < 1000 && Math.hypot(event.clientX - x, event.clientY - y) < 16);
  }

  function closeFromBackdrop(event) {
    const node = dialog.current;
    if (event.target !== node || byHabit(event)) return;
    if (sheet) return node.close();
    if (!asking) return; // The shared anchor handles the wide menu's backdrop.
    const { left, top, right, bottom } = node.getBoundingClientRect();
    const { clientX: x, clientY: y } = event;
    if (x < left || x > right || y < top || y > bottom) node.close();
  }

  const cancel = html`<button type="button" key="cancel" class="secondary cancel" onClick=${event => {
    if (byHabit(event)) return;
    setAsking(null);
    setNote("");
  }}>Cancel</button>`;
  const remove = html`<button type="button" key="remove" class="primary"
    onClick=${event => !byHabit(event) && run("remove")}>Remove</button>`;
  const item = (words, onClick) => html`<button type="button" class="quiet" role="menuitem" onPointerMove=${point}
    onClick=${onClick}>${words}</button>`;
  const entries = [
    openChat && item("Open chat", openChat),
    offers.includes("nudge") && item("Nudge", () => run("nudge")),
    offers.includes("mute") && item(member.muted ? "Unmute" : "Mute",
      () => run("mute", { muted: !member.muted }, member.muted ? "Unmuted." : "Muted.")),
    rename && item("Name and icon", () => {
      // The face has the focus again before the next dialog opens, so that dialog gives it back there.
      dialog.current.close();
      rename();
    }),
    offers.includes("remove") && item("Remove from room", ask),
  ].filter(Boolean);
  // A press beside the menu lands on the dialog itself.
  return html`
    <dialog class=${["member-menu", asking && "member-question",
      !sheet && (asking ? "desktop-window desktop-question" : "desktop-panel")].filter(Boolean).join(" ")}
      ref=${dialog} aria-label=${`${name}${siteWords(site)}`} onClose=${onClose} onKeyDown=${press} onClick=${closeFromBackdrop}>
      <div class="menu-body">
        <div class="member" data-color=${member.color}>
          <${Face} member=${member} state />
          <span class="name"><${SiteName} name=${name} site=${site}><span class="visually-hidden">${stateWords(member)}</span></${SiteName}>
            ${formal && formal !== name && html` <small class="list-name" title="The name in the chat list">${formal}</small>`}</span>
          <small>${member.handle && html`<span class="handle">@${member.handle}</span> · `}${providerWords(member)}${site && html` · <bdi class="site-label">${site}</bdi>`}</small>
        </div>
        ${asking ? html`
          <p>Remove ${name} from this room? Its chat goes on.</p>
          <div class=${sheet ? "actions" : "actions desktop-actions"}>
            ${sheet && asking === "start" ? [remove, cancel] : [cancel, remove]}
          </div>` : entries.length > 0 && html`<div class="menu-items" role="menu" aria-label=${name}>${entries}</div>`}
        <p class="menu-note" role="status">${note === NUDGED.sent && REFUSED[word] || note}</p>
      </div>
    </dialog>
  `;
}
