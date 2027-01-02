// The shared room's view: its head, the feed, the members, and the operator's own post. The markup is the same for every
// look (a folder of its own): this module names no look, no color and no face, only the words a look can read.
import { PHONE } from "../lib/phone.js";
import { ComposerBox, writeDraft } from "../composer/box.js";
import { request } from "../core/api.js";
import { can } from "../core/me.js";
import { provide } from "../core/slots.js";
import { getState, subscribe, useStore } from "../core/store.js";
import { NoAgents, RoomActs, RoomName, useAct } from "../rooms/room-menu.js";
import { savePerson, usePerson } from "../settings/person.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Asks, askWords } from "./asks.js";
import { isDirect, roomLabel } from "./direct.js";
import { SiteName, externalOrigin } from "./external.js";
import { Feed, followSnapshots, isShown, roomUi, setRoomUi } from "./feed.js";
import { DraftImage, openPicker } from "./image.js";
import { MemberMenu, siteWords } from "./member-menu.js";
import { Face, agentsWords, formalName, memberName, peopleWords, pressName, providerWords, stateWords, useMembers, withSleepLine } from "./members.js";
import { MentionPicker } from "./mention-picker.js";
import { cleanText, followPosts, postsOf, restorePosts, sendPost } from "./outbox.js";
import { loadPitchStyle, withRequest } from "./pitch.js";
import { RenameDialog, loadRenameStyle } from "./rename.js";
import { RoomRow, followSummaries, needsMention, roomKind, takesMention } from "./row.js";

// --- The message bar ---

const MAX_MESSAGE = 8000;

const CONNECTIONS = {
  connecting: "Connecting…", disconnected: "Connection lost. Reconnecting…",
  stalled: "No recent updates. Waiting for connection…",
  limited: "Too many windows are open. Close one to reconnect.",
};

// The words of a reason the room gives for taking no messages now. Only a reason the page knows gets words of its own;
// the code of another reason never stands on the page, and null keeps the plain sentence.
const SEND_STOPPED = Object.freeze({
  outside_active_window: "Outside active hours",
  read_only: "It is read only",
});

function blockedReason(snapshot, draft, posts) {
  if (snapshot.connection !== "connected") return CONNECTIONS[snapshot.connection] ?? CONNECTIONS.connecting;
  if (snapshot.policy?.may_send === false) {
    const { send_reason: reason } = snapshot.policy;
    const words = Object.hasOwn(SEND_STOPPED, reason ?? "") ? SEND_STOPPED[reason] : null;
    return `This room takes no messages now${words ? `: ${words}` : ""}.`;
  }
  // The limit is the device's own, so another text does not lift it.
  if (posts.some(post => post.until > Date.now())) return "Too many messages. Wait a moment.";
  if ([...cleanText(draft).trimEnd()].length > MAX_MESSAGE) return `A message has at most ${MAX_MESSAGE} characters.`;
  return "";
}

// Puts "@" where the cursor is, with a space before it when it would else join a word: "a@b" names nobody. The event is
// the one of a key, so the draft and the mention picker see it as typed.
function typeMention(field) {
  if (!field || field.disabled) return;
  const { selectionStart: from, selectionEnd: to, value } = field;
  field.focus();
  field.setRangeText(from > 0 && !/\s/.test(value[from - 1]) ? " @" : "@", from, to, "end");
  field.dispatchEvent(new Event("input", { bubbles: true }));
}

const UNREACHED = { margin: ".3rem var(--room-edge) 0", color: "var(--muted)", textAlign: "center" };
const EMPTY_LINE = { margin: "0" };

// The message bar. It alone reads the draft, so a key in the text draws no message again.
function MessageBar({ roomId, snapshot, members, mention, needed, field }) {
  const draft = useStore(state => state.drafts[roomId] ?? "");
  const posts = useStore(state => postsOf(roomId, state));
  const [, redraw] = useState(0);
  const until = Math.max(0, ...posts.map(post => post.until ?? 0)) || null;
  useEffect(() => {
    if (until === null) return undefined;
    const timer = setTimeout(() => redraw(count => count + 1), Math.max(0, until - Date.now()) + 50);
    return () => clearTimeout(timer);
  }, [until]);
  useLayoutEffect(() => restorePosts(roomId), []);

  // What image.js needs.
  const context = { roomId, draft, field, focus: () => field()?.focus() };
  const reason = blockedReason(snapshot, draft, posts);
  // The box reports a press on a blocked Send too. The reason is then already on the page.
  function submit(text) {
    if (!reason && cleanText(text).trim()) sendPost(roomId, text);
  }
  const speaks = snapshot.connection !== "connected" || draft.trim();
  // Before the first snapshot the place is there already, so that the text keeps its width when the members come.
  const hasAsks = mention && (!Array.isArray(snapshot.members) || members.length > 1);
  // A paused room asks nobody, and a reason of the send goes first. Where no name is needed a text that names nobody
  // asks the whole room, and says the words of "@everyone". Outside the active hours a pause still goes first, and the
  // room wakes nobody now: the line keeps the names it asked and says they are not woken now. It promises no later
  // wake, for the ask can end before the hours open; a text that asks nobody keeps its own words.
  const paused = snapshot.policy?.paused === true;
  const outside = !paused && snapshot.policy?.active === false;
  const asked = paused ? members.map(member => ({ ...member, paused: true })) : members;
  const base = hasAsks && members.length && !reason
    ? askWords(cleanText(draft), asked, !needed, snapshot.persons) : "";
  const words = outside && base.startsWith("Asks ") ? `${base} — not woken now` : base;
  // The press is stopped so that the field keeps its focus and the phone keyboard stays open. In a direct room, and
  // with one agent that every message is for, there is nobody to pick (`takesMention` in row.js).
  const actions = html`
    ${mention && html`<button type="button" class="icon-button at-button" title="Mention a member" aria-label="Mention a member"
      onMouseDown=${event => event.preventDefault()} onClick=${() => typeMention(field())}>@</button>`}
    <button type="button" class="icon-button add-button" title="Add an image" aria-label="Add an image"
      onClick=${() => openPicker(context)}>+</button>
    ${hasAsks && html`<${Asks} words=${words} draft=${draft} field=${field} onPress=${() => typeMention(field())} />`}
    <p class="send-line" role="status">${speaks ? reason : ""}</p>
  `;
  // Only a server that says so: an older one does not have the key.
  const unreached = snapshot.automation?.reachable === false;
  // The place of the image is always there. A part that comes and goes beside the box would take the focus out of it. So the
  // line about the agents stands in that place too, and is there while it is empty: a screen reader then reads its words.
  return html`
    <div class="draft-place">
      <p class="unreached" role="status" style=${unreached ? UNREACHED : EMPTY_LINE}>${unreached
        ? "Agents cannot reach this room now. Your message waits here for them." : ""}</p>
      <${DraftImage} context=${context} />
    </div>
    <${ComposerBox} viewId=${roomId} kind="room" onSubmit=${submit}
      controls=${{ reason, actions, placeholder: "Message" }} />
  `;
}

// In the place of the bar for a person who only reads. room-feed.css keeps its space to the edges of the page and below
// it, so that the row of facts can take the space the room keeps below the box. While the window limit holds this view
// back, it says how to reconnect instead of "View only".
const VIEW_ONLY = { color: "var(--muted)", textAlign: "center" };
const ViewOnly = ({ snapshot }) => {
  const limited = snapshot?.connection === "limited";
  return html`<p class="view-only" role=${limited ? "status" : undefined} style=${VIEW_ONLY}>${limited
    ? CONNECTIONS.limited : "View only"}</p>`;
};

// --- The quiet row of facts ---

// What the room's setting says wakes an agent: the preset of its policy. Only a preset the server gives gets words of its
// own, and each word is what the room does with an ask: a mention opens one, a later mention joins the open one, and a
// paused room asks nobody.
const WAKES = Object.freeze({
  mentions: "wakes on a mention",
  scheduled: "a later mention joins the open ask",
  paused: "wakes nobody",
});
// An ask needs no mention where a message without a name wakes every agent: a direct room, a group of one agent, and
// a group whose owner chose it (`needsMention` in row.js says no).
const WAKES_ANY = Object.freeze({ ...WAKES, mentions: "wakes on every message",
  scheduled: "a later message joins the open ask" });
// The days of a window as words: 0 is Monday. The clock is the one the server accepts: hours 00 to 23, minutes 00 to 59.
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const CLOCK = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/;

// The open hours of a room in one line, such as "Open Mon–Fri 09:00–17:00 Chicago time", or null when the room holds no
// window, or a window it cannot read. The hours are of the room's own zone, so the line names it: the last part of
// "America/Chicago", and UTC as it is. Every day of the week needs no word for the days; a run of days in a row is one span, and a
// single day stands as one day, never as a span from the day to itself.
export function openHours(setting) {
  if (!setting || !Array.isArray(setting.days)) return null;
  const clock = value => typeof value === "string" && CLOCK.test(value) ? value : null;
  const from = clock(setting.start);
  const to = clock(setting.end);
  const days = [...new Set(setting.days)].filter(day => Number.isInteger(day) && day >= 0 && day <= 6)
    .sort((first, next) => first - next);
  const place = typeof setting.zone === "string" ? setting.zone.split("/").pop().replaceAll("_", " ") : "";
  if (!from || !to || !days.length || !place) return null;
  const words = days.map(day => DAYS[day]);
  const inARow = days.every((day, at) => at === 0 || day === days[at - 1] + 1);
  const run = words.length === DAYS.length ? "" : words.length === 1 ? ` ${words[0]}`
    : inARow ? ` ${words[0]}–${words[words.length - 1]}` : ` ${words.join(", ")}`;
  return `Open${run} ${from}–${to} ${place === "UTC" ? place : `${place} time`}`;
}

// The facts under the message box: how many agents are here and what wakes them at the left, the open hours at the
// right. Only what the snapshot already says stands here, so a fact the room does not give is left out, and with no fact
// at all the row has none. The words of each fact say what it is, so none carries a label of its own; its key names its
// icon.
export function roomFacts(snapshot, members, needed = true) {
  const words = needed ? WAKES : WAKES_ANY;
  const wakes = Object.hasOwn(words, snapshot.policy?.preset) ? words[snapshot.policy.preset] : null;
  // An older server says nothing of the roster: then there is no number to give.
  const agents = Array.isArray(snapshot.members) ? agentsWords(members.length) : null;
  const hours = openHours(snapshot.policy?.window);
  return [{ key: "agents", side: "start", word: agents }, { key: "wakes", side: "start", word: wakes },
    { key: "hours", side: "end", word: hours }].filter(fact => fact.word);
}

// The line icon before each fact, drawn on a grid of 16 by 16: a person, a bell and a clock.
const FACT_ICONS = Object.freeze({
  agents: "M5.5 5a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0M3 13.5c0-2.5 2-4 5-4s5 1.5 5 4",
  wakes: "M4 11V7a4 4 0 0 1 8 0v4l1 1H3zM7 14h2",
  hours: "M2.5 8a5.5 5.5 0 1 0 11 0a5.5 5.5 0 1 0-11 0M8 5v3l2 1.5",
});

// The row of facts under the message box; with no fact there is no row to draw. `needed` gives the words of the wake.
function RoomFacts({ snapshot, members, needed }) {
  const facts = roomFacts(snapshot, members, needed);
  if (!facts.length) return null;
  return html`<ul class="room-facts" aria-label="About this room">
    ${facts.map(({ key, side, word }) => html`<li key=${key} data-key=${key} data-side=${side} title=${word}>
      <svg class="fact-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.25"
        stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d=${FACT_ICONS[key]} /></svg>
      <span class="fact-words">${word}</span>
    </li>`)}
  </ul>`;
}

// What a room stands under its feed, in order: the bar of the message for a person who may write, the line of a person
// who only reads, and the quiet row of facts under both. `needed` counts as true when it is not given.
export function roomUnder({ writes, roomId, snapshot, members, mention, needed = true, field }) {
  return [writes
    ? html`<${MessageBar} roomId=${roomId} snapshot=${snapshot} members=${members} mention=${mention} needed=${needed}
      field=${field} />`
    : html`<${ViewOnly} snapshot=${snapshot} />`, html`<${RoomFacts} snapshot=${snapshot} members=${members} needed=${needed} />`];
}

// --- The view ---

// What the operator's words count for in this room. Only the `room` key of the snapshot decides it. The three-dot menu
// has an entry that opens the details with the whole sentence. A shared room also has its short form in the head, always
// in sight; a local room has only its name there.
// A one-to-one chat is no room for the reader, so its head says "chat".
const kindTitle = (words, direct) => direct ? words.title.replace(/room$/, "chat") : words.title;

function RoomKind({ kind, direct, onOpen }) {
  const words = roomKind(kind);
  if (!words?.short) return null;
  // A phone has room for the brief form only. room-feed.css shows one of the two, on the page and to a screen reader.
  return html`<button type="button" class="room-kind quiet" aria-haspopup="dialog" title="What this means"
    onClick=${onOpen}><strong>${kindTitle(words, direct)}</strong> · <span
      class="short">${words.short}</span><span class="brief">${words.brief}</span></button>`;
}

function RoomDetails({ room, members, direct }) {
  const words = roomKind(room.kind);
  return html`
    ${words && html`<p>${words.line}</p>`}
    <dl class="facts">
      ${words && html`<dt>Kind</dt><dd>${kindTitle(words, direct)}</dd>`}
      <dt>Members</dt><dd>${peopleWords(members.length)}</dd>
    </dl>
  `;
}

// The whole row is the target of its button. A name that opens nothing is no button: `opens(member)` says it for a member,
// and `onPerson` is null for a person who changes nothing. `siteOf(member)` is the label of the other site, or null for a
// local member.
function MemberList({ members, siteOf, opens, onMember, onPerson }) {
  const person = usePerson();
  return html`<div role="list">
    <div class="member" role="listitem" data-role="operator" data-color=${person.color}>
      <${Face} member=${person} onClick=${onPerson ? pressName : undefined} />
      ${onPerson ? html`<button type="button" class="name" aria-haspopup="dialog" title="Your name and icon"
        onClick=${onPerson}>${person.name}</button>` : html`<span class="name">${person.name}</span>`}
      <small>${person.profile.name ? "You" : "Here"}</small>
    </div>
    ${members.map(member => {
      const open = opens(member);
      // The button has the chat name, its states and the mark of the other site, so that a screen reader hears only these.
      const chat = memberName(member);
      const site = siteOf(member);
      const name = html`<${SiteName} name=${chat} site=${site}><span class="visually-hidden">${stateWords(member)}</span></${SiteName}>`;
      const formal = formalName(member);
      // The second line says the formal name when it differs from the chat name, and whether the member is an agent or
      // a person otherwise; a sleeping member keeps its line about the wake, and a member of another site ends with it.
      const sleeping = withSleepLine(member);
      return html`
        <div class="member" role="listitem" key=${member.id} data-color=${member.color}>
          <${Face} member=${member} state onClick=${open ? pressName : undefined} />
          <div class="member-head">
            ${open ? html`<button type="button" class="name" aria-haspopup="menu"
              onClick=${event => onMember(member, event.currentTarget)}>${name}</button>` : html`<span class="name">${name}</span>`}
            ${member.handle && html`<span class="handle">@${member.handle}</span>`}
          </div>
          <small>${formal !== chat ? `${formal}${member.asleep ? ` · ${sleeping.sleepLine}` : ""}`
            : providerWords(sleeping)}${site && html` · <bdi class="site-label">${site}</bdi>`}</small>
        </div>
      `;
    })}
  </div>`;
}

function RoomDialog({ title, onClose, children }) {
  const dialog = useRef(null);
  // The browser gives the focus back to the button that opened the dialog.
  useLayoutEffect(() => { dialog.current.showModal(); }, []);
  return html`
    <dialog class="room-dialog" ref=${dialog} aria-labelledby="room-dialog-title" onClose=${onClose}>
      <div class="dialog-head">
        <h2 id="room-dialog-title">${title}</h2>
        <button type="button" class="icon-button" title="Close" aria-label="Close"
          onClick=${() => dialog.current.close()}><span class="close-cross" aria-hidden="true"></span></button>
      </div>
      ${children}
    </dialog>
  `;
}

// The faces in the head: each one is a button that opens the menu of its member at once. A phone has room for two full
// faces beside the title, so the name of the room stands whole; with more members the rest stand behind the button
// "+N", which opens the list. A wide page shows every face.
const COMPACT_ROOM = "(max-width: 49.99rem)";
const isCompactRoom = () => matchMedia(COMPACT_ROOM).matches || matchMedia(PHONE).matches;
const places = () => isCompactRoom() ? 2 : Infinity;
function usePlaces() {
  const [count, setCount] = useState(places);
  useEffect(() => {
    const read = () => setCount(places());
    const queries = [COMPACT_ROOM, PHONE].map(query => matchMedia(query));
    for (const query of queries) query.addEventListener("change", read);
    return () => { for (const query of queries) query.removeEventListener("change", read); };
  }, []);
  return count;
}
const POINTER_HOLD_MS = 2000;

// The busy members first, each part in the order of the room. While a finger or the focus is on the faces the order
// stays, so that no face moves away under it. After a touch the event that the pointer left can be missing, so the hold of
// a pointer also ends some time after its last event.
function useBusyFirst(members) {
  const [, redraw] = useState(0);
  const order = useRef([]);
  const held = useRef(new Set());
  if (!held.current.size) {
    const isBusy = member => member.running === true;
    order.current = [...members.filter(isBusy), ...members.filter(member => !isBusy(member))].map(member => member.id);
  }
  const place = ({ id }) => order.current.includes(id) ? order.current.indexOf(id) : members.length;
  const hold = reason => () => { held.current.add(reason); };
  const release = reason => () => {
    if (held.current.delete(reason) && !held.current.size) redraw(count => count + 1);
  };
  const timer = useRef(null);
  useEffect(() => () => clearTimeout(timer.current), []);
  const pointerGone = () => {
    clearTimeout(timer.current);
    release("pointer")();
  };
  const pointerHere = () => {
    clearTimeout(timer.current);
    held.current.add("pointer");
    timer.current = setTimeout(pointerGone, POINTER_HOLD_MS);
  };
  return [[...members].sort((a, b) => place(a) - place(b)), {
    onPointerEnter: pointerHere, onPointerDown: pointerHere, onPointerMove: pointerHere, onPointerUp: pointerHere,
    onPointerLeave: pointerGone, onPointerCancel: pointerGone,
    // Lower case, because no element has a property `onfocusin`: Preact then takes the name as it is written.
    onfocusin: hold("focus"), onfocusout: release("focus"),
  }];
}

// The place of a face that is no button, as large as the buttons beside it (room-feed.css).
const FACE_PLACE = { display: "grid", placeItems: "center", minWidth: "40px", minHeight: "44px" };

function HeadFaces({ members, siteOf, opens, onMember, onList }) {
  const [ordered, holds] = useBusyFirst(members);
  const count = usePlaces();
  const cut = members.length > count;
  // Two faces stand beside the title on a phone, and the button "+N" takes the rest; a wide page keeps every face.
  const shown = cut ? ordered.slice(0, count) : members;
  const rest = members.length - shown.length;
  return html`
    <div class="face-row" role="group" aria-label="Members" ...${holds}>
      ${shown.map(member => {
        // The title holds both names when they differ, so a hover can read the formal name of the chat list.
        const chat = memberName(member);
        const formal = formalName(member);
        const site = siteWords(siteOf(member));
        const title = `${formal && formal !== chat ? `${chat} (${formal})` : chat}${site}`;
        const label = `${chat}${site}${stateWords(member)}`;
        return opens(member) ? html`
        <button type="button" key=${member.id} title=${title} aria-haspopup="menu"
          aria-label=${label} onClick=${event => onMember(member, event.currentTarget)}>
          <${Face} member=${member} state />
        </button>` : html`
        <span role="img" key=${member.id} title=${title} style=${FACE_PLACE}
          aria-label=${label}><${Face} member=${member} state /></span>`;
      })}
      ${cut && html`<button type="button" class="open-members" key="more" aria-haspopup="dialog" title="Members"
        aria-label=${`All members: ${peopleWords(members.length)}`} onClick=${onList}>+${rest}</button>`}
    </div>
  `;
}

// What the server can do with a member now: any of "nudge", "mute", "remove" and "add". An entry without its word would
// be dead, so it is not drawn.
const offersOf = snapshot => Array.isArray(snapshot?.offers) ? snapshot.offers : [];
// Those that the menu of a face draws (member-menu.js).
const MENU_WORDS = ["nudge", "mute", "remove"];

// The member's own chat, when the list has it.
const chatOf = member => member?.session ? getState().sessions.find(({ id }) => id === member.session) ?? null : null;

// What the operator's words count for in this room: the entry opens the explanation, so it says "About this room",
// or "About this chat" in a direct room. The menu draws the entry each time it opens, so it holds no hook.
function KindEntry() {
  const entry = activeRoom(getState());
  const snapshot = getState().rooms?.[entry?.id];
  const words = roomKind(snapshot?.room?.kind);
  if (!words) return null;
  return html`<button type="button" role="menuitem" aria-haspopup="dialog" onClick=${() => {
    // The entry goes with the menu, so the dialog gives the focus back to the menu's own button.
    document.getElementById("open-menu").focus();
    setRoomUi("details", entry.id, true);
  }}>${isDirect(entry, snapshot) ? "About this chat" : "About this room"}</button>`;
}

// The list of the members stands beside the feed on a wide page. On a phone it is behind this entry, and behind "+N".
// The button follows the page while the menu is open: a phone can turn. With no room open there is nothing to follow, so
// the entry itself holds no hook.
function MembersButton({ roomId }) {
  if (usePlaces() === Infinity) return null;
  return html`<button type="button" role="menuitem" aria-haspopup="dialog" onClick=${() => {
    document.getElementById("open-menu").focus();
    setRoomUi("listing", roomId, true);
  }}>Members</button>`;
}
function MembersEntry() {
  const entry = activeRoom(getState());
  return entry && html`<${MembersButton} roomId=${entry.id} />`;
}

// True when the room has no message to show, and no earlier page that could have one.
function isSilent(feed) {
  return Boolean(feed) && feed.earlier === null && !feed.messages.some(isShown);
}

function Room({ entry }) {
  const roomId = entry.id;
  const snapshot = useStore(state => state.rooms?.[roomId]) ?? {};
  const details = useStore(state => roomUi(state).details[roomId]);
  const listing = useStore(state => roomUi(state).listing[roomId]);
  const writes = useStore(state => can("write", state));
  const administers = useStore(state => can("administer", state));
  const silent = useStore(state => isSilent(roomUi(state).feeds[roomId]) && !(writes && postsOf(roomId, state).length));
  // What an entry of the room in the menu "More" opened (rooms/room-menu.js).
  const [act, setAct] = useAct(roomId);
  const [menu, setMenu] = useState(null);
  const [renaming, setRenaming] = useState(null);
  const [ownOpen, setOwnOpen] = useState(false);
  const person = usePerson();
  const root = useRef(null);
  useLayoutEffect(loadPitchStyle, []);

  const room = snapshot.room ?? {};
  const direct = isDirect(entry, snapshot);
  const mention = takesMention(entry, snapshot);
  // Whether a message must name an agent to ask one. The row of facts and the line of the draft say it.
  const needed = needsMention(entry, snapshot);
  // Where the "@" is there and no name is needed, a message asks the whole room.
  const everybody = mention && !needed;
  const label = roomLabel(entry, snapshot);
  const members = useMembers(snapshot);
  // Only a snapshot can say that nobody is here.
  const nobody = !direct && Array.isArray(snapshot.members) && !members.length;
  const paused = snapshot.policy?.paused === true;
  // The pause goes first: a paused room stands outside its hours too, but the pause is the word the head shows. A
  // snapshot without the key `active` is an older server, and changes nothing.
  const outside = !paused && snapshot.policy?.active === false;
  const stateWords = paused ? "Paused" : outside ? "Outside active hours" : null;

  const field = () => root.current?.querySelector(".composer textarea") ?? null;
  function openMenu(member, button) {
    button.focus();
    pressed.current = member.id;
    setMenu({ id: member.id, opener: button });
  }
  function openPerson() {
    loadRenameStyle();
    setOwnOpen(true);
  }
  // The member can leave, by its own menu or by another device. Its menu and its Rename dialog close for good, and when the
  // focus went with its button, the faces in the head get it, or the dialog that is open.
  const pressed = useRef(null);
  useLayoutEffect(() => {
    if (pressed.current === null || members.some(({ id }) => id === pressed.current)) return;
    pressed.current = null;
    setMenu(null);
    setRenaming(null);
    if (document.activeElement !== document.body) return;
    const places = [...root.current.querySelectorAll("dialog[open] button"),
      ...root.current.querySelectorAll(".face-row button"),
      ...root.current.parentElement.querySelectorAll(".room-side .member:not([data-role]) button.name")];
    places.find(node => node.offsetParent !== null || node.closest("dialog"))?.focus();
  });
  const offers = offersOf(snapshot).filter(word => word !== "remove" || !direct);
  // The label of the other site for a member that belongs to it. The server changes nothing of such a member.
  const siteOf = member => externalOrigin({}, snapshot.exchange, member)?.label ?? null;
  const offersFor = member => siteOf(member) ? [] : offers;
  // For an owner the menu of a face always opens: with no entry it still says who the member is.
  const opens = member => administers || offersFor(member).some(word => MENU_WORDS.includes(word)) || chatOf(member) !== null;
  const picked = members.find(member => member.id === menu?.id);
  const chosen = picked && opens(picked) ? picked : undefined;
  const renamed = administers ? members.find(member => member.id === renaming) : undefined;
  // When the room stream brings a member formal name or profile that differs from the chat list, refresh the list at once
  // so a second open device's side menu updates without waiting for the 10-second poll.
  const syncedSignature = useRef("");
  const memberSignature = Array.isArray(snapshot.members)
    ? JSON.stringify(snapshot.members.map(({ id, session, list_name, profile }) => [
      id, session ?? null, list_name ?? null, profile?.name ?? null, profile?.look ?? null, profile?.face ?? null,
    ])) : "";
  useEffect(() => {
    if (!memberSignature || syncedSignature.current === memberSignature) return;
    const list = getState().sessions ?? [];
    const roomEntry = list.find(one => one.id === roomId);
    const stale = (snapshot.members ?? []).some(member => {
      const sessionRow = member.session ? list.find(one => one.id === member.session) : (direct ? roomEntry : null);
      if (sessionRow && typeof member.list_name === "string" && sessionRow.label !== member.list_name) return true;
      const roomMember = roomEntry?.members?.find(one => one.id === member.id);
      return Boolean(roomMember && member.profile && (
        (roomMember.name ?? null) !== (member.profile.name ?? null)
        || (roomMember.look ?? null) !== (member.profile.look ?? null)
        || (roomMember.face ?? null) !== (member.profile.face ?? null)
      ));
    });
    if (!stale) return;
    syncedSignature.current = memberSignature;
    void import("../core/legacy-dom.js").then(({ upcalls }) => upcalls("refreshSessionSummaries").refreshSessionSummaries());
  }, [memberSignature, roomId, direct]);

  // A member that has a row of its own in the chat list also has its formal name there, and the dialog then asks for both
  // names. Prefer the snapshot's `list_name` (streamed live) over the chat list entry so a second device never opens stale.
  const chatEntry = renamed ? chatOf(renamed) : null;
  const formalFromSnapshot = renamed?.list_name !== undefined
    ? (renamed.list_name !== renamed.label ? renamed.list_name : null) : undefined;
  const subject = renamed && (renamed.session || direct)
    ? { ...renamed, listName: formalFromSnapshot !== undefined ? formalFromSnapshot : (chatEntry?.given?.name ?? null) }
    : renamed;
  // A server that keeps names, colors and faces says so with the key `face`, which is null while no face was chosen.
  const canRename = administers && chosen?.profile?.face !== undefined && !siteOf(chosen);
  const listed = chatOf(chosen);
  const chat = listed?.id ?? null;
  // What a lost right closes does not come back by itself with the right.
  const closes = Boolean(menu) && Boolean(picked) && !chosen;
  useLayoutEffect(() => {
    if (closes) setMenu(null);
    if (!administers) {
      setAct(null);
      setRenaming(null);
    }
    if (!writes) setOwnOpen(false);
  }, [closes, administers, writes]);
  const onPerson = writes ? openPerson : null;
  const noAgents = administers ? html`<${NoAgents} setAct=${setAct} />`
    : html`<div class="empty-room no-agents"><p>No agent is in this room</p></div>`;

  // index.html already has a `main` around every view, and a page has one: this one is a region for a screen reader.
  return html`
    <main class="room" role="region" aria-labelledby="room-title" ref=${root} data-form=${direct ? "direct" : "group"}>
      <header class="room-head">
        <div class="room-title">
          <${RoomName} roomId=${roomId} label=${label} act=${!direct && administers ? act : null} setAct=${setAct} />
          ${(roomKind(room.kind)?.short || stateWords) && html`<p class="room-about">
            <${RoomKind} kind=${room.kind} direct=${direct} onOpen=${() => setRoomUi("details", roomId, true)} />
            ${stateWords && html`<span class="room-state">${stateWords}</span>`}
          </p>`}
        </div>
        <${HeadFaces} members=${members} siteOf=${siteOf} opens=${opens} onMember=${openMenu} onList=${() => setRoomUi("listing", roomId, true)} />
      </header>
      ${nobody && silent ? html`<section class="feed" aria-label="Messages">${noAgents}</section>`
        : html`<${Feed} roomId=${roomId} snapshot=${snapshot} members=${members} about=${roomKind(room.kind)?.line}
        direct=${mention ? null : members[0]} grouped=${!direct} writes=${writes} opens=${opens} onMember=${openMenu} onPerson=${onPerson}
        everybody=${everybody} onChoose=${writes ? member => {
          // A plain "@handle" would ask the local member with the same handle.
          if (mention && !siteOf(member)) writeDraft(roomId, text => text.startsWith(`@${member.handle} `) ? text : `@${member.handle} ${text}`);
          field()?.focus();
        } : null} onAsk=${administers ? () => {
          writeDraft(roomId, withRequest);
          field()?.focus();
        } : null} onName=${administers ? member => {
          pressed.current = member.id;
          setRenaming(member.id);
        } : null} />`}
      ${nobody && !silent && noAgents}
      ${roomUnder({ writes, roomId, snapshot, members, mention, needed, field })}
      ${details && html`<${RoomDialog} key="details" title=${label} onClose=${() => setRoomUi("details", roomId, undefined)}>
        <${RoomDetails} room=${room} members=${members} direct=${direct} /></${RoomDialog}>`}
      ${listing && html`<${RoomDialog} key="members" title="Members" onClose=${() => setRoomUi("listing", roomId, undefined)}>
        <${MemberList} members=${members} siteOf=${siteOf} opens=${opens} onMember=${openMenu} onPerson=${onPerson} /></${RoomDialog}>`}
      ${!direct && administers && html`<${RoomActs} key="acts" roomId=${roomId} label=${label} members=${members} snapshot=${snapshot}
        act=${act} setAct=${setAct} />`}
      ${chosen && html`<${MemberMenu} key=${`menu ${chosen.id}`} roomId=${roomId} member=${withSleepLine(chosen)} opener=${menu.opener}
        listName=${listed?.label} site=${siteOf(chosen)}
        offers=${offersFor(chosen)} refused=${snapshot.allowance?.members?.[chosen.id]?.refused}
        rename=${canRename ? () => { setMenu(null); setRenaming(chosen.id); } : null}
        openChat=${chat && (() => { location.hash = `s=${encodeURIComponent(chat)}`; })} onClose=${() => setMenu(null)} />`}
      ${renamed && html`<${RenameDialog} key=${`rename ${renamed.id}`} subject=${subject} members=${members} removed=${snapshot.removed}
        save=${async values => {
          const answer = await request("/api/room/profile", { room: roomId, member: renamed.id, ...values });
          // The side menu and the title of a one-to-one chat read the list, so it is asked now and not at the next turn of
          // its ten seconds. Imported on save so browser-free tests can import this module without a document.
          void import("../core/legacy-dom.js").then(({ upcalls }) => upcalls("refreshSessionSummaries").refreshSessionSummaries());
          return answer;
        }}
        onClose=${() => setRenaming(null)} />`}
      ${ownOpen && writes && html`<${RenameDialog} key="person" subject=${person} members=${members} save=${savePerson}
        onClose=${() => setOwnOpen(false)} />`}
    </main>
    <aside class="room-side" aria-label="Members">
      <h2>Members</h2>
      <${MemberList} members=${members} siteOf=${siteOf} opens=${opens} onMember=${openMenu} onPerson=${onPerson} />
    </aside>
  `;
}

// The section of Settings. Without a room nothing shows the person's name or face, so there is nothing to choose.
function PersonSetting() {
  const person = usePerson();
  const [open, setOpen] = useState(false);
  const hasRoom = useStore(({ sessions = [] }) => sessions.some(entry => entry.kind === "room"));
  const members = useMembers(useStore(state => state.rooms?.[state.activeId]));
  if (!hasRoom) return null;
  return html`
    <h3>Your name and icon</h3>
    <p class="dialog-note">In the rooms, on all your devices.</p>
    <button type="button" class="secondary person-choice" data-role="operator" data-color=${person.color} aria-haspopup="dialog"
      onClick=${() => { loadRenameStyle(); setOpen(true); }}><${Face} member=${person} /><span>${person.name}</span><span>Change</span></button>
    ${open && html`<${RenameDialog} subject=${person} members=${members} save=${savePerson} onClose=${() => setOpen(false)} />`}
  `;
}

function activeRoom({ sessions = [], activeId = null }) {
  return sessions.find(entry => entry.id === activeId && entry.kind === "room") ?? null;
}

// The key gives each room its own view: its place in the feed and its open dialog go with it.
function ActiveRoom() {
  const entry = useStore(activeRoom);
  return entry && html`<${Room} key=${entry.id} entry=${entry} />`;
}

// With no room selected there is nothing to follow, so this holds no hook.
function RoomView() {
  return activeRoom(getState()) ? html`<${ActiveRoom} />` : null;
}

export function init() {
  provide("view:room", { id: "room-feed", order: 10, component: RoomView });
  provide("list-row:room", { id: "room-feed", order: 10, component: RoomRow });
  provide("composer-extra:room", { id: "room-feed", order: 10, component: MentionPicker });
  provide("settings", { id: "person", order: 30, needs: "write", component: PersonSetting });
  provide("menu:room", { id: "room-feed-members", order: 3, component: MembersEntry });
  provide("menu:room", { id: "room-feed-kind", order: 4, component: KindEntry });
  // Before the feed takes a snapshot, so that a message of this page keeps its row.
  subscribe(followPosts);
  subscribe(followSnapshots);
  subscribe(followSummaries);
}
