// The row of a room in the chat list. The open room has its snapshot; another room is read from /api/room/summary each
// time the list is refreshed. The unread count belongs to this device: the last `seq` it showed against the newest one.
import { request } from "../core/api.js";
import { getState, useStore } from "../core/store.js";
import { html } from "../vendor/preact-htm.js";
import { markSeen, newestSeq, roomUi, roster, seenSeq, setRoomUi } from "./feed.js";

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
  return html`
    <span><strong>${entry.label}</strong> <small>${Number.isSafeInteger(count)
      ? `${count} ${count === 1 ? "member" : "members"}` : "Room"}</small></span>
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
