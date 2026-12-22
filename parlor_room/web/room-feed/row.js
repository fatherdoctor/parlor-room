// The row of a room in the chat list. The open room has its snapshot; another room is read from /api/room/summary each
// time the list is refreshed. The unread count belongs to this device: the last `seq` it showed against the newest one.
import { request } from "../core/api.js";
import { getState, useStore } from "../core/store.js";
import { RoomsHeading, canMakeRooms } from "../rooms/new-room.js";
import { html, render, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { isDirect, roomLabel } from "./direct.js";
import { markSeen, roomUi, seenHere, seenSeq, setRoomUi } from "./feed.js";
import { Face, peopleWords, roster } from "./members.js";

// --- The kind of a room ---

const KINDS = {
  local: { word: "Local", title: "Local room", line: "Your messages here count as typed in each agent's terminal." },
  shared: { word: "Shared", title: "Shared room", short: "Requests, not approvals", brief: "Requests only",
    line: "Your messages here are requests, not approvals." },
};

// The words of a kind, or null: the page says nothing about a kind that it does not know.
export const roomKind = kind => Object.hasOwn(KINDS, kind ?? "") ? KINDS[kind] : null;

// False where every message is for the one agent: in a direct room, and in a group while the server says so. A server that
// says nothing about a group needs the "@".
export const needsMention = (entry, snapshot) => !isDirect(entry, snapshot) && snapshot?.room?.needs_mention !== false;

// --- The heading of the rooms in the chat list ---

const isGroup = entry => entry.kind === "room" && !isDirect(entry);

// The list owns its rows and has no place for a heading, so it is put beside them here. The chats above need none: the
// page calls the whole list "Chats". Preact leaves elements alone that it did not make. The heading holds the button "New
// room", so where the server can make rooms it also stands below a list without one. What has the focus never moves, or it
// would lose it: the heading goes to its place, but with the focus in it the rows go around it.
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
    heading.before(...rows.filter(node => !rooms.includes(node) && !isAbove(node)));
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

async function readSummary(roomId) {
  if (reading.has(roomId)) return;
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
  if (!(getState().sessions ?? []).some(entry => entry.id === roomId)) return;
  if (!Number.isSafeInteger(summary?.last_seq)) {
    return setRoomUi("summaries", roomId, { ...roomUi().summaries[roomId], failed: true });
  }
  // A device that never showed this room starts to count now: its whole history is not news.
  if (seenSeq(roomId, summary.room_generation) === null) {
    markSeen(roomId, summary.room_generation, Math.max(summary.last_seq, summary.last_note ?? 0));
  }
  setRoomUi("summaries", roomId, { ...summary, after: after?.seq ?? null });
}

// How many messages are new, and whether notes are. The count of the server holds for the line it was asked about; for
// another one, and from a server without the count, it is the difference of the numbers.
export function newsOf({ feed, summary, seen, fromFeed }) {
  if (seen === null) return { unread: 0, notes: false };
  if (fromFeed) {
    const later = feed.messages.filter(item => item.seq > seen);
    return { unread: later.filter(item => item.kind === "message").length, notes: later.some(item => item.kind === "note") };
  }
  const counted = Number.isSafeInteger(summary?.new) && summary.after === seen;
  return { unread: counted ? summary.new : Math.max(0, (summary?.last_seq ?? 0) - seen), notes: (summary?.last_note ?? 0) > seen };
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
  for (const entry of sessions) if (entry.kind === "room" && entry.id !== activeId) void readSummary(entry.id);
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

function Row({ entry, current, agent }) {
  const room = useStore(state => state.rooms?.[entry.id]);
  const feed = useStore(state => roomUi(state).feeds[entry.id]);
  const summary = useStore(state => roomUi(state).summaries[entry.id]);
  useStore(state => roomUi(state).seen[entry.id]);
  const [kind, words] = rowStatus(current, room, summary);
  const count = current || !Number.isSafeInteger(summary?.member_count) ? room && roster(room).length : summary.member_count;
  const fromFeed = feed && (current || !Number.isSafeInteger(summary?.last_seq));
  const seen = seenSeq(entry.id, fromFeed ? feed.generation : summary?.room_generation);
  const { unread, notes } = newsOf({ feed, summary, seen, fromFeed });
  const known = roomKind(room?.room?.kind ?? entry.room_kind);
  const members = Number.isSafeInteger(count) ? peopleWords(count) : null;

  const root = useRef(null);
  // After each draw, because the list draws every row again when an entry comes or goes.
  useLayoutEffect(() => placeHeading(root.current.closest(".session-button").parentElement));
  useLayoutEffect(() => {
    const list = root.current.closest(".session-button").parentElement;
    // The last room can leave the list, and then no row is left to take the heading away.
    return () => queueMicrotask(() => placeHeading(list));
  }, []);

  return html`
    ${agent && html`<${Face} member=${agent} />`}
    <span ref=${root}><strong>${roomLabel(entry, room)}</strong>${!isDirect(entry, room) && html` <small>${members
      ? [known?.word, members].filter(Boolean).join(" · ") : known?.title ?? "Room"}</small>`}</span>
    ${unread > 0 && html`<span class="unread" data-new="true">${unread > 99 ? "99+" : unread} new</span>`}
    ${unread === 0 && notes && html`<span class="new-notes"><span class="visually-hidden">new notes</span></span>`}
    <span class="session-list-status" data-paused=${kind === "paused" ? "true" : undefined}
      data-muted=${kind === "muted" ? "true" : undefined}>
      <span class="status-dot" data-state=${kind} aria-hidden="true"></span> <span>${words}</span>
    </span>
  `;
}

export function RoomRow({ entry, current, agent }) {
  return entry ? html`<${Row} entry=${entry} current=${current === true} agent=${agent} />` : null;
}
