// The row of a room in the chat list. The open room has its snapshot; another room is read from /api/room/summary each
// time the list is refreshed. The unread count belongs to this device: the last `seq` it showed against the newest one.
import { request } from "../core/api.js";
import { getState, useStore } from "../core/store.js";
import { html, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { isDirect, roomLabel } from "./direct.js";
import { markSeen, newestSeq, seenSeq } from "./feed.js";
import { peopleWords, roster } from "./members.js";
import { roomUi, setRoomUi } from "./ui-state.js";

// --- The kind of a room ---

const KINDS = {
  local: { word: "Local", title: "Local room", line: "Your messages here count as typed in each agent's terminal." },
  shared: { word: "Shared", title: "Shared room", short: "Requests, not approvals",
    line: "Your messages here are requests, not approvals." },
};

// The words of a kind, or null: the page says nothing about a kind that it does not know.
export const roomKind = kind => Object.hasOwn(KINDS, kind ?? "") ? KINDS[kind] : null;

// --- The two headings of the chat list ---

const isGroup = entry => entry.kind === "room" && !isDirect(entry);
const HEADINGS = [["chats", "Chats", entry => !isGroup(entry)], ["rooms", "Rooms", isGroup]];

// The list owns its rows and has no place for a heading, so the rooms' rows put the headings beside them. Only a
// heading ever moves here: a row that moves would lose the focus. Preact leaves elements alone that it did not make.
// A list without a room stays as it is.
function placeHeadings(list) {
  const { sessions = [] } = getState();
  const rooms = sessions.some(entry => entry.kind === "room");
  for (const [group, words, belongs] of HEADINGS) {
    const first = rooms ? sessions.find(belongs) : undefined;
    const row = first && [...list.children].find(node => node.dataset.session === first.id);
    let heading = [...list.children].find(node => node.dataset.group === group);
    if (!row) {
      heading?.remove();
      continue;
    }
    if (!heading) {
      heading = document.createElement("h2");
      heading.className = "list-heading";
      heading.dataset.group = group;
      heading.textContent = words;
    }
    if (heading.nextElementSibling !== row) list.insertBefore(heading, row);
  }
}

// --- The summaries of the rooms that are not open ---

const reading = new Set();

async function readSummary(roomId) {
  if (reading.has(roomId)) return;
  reading.add(roomId);
  let summary = null;
  try {
    summary = await request(`/api/room/summary?room=${encodeURIComponent(roomId)}`);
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
  if (seenSeq(roomId, summary.room_generation) === null) markSeen(roomId, summary.room_generation, summary.last_seq);
  setRoomUi("summaries", roomId, summary);
}

let listed = null;

// Runs after every write of the store. The list is a new array after each refresh, every 10 seconds.
export function followSummaries({ sessions = [], activeId = null }) {
  if (sessions === listed) return;
  listed = sessions;
  // The server lists the rooms in the order of its configuration, and a direct room can stand after the group room.
  // The new array is put in order here, before the list draws it, so each heading has all of its rows below it. The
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

function Row({ entry, current }) {
  const room = useStore(state => state.rooms?.[entry.id]);
  const feed = useStore(state => roomUi(state).feeds[entry.id]);
  const summary = useStore(state => roomUi(state).summaries[entry.id]);
  useStore(state => roomUi(state).seen[entry.id]);
  const [kind, words] = rowStatus(current, room, summary);
  const count = current || !Number.isSafeInteger(summary?.member_count) ? room && roster(room).length : summary.member_count;
  const fromFeed = feed && (current || !Number.isSafeInteger(summary?.last_seq));
  const newest = fromFeed ? newestSeq(feed) : summary?.last_seq ?? 0;
  const seen = seenSeq(entry.id, fromFeed ? feed.generation : summary?.room_generation);
  const unread = seen === null ? 0 : Math.max(0, newest - seen);
  const known = roomKind(room?.room?.kind ?? entry.room_kind);
  const members = Number.isSafeInteger(count) ? peopleWords(count) : null;

  const root = useRef(null);
  // After each draw, because the list draws every row again when an entry comes or goes.
  useLayoutEffect(() => placeHeadings(root.current.closest(".session-button").parentElement));
  useLayoutEffect(() => {
    const list = root.current.closest(".session-button").parentElement;
    // The last room can leave the list, and then no row is left to take the headings away.
    return () => queueMicrotask(() => placeHeadings(list));
  }, []);

  return html`
    <span ref=${root}><strong>${roomLabel(entry, room)}</strong> <small>${members
      ? [known?.word, members].filter(Boolean).join(" · ") : known?.title ?? "Room"}</small></span>
    ${unread > 0 && html`<span class="unread" data-new="true">${unread > 99 ? "99+" : unread} new</span>`}
    <span class="session-list-status" data-paused=${kind === "paused" ? "true" : undefined}
      data-muted=${kind === "muted" ? "true" : undefined}>
      <span class="status-dot" data-state=${kind} aria-hidden="true"></span> <span>${words}</span>
    </span>
  `;
}

export function RoomRow({ entry, current }) {
  return entry ? html`<${Row} entry=${entry} current=${current === true} />` : null;
}
