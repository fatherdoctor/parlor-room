// The row of a room in the chat list. The open room has its snapshot; another room is read from /api/room/summary each
// time the list is refreshed. What is new belongs to this device: it is what came after the last `seq` that it showed. A
// number counts the lines for the person; other new talk has a dot.
import { request } from "../core/api.js";
import { getState, useStore } from "../core/store.js";
import { rowClock, rowDate } from "../messages/transcript-view.js";
import { rowFrame } from "../lib/list-row.js";
import { RoomsHeading, canMakeRooms } from "../rooms/new-room.js";
import { html, render, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { isDirect, roomLabel } from "./direct.js";
import { markSeen, roomUi, seenHere, seenSeq, setRoomUi } from "./feed.js";
import { Face, agentsWords, roster } from "./members.js";
import { News } from "./news.js";

// --- The kind of a room ---

const KINDS = {
  local: { word: "Local", title: "Local room", line: "Your messages here count as typed in each agent's terminal." },
  shared: { word: "Shared", title: "Shared room", short: "Requests, not approvals", brief: "Requests only",
    line: "Your messages here are requests, not approvals." },
};

// The words of a kind, or null: the page says nothing about a kind that it does not know.
export const roomKind = kind => Object.hasOwn(KINDS, kind ?? "") ? KINDS[kind] : null;

// False where a message without a name asks somebody: in a direct room, in a group of one agent, and in a group whose
// owner chose that such a message wakes everybody. The server says `needs_mention: false` then, as for one agent. A
// server that says nothing about a group needs the "@".
export const needsMention = (entry, snapshot) => !isDirect(entry, snapshot) && snapshot?.room?.needs_mention !== false;

// Whether there is somebody to pick with the "@": not in a direct room, and a name is needed, or the room has more
// members, and then a message without a name wakes all of them.
export const takesMention = (entry, snapshot) => !isDirect(entry, snapshot)
  && (needsMention(entry, snapshot) || roster(snapshot).length > 1);

// --- The heading of the rooms in the chat list ---

const isGroup = entry => entry.kind === "room" && !isDirect(entry);

// The list draws its rows and the heading "Agents" above them (sessions/chat-list.js). The heading of the rooms is put beside
// them here. Preact leaves elements alone that it did not make. The heading holds the button "New
// room", so where the server can make rooms it also stands below a list without one. What has the focus never moves, or it
// would lose it: the heading goes to its place, but with the focus in it the others go around it.
export function placeHeading(list) {
  const groups = new Set((getState().sessions ?? []).filter(isGroup).map(({ id }) => id));
  const rows = [...list.children].filter(node => node.dataset.session !== undefined);
  const rooms = rows.filter(node => groups.has(node.dataset.session));
  let heading = [...list.children].find(node => node.dataset.group === "rooms");
  if (!rooms.length && !canMakeRooms()) {
    if (!heading) return;
    render(null, heading);
    heading.remove();
    return;
  }
  if (heading?.contains(document.activeElement)) {
    const place = [...list.children];
    const isAbove = node => place.indexOf(node) < place.indexOf(heading);
    heading.before(...place.filter(node => node !== heading && !rooms.includes(node) && !isAbove(node)));
    heading.after(...rooms.filter(isAbove));
    return;
  }
  const next = rooms[0] ?? null;
  if (!heading) {
    heading = document.createElement("h2");
    heading.className = "list-heading";
    heading.dataset.group = "rooms";
    render(html`<${RoomsHeading} />`, heading);
  } else if (heading.nextElementSibling === next) return;
  list.insertBefore(heading, next);
}

// --- The summaries of the rooms that are not open ---

const reading = new Set();
// The rooms that were asked for while a read of them ran. The value is true when the open room needs the answer.
const waiting = new Map();

// One read more follows a read that others waited for. After a failed one it follows only for the open room that needs its
// time: that room asks once, so a server that keeps failing gets no loop. A question of the list has its next refresh.
async function readSummary(roomId, needed = false) {
  if (reading.has(roomId)) {
    waiting.set(roomId, needed || waiting.get(roomId) === true);
    return;
  }
  reading.add(roomId);
  let summary = null;
  // The server counts what is new after the last line that this device showed: the page does not know which are notes.
  const after = seenHere(roomId);
  try {
    summary = await request(`/api/room/summary?${new URLSearchParams({ room: roomId, ...(after ? { after: after.seq } : {}) })}`);
  } catch {
    // The row says that the room cannot be reached; the next refresh tries again.
  } finally {
    reading.delete(roomId);
  }
  const asked = waiting.get(roomId);
  waiting.delete(roomId);
  if (!(getState().sessions ?? []).some(entry => entry.id === roomId)) return;
  if (!Number.isSafeInteger(summary?.last_seq)) {
    setRoomUi("summaries", roomId, { ...roomUi().summaries[roomId], failed: true });
    if (asked === true) void readSummary(roomId);
    return;
  }
  // A device that never showed this room starts to count now: its whole history is not news.
  if (seenSeq(roomId, summary.room_generation) === null) {
    markSeen(roomId, summary.room_generation, Math.max(summary.last_seq, summary.last_note ?? 0));
  }
  setRoomUi("summaries", roomId, { ...summary, after: after?.seq ?? null });
  if (asked !== undefined) void readSummary(roomId);
}

// `forYou`, the number of new lines that go to the person, and `other`, whether there is other new talk or a new note.
// The counts of the server hold for the line it was asked about. For another one, and from a server without them, the
// difference of the numbers says that something is new, and there is no number.
export function newsOf({ feed, summary, seen, fromFeed }) {
  if (seen === null) return { forYou: 0, other: false };
  if (fromFeed) {
    const later = feed.messages.filter(item => item.seq > seen);
    return { forYou: later.filter(item => item.to_person === true).length,
      other: later.some(item => item.to_person !== true && (item.kind === "message" || item.kind === "note")) };
  }
  const counted = summary?.after === seen;
  const forYou = counted && Number.isSafeInteger(summary.new_to_person) ? summary.new_to_person : 0;
  const messages = counted && Number.isSafeInteger(summary.new) ? summary.new : Math.max(0, (summary?.last_seq ?? 0) - seen);
  return { forYou, other: messages > 0 || (summary?.last_note ?? 0) > seen };
}

let listed = null;

// Runs after every write of the store. The list is a new array after each refresh, every 10 seconds.
export function followSummaries({ sessions = [], activeId = null }) {
  if (sessions === listed) return;
  listed = sessions;
  // The server lists the rooms in the order of its configuration, and a direct room can stand after the group room.
  // The new array is put in order here, before the list draws it, so the heading has all of its rows below it. The
  // sort is stable and changes no entry.
  sessions.sort((a, b) => isGroup(a) - isGroup(b));
  const { feeds, summaries } = roomUi();
  for (const { id, kind } of sessions) {
    // The open room is asked again while its time is missing, because the first answer can have failed.
    if (kind === "room" && (id !== activeId || lacksTalk(feeds[id], summaries[id]))) void readSummary(id);
  }
}

const CONNECTIONS = {
  connected: ["ready", "Connected"], connecting: ["connecting", "Connecting…"],
  stalled: ["offline", "Unreachable"], disconnected: ["offline", "Unreachable"],
};

function rowStatus(current, room, summary) {
  if (current && room?.connection !== "connected") return CONNECTIONS[room?.connection] ?? CONNECTIONS.connecting;
  if (!current && !summary) return CONNECTIONS.connecting;
  if (!current && summary.failed) return CONNECTIONS.disconnected;
  if (current ? room.policy?.paused === true : summary.paused === true) return ["paused", "Paused"];
  if (!current && summary.muted === true) return ["muted", "Muted"];
  return CONNECTIONS.connected;
}

const newestOf = (feed, fits) => feed?.messages.filter(fits).at(-1);
const isTalk = item => item.kind === "message";

// The time of the newest message in seconds, or null. The feed of a room that was open can be newer than the last summary,
// and the other way round, so the one that has the newer line counts: the time does not jump when the room is opened or left.
// The numbers of the lines say which one it is, because a clock can be set back. Two generations are two rooms, and then
// only the one in view counts.
export function talkedAt(feed, summary, current) {
  const inFeed = newestOf(feed, isTalk)?.timestamp;
  const read = summary?.last_at;
  const other = feed && summary?.room_generation && summary.room_generation !== feed.generation;
  // `last_seq` counts every line that is no note, so the feed is asked for the same.
  const later = (summary?.last_seq ?? -1) > (newestOf(feed, item => item.kind !== "note")?.seq ?? -1);
  const times = other ? [current ? inFeed : read] : later ? [read, inFeed] : [inFeed, read];
  return times.find(time => Number.isSafeInteger(time) && time > 0) ?? null;
}

// The list reads no summary of the open room. Its feed can begin after the newest message, when many other lines followed
// it, and then only the server knows the time. A summary that ends before the feed begins does not know it either: a
// message can stand between the two.
function lacksTalk(feed, summary) {
  if (!feed || feed.earlier === null || newestOf(feed, isTalk)) return false;
  if (summary?.room_generation !== feed.generation) return true;
  return Math.max(summary.last_seq ?? 0, summary.last_note ?? 0) < (feed.messages[0]?.seq ?? 0) - 1;
}

// `picture` is { face, color } of a group room, and `agent` the member of a direct one.
function Row({ entry, current, agent, picture }) {
  const room = useStore(state => state.rooms?.[entry.id]);
  const feed = useStore(state => roomUi(state).feeds[entry.id]);
  const summary = useStore(state => roomUi(state).summaries[entry.id]);
  useStore(state => roomUi(state).seen[entry.id]);
  const [kind, words] = rowStatus(current, room, summary);
  const count = current || !Number.isSafeInteger(summary?.member_count) ? room && roster(room).length : summary.member_count;
  const fromFeed = feed && (current || !Number.isSafeInteger(summary?.last_seq));
  const seen = seenSeq(entry.id, fromFeed ? feed.generation : summary?.room_generation);
  const news = newsOf({ feed, summary, seen, fromFeed });
  const known = roomKind(room?.room?.kind ?? entry.room_kind);
  // A direct room is a chat with one agent, and its state says enough. A local room says nothing of its kind, as in its head.
  const detail = isDirect(entry, room) ? ""
    : [known?.short && known.word, Number.isSafeInteger(count) && agentsWords(count)].filter(Boolean).join(" · ");
  const label = roomLabel(entry, room);
  const stamp = talkedAt(feed, summary, current);
  const date = stamp === null ? null : new Date(stamp * 1000);
  const asks = current && lacksTalk(feed, summary);
  useLayoutEffect(() => { if (asks) void readSummary(entry.id, true); }, [asks]);

  const root = useRef(null);
  // After each draw, because the list draws every row again when an entry comes or goes.
  const listOf = () => rowFrame(root.current.closest(".session-button")).parentElement;
  useLayoutEffect(() => placeHeading(listOf()));
  useLayoutEffect(() => {
    const list = listOf();
    // The last room can leave the list, and then no row is left to take the heading away.
    return () => queueMicrotask(() => placeHeading(list));
  }, []);

  return html`
    <${Face} member=${agent ?? picture} />
    <span class="session-name" title=${label} ref=${root}><strong>${label}</strong></span>
    <span class="session-list-status" data-paused=${kind === "paused" ? "true" : undefined}
      data-muted=${kind === "muted" ? "true" : undefined}>
      <span class="status-dot" data-state=${kind} role="img" aria-label=${words}></span>
      ${detail ? html`
        <span class="room-list-line"><span aria-hidden="true">${`${words} · ${detail}`}</span><span
          class="visually-hidden">${detail}</span></span>
        <span class="state-word room-list-state" aria-hidden="true">${words}</span>
      ` : html`<span class="state-word" aria-hidden="true">${words}</span>`}
      <span class="time-sep" hidden=${!date} aria-hidden="true">·</span>
      <time class="session-list-time" hidden=${!date} dateTime=${date?.toISOString()}
        title=${date ? rowDate.format(date) : undefined}>${date && rowClock.format(date)}</time>
    </span>
    <${News} ...${news} />
  `;
}

export function RoomRow({ entry, current, agent, picture }) {
  return entry ? html`<${Row} entry=${entry} current=${current === true} agent=${agent} picture=${picture} />` : null;
}
