// The shared room's view: its head, the feed, the members, and the operator's own post. The markup is the same for every
// look (a folder of its own): this module names no look, no color and no face, only the words a look can read.
import { ComposerBox, writeDraft } from "../composer/box.js";
import { request } from "../core/api.js";
import { provide } from "../core/slots.js";
import { getState, subscribe, useStore } from "../core/store.js";
import { savePerson, usePerson } from "../settings/person.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { isDirect, roomLabel } from "./direct.js";
import { Feed, followSnapshots, roomUi, setRoomUi } from "./feed.js";
import { DraftImage, clearDraftImage, hasDraftImage, openPicker, uploadDraftImage } from "./image.js";
import { MemberMenu, changeMember } from "./member-menu.js";
import { Face, memberName, peopleWords, pressName, providerWords, stateWords, useMembers } from "./members.js";
import { MentionPicker } from "./mention-picker.js";
import { loadPitchStyle, withRequest } from "./pitch.js";
import { RenameDialog, loadRenameStyle } from "./rename.js";
import { RoomRow, followSummaries, roomKind } from "./row.js";

// --- The operator's own post (room design, section 6.5) ---

const MAX_MESSAGE = 8000;
const SEND_TIMEOUT_MS = 10000;
// The waits before the second, third and fourth try of a post that got no answer.
const REPEAT_WAITS_MS = [1000, 2000, 4000];
const UNCONFIRMED = "Not confirmed. Your text is kept. Sending it again cannot post it twice.";

// The table of `clean_body` in room/cli.py: a space-like character becomes a space, and the other characters that the
// room refuses go. People paste both kinds without seeing them.
export function cleanText(text) {
  return text.replace(/[\p{Zs}\p{Zl}\p{Zp}]/gu, " ").replace(/[^\P{C}\n\t]/gu, "");
}

function newMessageId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
}

const wait = ms => new Promise(resolve => { setTimeout(resolve, ms); });

function answered(promise, ms) {
  let timer;
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("No answer in time")), ms); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

const secondsClock = new Intl.DateTimeFormat(undefined, {
  hour: "numeric", minute: "2-digit", second: "2-digit",
});

// What a failed try means: { state, note, until }. Only `unconfirmed` is tried again by itself.
function failedPost(error) {
  if (error.status === 429) {
    const seconds = Number.isFinite(error.retry_after) && error.retry_after > 0 ? error.retry_after : 10;
    const until = Date.now() + seconds * 1000;
    return { state: "limited", until,
      note: `Too many messages. Your text is kept. Send it again after ${secondsClock.format(new Date(until))}.` };
  }
  if (error.status === undefined || (error.status >= 500 && error.error !== "policy_unavailable")) {
    return { state: "unconfirmed", note: UNCONFIRMED };
  }
  const reason = {
    outside_active_window: "The room is outside its active hours.",
    policy_unavailable: "The room cannot check its rules now.",
    invalid_message: "The room cannot store this text.",
    unknown_room: "This room is not open any more.",
  }[error.error] ?? (error.status === 401 ? "This device has no access now." : "The room refused this message.");
  return { state: "refused", note: `${reason} Your text is kept.` };
}

// A post that is not confirmed outlives a reload of its tab, with its text: else the same text would go out under another
// ID, and the room could store it twice.
const postKey = roomId => `parlor-room:room-post:${roomId}`;

function savePost(roomId, post) {
  try {
    if (post) {
      sessionStorage.setItem(postKey(roomId), JSON.stringify({ id: post.id, draft: post.draft, image: hasDraftImage(roomId) }));
    } else {
      sessionStorage.removeItem(postKey(roomId));
    }
  } catch {
    // Storage can be turned off. The ID then lives as long as the page.
  }
}

function restorePost(roomId) {
  if (roomUi().posts[roomId] || getState().drafts[roomId]) return;
  let saved = null;
  try {
    saved = JSON.parse(sessionStorage.getItem(postKey(roomId)));
  } catch {
    // As above.
  }
  if (typeof saved?.draft !== "string" || !/^[0-9a-f]{32}$/.test(saved.id)) return;
  const note = saved.image ? `${UNCONFIRMED} The picture is lost: add it again if the room does not show the message.`
    : UNCONFIRMED;
  writeDraft(roomId, saved.draft);
  setRoomUi("posts", roomId, { id: saved.id, draft: saved.draft, state: "unconfirmed", note, until: null, saved: true });
}

// The room has the message. A draft that was edited meanwhile is another message and stays.
function received(roomId, post) {
  setRoomUi("posts", roomId, undefined);
  savePost(roomId, null);
  if ((getState().drafts[roomId] ?? "") !== post.draft) return;
  writeDraft(roomId, "");
  clearDraftImage(roomId);
}

// A post keeps its `client_msg_id` as long as its draft is unchanged, so no repeat, by the page or by hand, can store
// the message twice.
async function sendPost(roomId, draft) {
  const held = roomUi().posts[roomId];
  const id = held?.draft === draft ? held.id : newMessageId();
  const post = { id, draft, state: "sending", note: "", until: null, saved: true };
  savePost(roomId, post);
  setRoomUi("posts", roomId, post);
  const waiting = () => roomUi().posts[roomId] === post;
  for (let attempt = 0; ; attempt++) {
    let failure = null;
    try {
      const image = await uploadDraftImage({ roomId, clientMsgId: id });
      const body = { room: roomId, text: cleanText(draft).trimEnd(), client_msg_id: id };
      await answered(request("/api/room/send", image ? { ...body, image } : body), SEND_TIMEOUT_MS);
    } catch (error) {
      failure = error;
    }
    // The stream was faster than the answer, or the draft became another message.
    if (!waiting()) return;
    if (!failure) return received(roomId, post);
    const outcome = failedPost(failure);
    if (outcome.state !== "unconfirmed" || attempt === REPEAT_WAITS_MS.length) {
      // The text stayed in the field during the send. One that was emptied meanwhile is put back.
      writeDraft(roomId, current => current || draft);
      return setRoomUi("posts", roomId, { ...post, ...outcome });
    }
    await wait(REPEAT_WAITS_MS[attempt]);
    if (!waiting()) return;
  }
}

// Runs after every write of the store: a message on the stream answers the post with its `client_msg_id`.
function followPosts(state) {
  for (const [roomId, post] of Object.entries(roomUi(state).posts)) {
    const messages = state.rooms?.[roomId]?.messages;
    if (Array.isArray(messages) && messages.some(item => item?.client_msg_id === post.id)) received(roomId, post);
    else if (post.saved && post.state !== "sending" && (state.drafts[roomId] ?? "") !== post.draft) {
      // The person changed or dropped the text, so a reload must not bring the old one back.
      savePost(roomId, null);
      setRoomUi("posts", roomId, { ...post, saved: false });
    }
  }
}

const CONNECTIONS = {
  connecting: "Connecting…", disconnected: "Connection lost. Reconnecting…",
  stalled: "No recent updates. Waiting for connection…",
};

function blockedReason(snapshot, draft, post) {
  if (post?.state === "sending") return "Sending…";
  if (snapshot.connection !== "connected") return CONNECTIONS[snapshot.connection] ?? CONNECTIONS.connecting;
  if (snapshot.policy?.may_send === false) {
    const { send_reason: reason } = snapshot.policy;
    return `Sending is off in this room${typeof reason === "string" ? `: ${reason.replaceAll("_", " ")}` : ""}.`;
  }
  // The limit is the device's own, so another text does not lift it.
  if (post?.state === "limited" && post.until > Date.now()) return post.note;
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

// The message bar. It alone reads the draft, so a key in the text draws no message again.
function MessageBar({ roomId, snapshot, direct, field }) {
  const draft = useStore(state => state.drafts[roomId] ?? "");
  const post = useStore(state => roomUi(state).posts[roomId]);
  const [, redraw] = useState(0);
  const until = post?.until ?? null;
  useEffect(() => {
    if (until === null) return undefined;
    const timer = setTimeout(() => redraw(count => count + 1), Math.max(0, until - Date.now()) + 50);
    return () => clearTimeout(timer);
  }, [until]);
  useLayoutEffect(() => restorePost(roomId), []);

  // What image.js needs. `changed` says that the draft is another message now, so its next send gets a new ID.
  const context = {
    roomId, draft, field, focus: () => field()?.focus(),
    changed: () => {
      setRoomUi("posts", roomId, undefined);
      savePost(roomId, null);
    },
  };
  const reason = blockedReason(snapshot, draft, post);
  const kept = post?.draft === draft ? post : null;
  const note = kept?.state === "limited" ? "You can send this message again now." : kept?.note;
  // The box reports a press on a blocked Send too. The reason is then already on the page.
  function submit(text) {
    if (!reason && cleanText(text).trim()) void sendPost(roomId, text);
  }
  const speaks = snapshot.connection !== "connected" || draft.trim() || post?.state === "sending";
  // The press is stopped so that the field keeps its focus and the phone keyboard stays open.
  // In a direct room every message is for the one member.
  const actions = html`
    ${!direct && html`<button type="button" class="icon-button at-button" title="Mention a member" aria-label="Mention a member"
      onMouseDown=${event => event.preventDefault()} onClick=${() => typeMention(field())}>@</button>`}
    <button type="button" class="icon-button add-button" title="Add an image" aria-label="Add an image"
      onClick=${() => openPicker(context)}>+</button>
    <p class="send-line" role="status">${speaks ? reason || note : ""}</p>
  `;
  // The place of the image is always there. A part that comes and goes beside the box would take the focus out of it.
  return html`
    <div class="draft-place"><${DraftImage} context=${context} /></div>
    <${ComposerBox} viewId=${roomId} kind="room" onSubmit=${submit}
      controls=${{ reason, actions, placeholder: "Message" }} />
  `;
}

// --- The view ---

// What the operator's words count for in this room. Only the `room` key of the snapshot decides it. The three-dot menu
// has the word, which opens the details with the whole sentence. A shared room also has its short form in the head, always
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

// The whole row is the target of its button.
function MemberList({ members, onMember, onPerson }) {
  const person = usePerson();
  return html`<div role="list">
    <div class="member" role="listitem" data-role="operator" data-color=${person.color}>
      <${Face} member=${person} onClick=${pressName} />
      <button type="button" class="name" aria-haspopup="dialog" title="Your name and icon" onClick=${onPerson}>${person.name}</button>
      <small>${person.profile.name ? "You" : "Here"}</small>
    </div>
    ${members.map(member => html`
      <div class="member" role="listitem" key=${member.id} data-color=${member.color}>
        <${Face} member=${member} state onClick=${pressName} />
        <button type="button" class="name" aria-haspopup="menu" onClick=${event => onMember(member, event.currentTarget)}>
          ${memberName(member)}<span class="visually-hidden">${stateWords(member)}</span></button>
        <small><span class="handle">@${member.handle}</span> · <span class="provider">${providerWords(member)}</span></small>
      </div>
    `)}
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

// The faces in the head: each one is a button that opens the menu of its member at once. A phone has room for a few full
// targets beside the title: four, or three below 352 px. With more members the last place is the button "+2", which
// opens the list.
const NARROW = "(max-width: 21.99rem)";
const PHONE = "(max-width: 49.99rem)";
const places = () => (matchMedia(NARROW).matches ? 3 : matchMedia(PHONE).matches ? 4 : Infinity);
function usePlaces() {
  const [count, setCount] = useState(places);
  useEffect(() => {
    const read = () => setCount(places());
    const queries = [NARROW, PHONE].map(query => matchMedia(query));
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

function HeadFaces({ members, onMember, onList }) {
  const [ordered, holds] = useBusyFirst(members);
  const count = usePlaces();
  const cut = members.length > count;
  const shown = cut ? ordered.slice(0, count - 1) : members;
  const rest = members.length - shown.length;
  return html`
    <div class="face-row" role="group" aria-label="Members" ...${holds}>
      ${shown.map(member => html`
        <button type="button" key=${member.id} title=${memberName(member)} aria-haspopup="menu"
          aria-label=${`${memberName(member)}${stateWords(member)}`} onClick=${event => onMember(member, event.currentTarget)}>
          <${Face} member=${member} state />
        </button>`)}
      ${cut && html`<button type="button" class="open-members" key="more" aria-haspopup="dialog" title="Members"
        aria-label=${`All members: ${peopleWords(members.length)}`} onClick=${onList}>+${rest}</button>`}
    </div>
  `;
}

// --- Adding an agent again ---

const removedOf = snapshot => (Array.isArray(snapshot?.removed) ? snapshot.removed : [])
  .filter(agent => typeof agent?.id === "string");
// What the server can do with a member now: any of "nudge", "mute", "remove" and "add". An entry without its word would
// be dead, so it is not drawn.
const offersOf = snapshot => Array.isArray(snapshot?.offers) ? snapshot.offers : [];

// The entry of the three-dot menu. The menu draws it each time it opens, so it holds no hook.
function AddEntry() {
  const entry = activeRoom(getState());
  const snapshot = getState().rooms?.[entry?.id];
  if (!offersOf(snapshot).includes("add") || !removedOf(snapshot).length) return null;
  return html`<button type="button" role="menuitem" aria-haspopup="dialog" onClick=${() => {
    // The entry goes with the menu, so the dialog gives the focus back to the menu's own button.
    document.getElementById("open-menu").focus();
    setRoomUi("adding", entry.id, true);
  }}>Add an agent</button>`;
}

// What the operator's words count for in this room: a word in the menu, the sentence behind it.
function KindEntry() {
  const entry = activeRoom(getState());
  const snapshot = getState().rooms?.[entry?.id];
  const words = roomKind(snapshot?.room?.kind);
  if (!words) return null;
  return html`<button type="button" role="menuitem" aria-haspopup="dialog" onClick=${() => {
    document.getElementById("open-menu").focus();
    setRoomUi("details", entry.id, true);
  }}>${kindTitle(words, isDirect(entry, snapshot))}</button>`;
}

// The list of the members stands beside the feed on a wide page. On a phone it is behind this entry, and behind "+2".
function MembersEntry() {
  const entry = activeRoom(getState());
  if (!entry || !matchMedia(PHONE).matches) return null;
  return html`<button type="button" role="menuitem" aria-haspopup="dialog" onClick=${() => {
    document.getElementById("open-menu").focus();
    setRoomUi("listing", entry.id, true);
  }}>Members</button>`;
}

function AddAgent({ roomId, agents }) {
  const [note, setNote] = useState("");
  // One press adds an agent once. Only a failure frees its button again.
  const sent = useRef(new Set());
  async function add(agent) {
    if (sent.current.has(agent.id)) return;
    sent.current.add(agent.id);
    const { note: refused } = await changeMember("add", roomId, agent.id);
    if (refused) sent.current.delete(agent.id);
    setNote(refused ?? `${memberName(agent)} is in the room again.`);
  }
  return html`
    <div role="list">${agents.map(agent => html`
      <div class="member" role="listitem" key=${agent.id}>
        <${Face} member=${null} />
        <button type="button" class="name" aria-label=${`Add ${memberName(agent)}`} onClick=${() => add(agent)}>${memberName(agent)}</button>
        <small>${agent.handle && `@${agent.handle} · `}${providerWords(agent)}</small>
      </div>`)}
    </div>
    <p class="menu-note" role="status">${note}</p>
  `;
}

function Room({ entry }) {
  const roomId = entry.id;
  const snapshot = useStore(state => state.rooms?.[roomId]) ?? {};
  const adding = useStore(state => roomUi(state).adding[roomId]);
  const details = useStore(state => roomUi(state).details[roomId]);
  const listing = useStore(state => roomUi(state).listing[roomId]);
  const [menu, setMenu] = useState(null);
  const [renaming, setRenaming] = useState(null);
  const [ownOpen, setOwnOpen] = useState(false);
  const person = usePerson();
  const root = useRef(null);
  useLayoutEffect(loadPitchStyle, []);

  const room =snapshot.room ?? {};
  const direct = isDirect(entry, snapshot);
  const label = roomLabel(entry, snapshot);
  const members = useMembers(snapshot);
  const paused = snapshot.policy?.paused === true;

  const field = () => root.current?.querySelector(".composer textarea") ?? null;
  function openMenu(member, button) {
    button.focus();
    pressed.current = member.id;
    setMenu({ id: member.id, at: button.getBoundingClientRect() });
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
      ...root.current.querySelectorAll(".face-row button")];
    places.find(node => node.offsetParent !== null || node.closest("dialog"))?.focus();
  });
  const chosen = members.find(member => member.id === menu?.id);
  const renamed = members.find(member => member.id === renaming);
  // A server that keeps names, colors and faces says so with the key `face`, which is null while no face was chosen.
  const canRename = chosen?.profile?.face !== undefined;
  const listed = chosen?.session ? getState().sessions.find(({ id }) => id === chosen.session) : null;
  const chat = listed?.id ?? null;

  // index.html already has a `main` around every view, and a page has one: this one is a region for a screen reader.
  return html`
    <main class="room" role="region" aria-labelledby="room-title" ref=${root} data-form=${direct ? "direct" : "group"}>
      <header class="room-head">
        <div class="room-title">
          <h1 id="room-title">${label}</h1>
          ${(roomKind(room.kind)?.short || paused) && html`<p class="room-about">
            <${RoomKind} kind=${room.kind} direct=${direct} onOpen=${() => setRoomUi("details", roomId, true)} />
            ${paused && html`<span class="room-state">Paused</span>`}
          </p>`}
        </div>
        <${HeadFaces} members=${members} onMember=${openMenu} onList=${() => setRoomUi("listing", roomId, true)} />
      </header>
      <${Feed} roomId=${roomId} snapshot=${snapshot} members=${members} about=${roomKind(room.kind)?.line}
        direct=${direct ? members[0] : null} onMember=${openMenu} onPerson=${openPerson} onChoose=${member => {
          if (!direct) writeDraft(roomId, text => `@${member.handle} ${text}`);
          field()?.focus();
        }} onAsk=${() => {
          writeDraft(roomId, withRequest);
          field()?.focus();
        }} onName=${member => {
          pressed.current = member.id;
          setRenaming(member.id);
        }} />
      <${MessageBar} roomId=${roomId} snapshot=${snapshot} direct=${direct} field=${field} />
      ${details && html`<${RoomDialog} key="details" title=${label} onClose=${() => setRoomUi("details", roomId, undefined)}>
        <${RoomDetails} room=${room} members=${members} direct=${direct} /></${RoomDialog}>`}
      ${listing && html`<${RoomDialog} key="members" title="Members" onClose=${() => setRoomUi("listing", roomId, undefined)}>
        <${MemberList} members=${members} onMember=${openMenu} onPerson=${openPerson} /></${RoomDialog}>`}
      ${adding && html`<${RoomDialog} key="add" title="Add an agent" onClose=${() => setRoomUi("adding", roomId, undefined)}>
        <${AddAgent} roomId=${roomId} agents=${removedOf(snapshot)} /></${RoomDialog}>`}
      ${chosen && html`<${MemberMenu} key=${`menu ${chosen.id}`} roomId=${roomId} member=${chosen} at=${menu.at}
        listName=${listed?.label}
        offers=${offersOf(snapshot).filter(word => word !== "remove" || !direct)}
        rename=${canRename ? () => { setMenu(null); setRenaming(chosen.id); } : null}
        openChat=${chat && (() => { location.hash = `s=${encodeURIComponent(chat)}`; })} onClose=${() => setMenu(null)} />`}
      ${renamed && html`<${RenameDialog} key=${`rename ${renamed.id}`} subject=${renamed} members=${members}
        save=${values => request("/api/room/profile", { room: roomId, member: renamed.id, ...values })}
        onClose=${() => setRenaming(null)} />`}
      ${ownOpen && html`<${RenameDialog} key="person" subject=${person} members=${members} save=${savePerson}
        onClose=${() => setOwnOpen(false)} />`}
    </main>
    <aside class="room-side" aria-label="Members">
      <h2>Members</h2>
      <${MemberList} members=${members} onMember=${openMenu} onPerson=${openPerson} />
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
  provide("settings", { id: "person", order: 30, component: PersonSetting });
  provide("menu:room", { id: "room-feed-members", order: 3, component: MembersEntry });
  provide("menu:room", { id: "room-feed-kind", order: 4, component: KindEntry });
  provide("menu:room", { id: "room-feed", order: 5, component: AddEntry });
  subscribe(followSnapshots);
  subscribe(followPosts);
  subscribe(followSummaries);
}
