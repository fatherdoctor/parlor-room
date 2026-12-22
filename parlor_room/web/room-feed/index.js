// The shared room's view: its head, the feed, the members, and the operator's own post. The markup is the same for every
// look (a folder of its own): this module names no look, no color and no face, only the words a look can read.
import { ComposerBox, writeDraft } from "../composer/box.js";
import { request } from "../core/api.js";
import { provide } from "../core/slots.js";
import { getState, subscribe, useStore } from "../core/store.js";
import { currentLook } from "../looks.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { cleanText } from "./clean-text.js";
import { WorkClock } from "./clock.js";
import { DirectRoom, groupOnly, isDirect, roomLabel } from "./direct.js";
import { Feed, followSnapshots } from "./feed.js";
import { DraftImage, clearDraftImage, uploadDraftImage } from "./image.js";
import {
  Face, MemberCard, StateWords, memberName, memberStates, peopleWords, providerWords, useMembers, workingMembers,
} from "./members.js";
import { MentionPicker, SendPreview } from "./mention-picker.js";
import { EntryMenu } from "./menu.js";
import { RoomRow, followSummaries, roomKind } from "./row.js";
import { StopTurn, TurnTitle, activeStep, entries as turnEntries } from "./turn.js";
import { roomUi, setRoomUi } from "./ui-state.js";

// --- The operator's own post (room design, section 6.5) ---

const MAX_MESSAGE = 8000;
const SEND_TIMEOUT_MS = 10000;
// The waits before the second, third and fourth try of a post that got no answer.
const REPEAT_WAITS_MS = [1000, 2000, 4000];
const UNCONFIRMED = "Not confirmed. Your text is kept. Sending it again cannot post it twice.";

function newMessageId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
}

const wait = ms => new Promise(resolve => { setTimeout(resolve, ms); });

function answered(promise, ms) {
  let timer;
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("No answer in time")), ms); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

function turnProgress(turn) {
  const steps = Array.isArray(turn?.steps) ? turn.steps : [];
  const at = steps.findIndex(step => ["asking", "working"].includes(step.state));
  return at < 0 ? "" : ` (${at + 1} of ${steps.length})`;
}

const secondsClock = new Intl.DateTimeFormat(undefined, {
  hour: "numeric", minute: "2-digit", second: "2-digit",
});

// What a failed try means: { state, note, until }. Only `unconfirmed` is tried again by itself.
function failedPost(error, roomId) {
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
    turn_running: `A whole-room turn is running${turnProgress(getState().rooms?.[roomId]?.turn)}.`,
    outside_active_window: "The room is outside its active hours.",
    policy_unavailable: "The room cannot check its rules now.",
    invalid_message: "The room cannot store this text.",
    unknown_room: "This room is not open any more.",
  }[error.error] ?? (error.status === 401 ? "This device has no access now." : "The room refused this message.");
  return { state: "refused", note: `${reason} Your text is kept.` };
}

// The room has the message. A draft that was edited meanwhile is another message and stays.
function received(roomId, post) {
  setRoomUi("posts", roomId, undefined);
  if ((getState().drafts[roomId] ?? "") !== post.draft) return;
  writeDraft(roomId, "");
  clearDraftImage(roomId);
}

// A post keeps its `client_msg_id` as long as its draft is unchanged, so no repeat, by the page or by hand, can store
// the message twice.
async function sendPost(roomId, draft) {
  const held = roomUi().posts[roomId];
  const id = held?.draft === draft ? held.id : newMessageId();
  const post = { id, draft, state: "sending", note: "", until: null };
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
    const outcome = failedPost(failure, roomId);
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

function Composer({ roomId, snapshot, context }) {
  const { draft } = context;
  const post = useStore(state => roomUi(state).posts[roomId]);
  const [, redraw] = useState(0);
  const until = post?.until ?? null;
  useEffect(() => {
    if (until === null) return undefined;
    const timer = setTimeout(() => redraw(count => count + 1), Math.max(0, until - Date.now()) + 50);
    return () => clearTimeout(timer);
  }, [until]);

  const reason = blockedReason(snapshot, draft, post);
  const kept = post?.draft === draft ? post : null;
  const note = kept?.state === "limited" ? "You can send this message again now." : kept?.note;
  // The box reports a press on a blocked Send too. The reason is then already on the page.
  function submit(text) {
    if (!reason && cleanText(text).trim()) void sendPost(roomId, text);
  }
  const shown = draft.trim() || post?.state === "sending" ? reason || note : "";
  // The press is stopped so that the field keeps its focus and the phone keyboard stays open.
  // In a direct room every message is for the one member.
  const before = !context.direct && html`
    <button type="button" class="icon-button at-button" title="Mention a member" aria-label="Mention a member"
      onMouseDown=${event => event.preventDefault()} onClick=${() => typeMention(context.field())}>@</button>
  `;
  const actions = html`
    <${EntryMenu} context=${context} />
    <p class="send-line" role="status">${shown || html`<${SendPreview} text=${draft} snapshot=${snapshot} />`}</p>
  `;
  return html`<${ComposerBox} viewId=${roomId} kind="room" onSubmit=${submit}
    controls=${{ reason, before, actions, placeholder: "Message" }} />`;
}

// A direct room has one member and every message is for it, so there is nobody to pick.
function GroupPicker(props) {
  const direct = useStore(state => isDirect(state.sessions?.find(entry => entry.id === props.viewId),
    state.rooms?.[props.viewId]));
  return direct ? null : html`<${MentionPicker} ...${props} />`;
}

// --- The view ---

// What the operator's words count for in this room. Only the `room` key of the snapshot decides it. The word opens the
// details with the whole sentence; for a shared room the short form of it is always in sight.
function RoomKind({ kind, onOpen }) {
  const words = roomKind(kind);
  if (!words) return null;
  const shown = [words.title, words.short].filter(Boolean).join(" · ");
  return html`<button type="button" class="room-kind quiet" aria-haspopup="dialog" aria-label=${`${shown}: what this means`}
    onClick=${onOpen}><strong>${words.title}</strong>${words.short && ` · ${words.short}`}</button>`;
}

function RoomDetails({ room, members }) {
  const words = roomKind(room.kind);
  return html`
    ${words && html`<p>${words.line}</p>`}
    <dl class="facts">
      ${words && html`<dt>Kind</dt><dd>${words.title}</dd>`}
      <dt>Members</dt><dd>${peopleWords(members.length)}</dd>
    </dl>
  `;
}

function MemberList({ members, working, onMember }) {
  const look = useStore(currentLook);
  return html`<div role="list">
    <div class="member" role="listitem" data-role="operator">
      <${Face} member=${{ face: look?.person }} />
      <span class="name">You</span>
      <small><span class="state" data-state="active">
        <span class="sign" aria-hidden="true">●</span> <span class="word">Here</span></span></small>
    </div>
    ${members.map(member => {
    const works = working.has(member.id);
    return html`
      <div class="member" role="listitem" key=${member.id} data-color=${member.color}
        data-working=${works ? "true" : undefined} data-paused=${member.paused === true ? "true" : undefined}
        data-muted=${member.muted === true ? "true" : undefined}>
        <${Face} member=${member} />
        <button type="button" class="name" aria-haspopup="dialog" onClick=${() => onMember(member.id)}>${memberName(member)}</button>
        <small>
          <span class="handle">@${member.handle}</span> · <span class="provider">${providerWords(member)}</span>
          ${" "}<span class="states"><${StateWords} states=${memberStates(member, works)} /></span>
        </small>
      </div>
    `;
  })}</div>`;
}

function RoomDialog({ title, onClose, children }) {
  const dialog = useRef(null);
  useLayoutEffect(() => { dialog.current.showModal(); }, []);
  return html`
    <dialog class="room-dialog" ref=${dialog} aria-labelledby="room-dialog-title" onClose=${onClose}>
      <div class="dialog-head">
        <h2 id="room-dialog-title">${title}</h2>
        <button type="button" class="secondary" onClick=${() => dialog.current.close()}>Close</button>
      </div>
      ${children}
    </dialog>
  `;
}

// When the member was asked: the answer before its step of a turn, else the newest message that names it. The snapshot
// has no start time of the work itself.
function askedAt(memberId, turn, messages) {
  const at = seq => messages.find(item => item.seq === seq)?.timestamp;
  const steps = turn?.state === "running" && Array.isArray(turn.steps) ? turn.steps : [];
  const index = steps.findIndex(step => step.member === memberId && ["asking", "working"].includes(step.state));
  if (index >= 0) {
    const before = steps.slice(0, index).reverse().find(step => at(step.reply_seq));
    return before ? at(before.reply_seq) : at(turn.seq);
  }
  return [...messages].reverse().find(item => Array.isArray(item.mentions) && item.mentions.includes(memberId))?.timestamp;
}

function ActivityBar({ roomId, snapshot, members, working, messages }) {
  const { turn } = snapshot;
  // A step that still waits is not work, but the turn runs and can be stopped.
  const asking = activeStep(turn)?.member;
  const memberOf = id => members.find(member => member.id === id) ?? { id };
  const nameOf = id => memberName(memberOf(id));
  const first = [...working][0] ?? asking;
  const next = turn?.state === "running" && Array.isArray(turn.steps) ? turn.steps.find(step => step.state === "next") : null;
  const names = [...working].map(nameOf);
  const asked = first === undefined ? null : askedAt(first, turn, messages);
  return html`
    <section class="activity-bar" aria-label="Activity" hidden=${first === undefined}>
      ${first !== undefined && html`
        <${Face} member=${memberOf(first)} />
        <p>
          ${names.length > 0 && html`<span class="pulse" aria-hidden="true"></span>`}
          <span class="word">${names.length ? `${names.join(", ")} ${names.length === 1 ? "is" : "are"} working`
            : `Waiting for ${nameOf(first)}`}</span>
          ${(asked || next) && html`<small>${asked && html`<${WorkClock} since=${asked} />`}
            ${asked && next && " · "}${next && `${nameOf(next.member)} is next`}</small>`}
        </p>
        <${StopTurn} turn=${turn} roomId=${roomId} />
      `}
    </section>
  `;
}

// The faces open the members on a page without the member column. The first few say enough; the name says them all.
const FACES = 4;

function MembersButton({ members, onOpen }) {
  const shown = members.length > FACES ? members.slice(0, FACES - 1) : members;
  const more = members.length - shown.length;
  return html`
    <button type="button" class="open-members" aria-haspopup="dialog" title="Members"
      aria-label=${`Members: ${peopleWords(members.length)}`} onClick=${onOpen}>
      ${shown.map(member => html`<${Face} key=${member.id} member=${member} />`)}
      ${more > 0 && html`<span class="more">+${more}</span>`}
      ${!members.length && "Members"}
    </button>
  `;
}

function Room({ entry }) {
  const roomId = entry.id;
  const snapshot = useStore(state => state.rooms?.[roomId]) ?? {};
  const feed = useStore(state => roomUi(state).feeds[roomId]);
  const draft = useStore(state => state.drafts[roomId] ?? "");
  const site = useStore(state => state.site);
  const [dialog, setDialog] = useState(null);
  const root = useRef(null);

  const room = snapshot.room ?? {};
  const direct = isDirect(entry, snapshot);
  const label = roomLabel(entry, snapshot);
  const members = useMembers(snapshot);
  const working = workingMembers(snapshot, feed);
  const paused = snapshot.policy?.paused === true;
  // A mute that names a member leaves the rest of the room as it is.
  const muted = Array.isArray(snapshot.mute?.active) && snapshot.mute.active.some(mute => (mute?.member ?? null) === null);
  const connection = snapshot.connection === "connected" ? "" : CONNECTIONS[snapshot.connection] ?? CONNECTIONS.connecting;

  // turn.js decides what it says about a turn. While it says nothing, the strip has no place on the page.
  const status = useRef(null);
  const [inTurn, setInTurn] = useState(false);
  useLayoutEffect(() => { setInTurn(status.current.childNodes.length > 0); });
  const membersButton = html`<${MembersButton} members=${members} onOpen=${() => setDialog({})} />`;

  const field = () => root.current?.querySelector(".composer textarea") ?? null;
  const focus = () => field()?.focus();
  const context = {
    roomId, snapshot, draft, direct, field, focus,
    writeDraft: change => writeDraft(roomId, change),
    changed: () => setRoomUi("posts", roomId, undefined),
  };
  const openMember = id => setDialog({ member: id });
  const shown = dialog?.member === undefined ? null : members.find(member => member.id === dialog.member);

  // index.html already has a `main` around every view, and a page has one: this one is a region for a screen reader.
  return html`
    <main class="room" role="region" aria-labelledby="room-title" ref=${root} data-form=${direct ? "direct" : "group"}
      data-working=${working.size ? "true" : undefined} data-paused=${paused ? "true" : undefined}
      data-muted=${muted ? "true" : undefined}>
      <header class="room-head">
        <div class="room-title">
          ${site?.name && html`<span class="site">${site.name}</span>`}
          <h1 id="room-title">${label}</h1>
        </div>
        ${!inTurn && membersButton}
        <div class="room-about">
          <p class="count">
            <span class="people">${peopleWords(members.length)}${(paused || muted) && " · "}</span>
            ${(paused || muted) && html`<span class="room-state">${[paused && "Paused", muted && "Muted"].filter(Boolean)
              .join(" · ")}</span>`}
          </p>
          <${RoomKind} kind=${room.kind} onOpen=${() => setDialog({ room: true })} />
          ${direct && html`<${DirectRoom} member=${members[0]} />`}
        </div>
      </header>
      <section class=${`room-strip${inTurn || connection ? "" : " visually-hidden"}`} aria-label="Room status">
        <div class="turn-status" ref=${status}>
          ${snapshot.turn && html`<${TurnTitle} turn=${snapshot.turn} members=${members} roomId=${roomId} />`}
        </div>
        <p class="connection" role="status">${connection}</p>
        ${inTurn && membersButton}
      </section>
      <${Feed} roomId=${roomId} snapshot=${snapshot} members=${members} about=${roomKind(room.kind)?.line} onMember=${openMember} onChoose=${member => {
        if (!direct) writeDraft(roomId, text => `@${member.handle} ${text}`);
        focus();
      }} />
      <${ActivityBar} roomId=${roomId} snapshot=${snapshot} members=${members} working=${working}
        messages=${feed?.messages ?? []} />
      <${DraftImage} context=${context} />
      <${Composer} roomId=${roomId} snapshot=${snapshot} context=${context} />
      ${dialog && html`<${RoomDialog} title=${shown ? memberName(shown) : dialog.room ? label : "Members"} onClose=${() => {
        setDialog(null);
        focus();
      }}>
        ${shown ? html`<${MemberCard} member=${shown} working=${working.has(shown.id)} />`
          : dialog.room ? html`<${RoomDetails} room=${room} members=${members} />`
          : html`<${MemberList} members=${members} working=${working} onMember=${openMember} />`}
      </${RoomDialog}>`}
    </main>
    <aside class="room-side" aria-label="Members">
      <h2>Members</h2>
      <${MemberList} members=${members} working=${working} onMember=${openMember} />
    </aside>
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
  provide("composer-extra:room", { id: "room-feed", order: 10, component: GroupPicker });
  // Every entry of turn.js starts a whole-room turn, which one member cannot have.
  groupOnly(turnEntries);
  subscribe(followSnapshots);
  subscribe(followPosts);
  subscribe(followSummaries);
}
