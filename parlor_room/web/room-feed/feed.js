// The feed of a room: the messages the page holds, how a snapshot and an earlier page join them, and the list of their
// rows. message.js draws one row.
import { request } from "../core/api.js";
import { me } from "../core/me.js";
import { getState, useStore } from "../core/store.js";
import { currentLook } from "../looks.js";
import { html, useEffect, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { askedBy } from "./asks.js";
import { isOwn, postsOf } from "./outbox.js";
import { Face, memberName, text } from "./members.js";
import { Message, Time, isNote, record, referenceLink } from "./message.js";
import { roomUi, setRoomUi } from "./state.js";

export { Time, referenceLink, roomUi, setRoomUi };

// --- The messages the page holds ---

const cursor = value => Number.isSafeInteger(value) ? value : null;

function validMessages(rows) {
  const known = new Set();
  return (Array.isArray(rows) ? rows : []).filter(item => {
    if (typeof item?.id !== "string" || !Number.isSafeInteger(item.seq) || known.has(item.id)) return false;
    known.add(item.id);
    return true;
  }).sort((a, b) => a.seq - b.seq);
}

// The list after a snapshot. The older messages stay only when the list and the snapshot share a message: else there
// can be a hole between them, and the snapshot replaces the list. "Earlier messages" then reads the hole.
export function joinSnapshot(held, snapshot) {
  const messages = validMessages(snapshot.messages);
  const next = {
    generation: snapshot.room_generation ?? null, source: snapshot.messages, messages,
    // `people` has the label of each account that wrote a message, by account ID.
    earlier: cursor(snapshot.earlier), images: record(snapshot.images), people: record(snapshot.people),
    loading: null, failed: false,
  };
  if (!held || held.generation !== next.generation) return next;
  const live = new Set(messages.map(item => item.seq));
  if (!held.messages.some(item => live.has(item.seq))) return next;
  const older = held.messages.filter(item => item.seq < messages[0].seq);
  const earlier = older.length ? held.earlier : next.earlier;
  return {
    ...next, earlier, messages: [...older, ...messages],
    images: { ...held.images, ...next.images },
    // The older messages keep their names: a snapshot names only the authors of its own messages.
    people: { ...held.people, ...next.people },
    // A page that is on its way still fits when it starts at the same message.
    loading: earlier === held.earlier ? held.loading : null, failed: held.failed,
  };
}

export function joinPage(feed, page) {
  return {
    ...feed, messages: validMessages([...feed.messages, ...validMessages(page.messages)]),
    earlier: cursor(page.earlier),
    images: { ...record(page.images), ...feed.images },
    people: { ...record(page.people), ...feed.people },
    loading: null, failed: false,
  };
}

// The window of older messages around a search result, when the room shows one, and the list that is shown.
export const windowOf = (roomId, state = getState()) => roomUi(state).found[roomId]?.messages ? roomUi(state).found[roomId] : null;
export const shownFeed = (roomId, state = getState()) => windowOf(roomId, state) ?? roomUi(state).feeds[roomId];

// A window from the pages around one hit (search/find.js). `key` says which window it is.
export const windowFeed = (generation, page, key) =>
  joinPage({ generation, key, messages: [], images: {}, people: {} }, page);

export async function loadEarlier(roomId) {
  const part = windowOf(roomId) ? "found" : "feeds";
  const feed = roomUi()[part][roomId];
  if (!feed || feed.earlier === null || feed.loading !== null) return;
  const before = feed.earlier;
  setRoomUi(part, roomId, { ...feed, loading: before, failed: false });
  let page = null;
  try {
    page = await request(`/api/room/history?${new URLSearchParams({ room: roomId, before })}`);
  } catch {
    // Shown beside the button, which stays for another try.
  }
  const current = roomUi()[part][roomId];
  // The list was replaced while the page was on its way, so the page belongs to a list that is gone.
  if (!current || current.generation !== feed.generation || current.loading !== before) return;
  setRoomUi(part, roomId, page ? joinPage(current, page) : { ...current, loading: null, failed: true });
}

// Runs after every write of the store. Joining here and not in the view keeps the list when the view is closed.
export function followSnapshots(state) {
  const rooms = state.rooms ?? {};
  for (const [id, room] of Object.entries(rooms)) {
    const held = roomUi().feeds[id];
    if (Array.isArray(room?.messages) && held?.source !== room.messages) {
      setRoomUi("feeds", id, joinSnapshot(held, room));
    }
    // A window, and one that is still loading, are of one generation of the room.
    const past = roomUi().found[id];
    if (past?.generation !== undefined && Array.isArray(room?.messages)
        && past.generation !== (room.room_generation ?? null)) setRoomUi("found", id, undefined);
  }
  // A room that left the list, or a refused cookie, takes its messages out of the page's memory.
  for (const part of ["feeds", "found"]) {
    for (const id of Object.keys(roomUi()[part])) if (!Object.hasOwn(rooms, id)) setRoomUi(part, id, undefined);
  }
}

// --- What this device has seen ---

const seenKey = roomId => `parlor-room:room-seen:${roomId}`;

function storedSeen(roomId) {
  try {
    const value = JSON.parse(localStorage.getItem(seenKey(roomId)));
    return Number.isSafeInteger(value?.seq) ? value : null;
  } catch {
    return null; // Storage can be turned off. The count then lives as long as the page.
  }
}

// The newest `seq` this device showed, or null when it never showed this room.
export function seenSeq(roomId, generation) {
  const seen = roomUi().seen[roomId] ?? storedSeen(roomId);
  return seen && seen.generation === generation ? seen.seq : null;
}

// A deleted room comes never back, so what this browser keeps for it goes.
export function forgetSeen(roomId) {
  try {
    localStorage.removeItem(seenKey(roomId));
  } catch {
    // As above.
  }
  setRoomUi("seen", roomId, undefined);
}

// The same as { generation, seq } or null, for a question to the server before the page knows the generation.
export const seenHere = roomId => roomUi().seen[roomId] ?? storedSeen(roomId);

export function markSeen(roomId, generation, seq) {
  const known = seenSeq(roomId, generation);
  if (known !== null && known >= seq) return;
  const seen = { generation, seq };
  try {
    localStorage.setItem(seenKey(roomId), JSON.stringify(seen));
  } catch {
    // As above.
  }
  setRoomUi("seen", roomId, seen);
}

export const newestSeq = feed => feed?.messages.at(-1)?.seq ?? 0;

// An acknowledgement ("On it.") stays in the data: the busy sign at the face says as much. So does an entry of a
// kind that this page does not know.
export const isShown = item => item.kind === "message" || item.kind === "notice" || isNote(item);

// --- Date lines between days ---
// Shared with the chat of one agent (messages/ui-messages.js), which draws the same line with dayOf, dayLabel and
// DateLine; neither works out a day twice.

const DAY_LABEL = Object.freeze({ weekday: "long", year: "numeric", month: "numeric", day: "numeric" });
const DAY_STAMP = Object.freeze({ year: "numeric", month: "2-digit", day: "2-digit" });
const defaultDayLabel = new Intl.DateTimeFormat(undefined, DAY_LABEL);

function validDate(stamp) {
  if (!Number.isSafeInteger(stamp) || stamp <= 0) return null;
  const date = new Date(stamp * 1000);
  return Number.isFinite(date.getTime()) ? date : null;
}

// The calendar day of `stamp` (seconds) in `timeZone` (or the device's own zone), as "YYYY-MM-DD", or null.
export function dayOf(stamp, timeZone) {
  const date = validDate(stamp);
  if (!date) return null;
  if (!timeZone) {
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
  }
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", { ...DAY_STAMP, timeZone })
    .formatToParts(date).map(({ type, value }) => [type, value]));
  return `${parts.year}-${parts.month}-${parts.day}`;
}

// The weekday and date in the browser's language (or `locale`), with a four-digit year, e.g. "Wednesday, 12/30/2026".
export function dayLabel(stamp, { locale, timeZone } = {}) {
  const date = validDate(stamp);
  if (!date) return null;
  if (locale === undefined && timeZone === undefined) return defaultDayLabel.format(date);
  return new Intl.DateTimeFormat(locale, { ...DAY_LABEL, ...(timeZone ? { timeZone } : {}) }).format(date);
}

// A sender who left the room still has an identity.
function sameAuthor(before, item) {
  return Boolean(before) && before.role === item.role && item.role !== "system" && before.sender_id === item.sender_id;
}

// The first mention says whom a message is for. Without one, a line to the person is for the person.
function recipientOf(item) {
  const first = Array.isArray(item.mentions) ? item.mentions[0] : null;
  return first ?? (item.to_person === true ? "operator" : null);
}

export function sameGroup(before, item, timeZone) {
  const day = dayOf(before?.timestamp, timeZone);
  return sameAuthor(before, item)
    && day !== null && day === dayOf(item.timestamp, timeZone)
    && Math.abs(item.timestamp - before.timestamp) <= 5 * 60
    && recipientOf(before) === recipientOf(item);
}

// The date line before each shown item, and whether the item continues the group before it.
// Items that `isShown` hides leave no date line and break no group.
export function feedEntries(items, { grouped = true, locale, timeZone } = {}) {
  const shown = (Array.isArray(items) ? items : []).filter(isShown);
  const format = locale === undefined && timeZone === undefined ? undefined : { locale, timeZone };
  let lastDay = null;
  // An unsent post can still stand at the end after newer messages arrive.
  const seen = new Set();
  return shown.map((item, index) => {
    const day = dayOf(item.timestamp, timeZone);
    let dateLine = null;
    if (day !== null && !seen.has(day)) {
      seen.add(day);
      dateLine = {
        id: `date-${day}`,
        day,
        label: dayLabel(item.timestamp, format),
      };
    }
    const before = shown[index - 1];
    const follows = day === lastDay && (grouped
      ? sameGroup(before, item, timeZone)
      : sameAuthor(before, item));
    lastDay = day;
    return { item, dateLine, follows };
  });
}

// --- The list ---

// This close to the end counts as the end: a reader who is there wants to see the next message.
const NEAR_END = 40;
export const atEnd = node => node.scrollHeight - node.scrollTop - node.clientHeight <= NEAR_END;

// Where the reader is: the first message in view and its distance from the top edge.
function placeOf(node) {
  const { top } = node.getBoundingClientRect();
  for (const row of node.querySelectorAll(".message")) {
    const box = row.getBoundingClientRect();
    if (box.bottom > top) return { end: atEnd(node), id: row.dataset.messageId, offset: box.top - top };
  }
  return { end: atEnd(node), id: null };
}

function returnTo(node, place) {
  for (const row of node.querySelectorAll(".message")) {
    if (row.dataset.messageId !== place.id) continue;
    node.scrollTop += row.getBoundingClientRect().top - node.getBoundingClientRect().top - place.offset;
    return;
  }
}

// `onChoose` is null for a person who only reads: the words about writing and the buttons go. `everybody` says that a
// message without a name asks the whole room, while the "@" is still there to name one agent.
function EmptyRoom({ members, about, direct, everybody, onChoose }) {
  const words = !onChoose ? "No messages yet." : direct ? `Every message is for ${memberName(direct)}: no @ is needed.`
    : everybody ? "No messages yet. A message asks every agent here. Name one with @ to ask only that one."
      : "No messages yet. Name a member with @ to ask it for a reply.";
  return html`
    <div class="empty-room">
      <div class="faces" aria-hidden="true">${members.map(member => html`<${Face} key=${member.id} member=${member} />`)}</div>
      ${about && html`<p class="room-line">${about}</p>`}
      <p>${words}</p>
      ${onChoose && html`<div class="choices">
        ${members.filter(member => text(member.handle)).map(member => html`<button type="button" class="secondary"
          key=${member.id} onClick=${() => onChoose(member)}>Write to ${memberName(member)}</button>`)}
      </div>`}
    </div>
  `;
}

// The date line before the first shown message of a day. The inner span hides the text from the accessibility tree so a
// screen reader reads the separator's label once.
export function DateLine({ day, label }) {
  return html`<div class="date-line" role="separator" aria-label=${label} data-day=${day}><span aria-hidden="true">${label}</span></div>`;
}

const NO_POSTS = Object.freeze([]);

// `writes` is false for a person who only reads. `everybody` is true where the "@" is there and no name is needed.
export function Feed({ roomId, snapshot, members, about, direct, grouped, everybody, writes, opens, onMember, onPerson, onChoose }) {
  const feed = useStore(state => shownFeed(roomId, state));
  const account = useStore(state => me(state).account);
  const past = useStore(state => windowOf(roomId, state));
  const note = useStore(state => roomUi(state).found[roomId]?.note);
  // Read below through seenSeq; this line draws again when it moves.
  useStore(state => roomUi(state).seen[roomId]);
  const messages = (feed?.messages ?? []).filter(isShown);
  // The person's messages that the room did not show yet stand at the end. The key of a message is the ID that this page
  // gave it, so the copy of the room takes over its row and nothing is drawn anew.
  // What is on its way stands at the live end, so a window shows none of it.
  const posts = useStore(state => writes && !windowOf(roomId, state) ? postsOf(roomId, state) : NO_POSTS).filter(post => !messages.some(item => item.client_msg_id === post.id));
  const rows = [...messages.map(item => ({ key: isOwn(item) ? item.client_msg_id : item.id, item })),
    ...posts.map(post => ({ key: post.id, post, item: { id: post.id, kind: "message", role: "user", text: post.text,
      sender_id: account ?? "operator", timestamp: post.at,
      mentions: (grouped ? askedBy(post.text, members).named : members).map(member => member.id) } }))];
  // Use the rows in view, so a page, a removed row or a confirmed post can change either neighbor or its day line.
  const entries = feedEntries(rows.map(({ item }) => item), { grouped });
  const scroller = useRef(null);
  const opened = useRef(false);
  const pinned = useRef(true);
  // This runs before Preact changes the rows, so it is the place the reader sees now.
  const place = scroller.current && placeOf(scroller.current);
  // The look can arrive after the messages and make them higher. A reader who was at the end stays there.
  const look = useStore(currentLook);
  const drawnIn = useRef(look);
  // The window that the last draw showed. A reader who leaves a window goes to the live end.
  const shownPast = useRef(null);
  const left = shownPast.current !== null && !past;
  // Earlier messages added above a short list still keep the reader's place rather than jumping to the end.
  const shownSpan = useRef(null);
  const firstSeq = messages[0]?.seq ?? null;
  const lastSeq = messages.at(-1)?.seq ?? null;
  const prepended = !past && !left && Boolean(shownSpan.current) && feed?.generation === shownSpan.current.generation
    && firstSeq !== null && shownSpan.current.first !== null && firstSeq < shownSpan.current.first
    && lastSeq === shownSpan.current.last;
  const follow = !prepended && (left || !opened.current || !place || place.end || (pinned.current && drawnIn.current !== look));
  const seen = feed ? seenSeq(roomId, feed.generation) : null;
  const arrivals = past || follow || seen === null ? 0 : messages.filter(item => item.seq > seen && !isNote(item)).length;

  function settle() {
    if (!scroller.current) return; // A scroll event can arrive after the person left the room.
    // The end of a window is not the end of the talk: nothing there is seen.
    pinned.current = !past && atEnd(scroller.current);
    if (pinned.current && feed) markSeen(roomId, feed.generation, newestSeq(feed));
  }

  function toEnd() {
    scroller.current.scrollTop = scroller.current.scrollHeight;
    settle();
  }

  // The person's own message is always in sight at the moment it is sent.
  const newest = posts.at(-1)?.id;
  const sentHere = useRef(newest);

  useLayoutEffect(() => {
    drawnIn.current = look;
    const before = shownPast.current;
    shownPast.current = past;
    if (!feed) return;
    shownSpan.current = past ? null : { generation: feed.generation, first: firstSeq, last: lastSeq };
    opened.current = true;
    const sent = newest !== undefined && newest !== sentHere.current;
    sentHere.current = newest ?? sentHere.current;
    if (past) {
      // A new window stays where it is, for search/open.js to go to its message.
      pinned.current = false;
      if (before?.key === past.key && place) returnTo(scroller.current, place);
      return;
    }
    if (follow || sent) return toEnd();
    returnTo(scroller.current, place);
    settle();
  });

  // The phone keyboard and a growing text field make the feed shorter. A reader at the end stays there.
  useEffect(() => {
    const node = scroller.current;
    const observer = new ResizeObserver(() => {
      if (pinned.current) node.scrollTop = node.scrollHeight;
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  // role=log would read each row aloud. Only the arrival line speaks.
  return html`
    <section class="feed" role="log" aria-live="off" aria-label="Messages" tabindex="0" ref=${scroller} onScroll=${settle}>
      ${feed && feed.earlier !== null && html`<div class="actions">
        <button type="button" class="earlier secondary" disabled=${feed.loading !== null}
          onClick=${() => loadEarlier(roomId)}>${feed.loading !== null ? "Loading…" : "Earlier messages"}</button>
        ${feed.failed && html`<p role="status">Could not load earlier messages. Try again.</p>`}
      </div>`}
      ${feed && !rows.length && html`<${EmptyRoom} members=${members} about=${about} direct=${direct}
        everybody=${everybody} onChoose=${onChoose} />`}
      ${feed && rows.flatMap(({ key, item, post }, index) => {
        const { dateLine, follows } = entries[index];
        const row = html`<${Message} key=${key} item=${item} post=${post} feed=${feed}
          follows=${follows} continuation=${grouped && follows}
          members=${members} snapshot=${snapshot} roomId=${roomId} direct=${direct} opens=${opens}
          onMember=${onMember} onPerson=${onPerson} />`;
        return dateLine ? [html`<${DateLine} key=${dateLine.id} day=${dateLine.day} label=${dateLine.label} />`, row] : [row];
      })}
      <div class="new-line" role="status" data-new=${arrivals ? "true" : undefined} key="new-line">
        ${note && html`<p class="found-note">${note}</p>`}
        ${past && html`<button type="button" class="secondary newest" onClick=${() => {
          setRoomUi("found", roomId, undefined);
          scroller.current.focus({ preventScroll: true });
        }}>Newest messages</button>`}
        ${arrivals > 0 && html`<button type="button" class="primary" onClick=${() => {
          toEnd();
          scroller.current.focus({ preventScroll: true });
        }}>${arrivals === 1 ? "1 new message" : `${arrivals} new messages`} <span aria-hidden="true">↓</span></button>`}
      </div>
    </section>
  `;
}
