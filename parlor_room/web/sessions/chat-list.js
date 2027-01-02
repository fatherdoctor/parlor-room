// The components of the chat list and of the quick links below it. ui-sessions.js draws them into the rail and the
// drawer. They get everything as props, because a chat's state is still changed in place (see ui-sessions.js) and a
// store hook would miss such a change.
import { useSlot } from "../core/slots.js";
import { useStore } from "../core/store.js";
import { rowClock, rowDate } from "../messages/transcript-view.js";
import { sessionStatus } from "../messages/ui-messages.js";
import { Face } from "../room-feed/members.js";
import { News } from "../room-feed/news.js";
import { RowShelf } from "../trophies/shelf.js";
import { html } from "../vendor/preact-htm.js";
import { adjacentMove, roomGroup, useRowGesture } from "./arrange.js";
import { canName, openNames, useAgents, useRoomPictures } from "./names.js";
import { unseen } from "./seen.js";

const chatStatusLabels = {
  ready: "Connected", working: "Working", approval: "Waiting for approval",
  offline: "Unreachable", connecting: "Connecting…",
};

// The word of the state, beside the dot for the eye and on the dot for a screen reader. A session that is away has a word
// of its own; its reason stands in the conversation.
function statusWord([kind, text]) {
  if (kind === "connecting" && text.startsWith("Reconnecting")) return "Reconnecting…";
  // The stream is open and the computer is there, so "Connecting…" would name the wrong wait.
  if (kind === "connecting" && text === "Waiting for remote session") return text;
  if (kind === "offline" && text.includes("did not come back")) return "Did not come back";
  if (kind === "offline" && text === "Not connected") return text;
  // The agent still takes messages, so "Unreachable" would be wrong. A turn or an approval keeps its own word first: the
  // two have the same color of dot.
  if (text.startsWith("This Codex version is not supported yet.")) {
    return kind === "offline" ? "Version not supported" : `${chatStatusLabels[kind]} · Version not supported`;
  }
  return chatStatusLabels[kind];
}

// The kind and the text of `sessionStatus`. Only the current chat has a stream, so only its own state is live. The
// others show the last summary.
function rowStatus(entry, state, current) {
  // The status of the stream before stands in the state until the first snapshot, so it says nothing yet.
  if (entry.host?.state === "connected" && current && state?.connection === "connecting") return sessionStatus(state, entry.label);
  if (entry.host && (entry.host.state !== "connected" || (current && state?.connection !== "connected"))) {
    return ["offline", "Not connected"];
  }
  if (entry.host && (current ? state?.status : entry.summary?.status) === "Remote host disconnected") return ["offline", "Not connected"];
  if (current) return sessionStatus(state, entry.label);
  const { summary } = entry;
  if (!summary) return ["connecting", chatStatusLabels.connecting];
  return sessionStatus({
    connection: "connected", status: summary.status, controls: { active: summary.working },
    pendingCount: summary.pending,
  }, entry.label);
}

function rowTime(entry, state, current) {
  const stamp = (current ? state.lastActivity : null) ?? entry.summary?.lastActivity;
  const date = Number.isSafeInteger(stamp) && stamp > 0 ? new Date(stamp * 1000) : null;
  return date && Number.isFinite(date.getTime()) ? date : null;
}

// What a session's row shows. index.js puts it in the slot `list-row:session`.
// The name holds the first line alone; the second line holds the dot with the word that it carries as its text for a
// screen reader, then the time of the last activity (sessions.css). A long word ends with "…" before the time, so the
// time keeps its place beside an unread number.
export function SessionRow({ entry, state, current, agent }) {
  const status = rowStatus(entry, state, current);
  const word = statusWord(status);
  const date = rowTime(entry, state, current);
  return html`
    ${agent && html`<${Face} member=${agent} />`}
    <span class="session-name" title=${entry.label}><strong>${entry.label}</strong></span>
    ${entry.host && html`<span class="session-host" title=${entry.host.label}>on ${typeof entry.host.label === "string" && entry.host.label || "Remote computer"}</span>`}
    <span class="session-list-status">
      <span class="status-dot" data-state=${status[0]} role="img" aria-label=${word}></span>
      <span class="state-word" aria-hidden="true">${word}</span>
      <span class="time-sep" hidden=${!date} aria-hidden="true">·</span>
      <time class="session-list-time" hidden=${!date} dateTime=${date?.toISOString()}
            title=${date ? rowDate.format(date) : undefined}>${date && rowClock.format(date)}</time>
    </span>
    <${News} forYou=${unseen(entry)} />
  `;
}

// The list owns the button, so every kind of entry is selected in the same way. The components of the entry's
// `list-row:*` slot draw all of its content, the label included. Each one gets `entry` (from /api/sessions), `state`
// (the entry's value in the `chats` slice), `current` (true for the selected entry), `agent` (the icon and the names of
// the one agent that the entry stands for; a room of several has none) and `picture` (what a room of several has instead).
function ListRow({ entry, state, current, agent, picture, entries, onSelect, onMove }) {
  const parts = useSlot(entry.kind === "room" ? "list-row:room" : "list-row:session");
  const canArrange = useStore(canName) && !entry.host;
  const names = canArrange && agent;
  const move = canArrange ? before => onMove(entry.id, before) : null;
  const handlers = useRowGesture(names ? () => openNames(entry.id) : null, move);
  const keyMove = event => {
    if (!move || !event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    const before = adjacentMove(entries.filter(row => !row.host), entry.id, event.key === "ArrowUp" ? -1 : 1);
    if (before !== undefined) move(before);
  };
  const button = html`
    <button type="button" class="session-button" data-session=${entry.id} aria-current=${String(current)}
            data-order-group=${entry.host ? undefined : String(roomGroup(entry))} aria-keyshortcuts=${move ? "Alt+ArrowUp Alt+ArrowDown" : undefined}
            onKeyDown=${keyMove} onClick=${() => onSelect(entry.id)} ...${handlers}>
      ${parts.map(Part => html`<${Part} entry=${entry} state=${state} current=${current} agent=${agent}
        picture=${picture} />`)}
    </button>
  `;
  return [button, html`<${RowShelf} entry=${entry} />`];
}

// The key keeps the button of an entry, and so the focus on it, when the list changes around it. The heading of the rooms is
// put in its place by rooms/index.js (room-feed/row.js, placeHeading). A heading without a row below it is not there.
export function ChatList({ entries, states, activeId, onSelect, onMove }) {
  const { byEntry } = useAgents(entries);
  const pictures = useRoomPictures(entries);
  const notice = useStore(state => state["ui.orderNotice"]);
  const hasAgents = entries.some(entry => !roomGroup(entry));
  const grouped = [...entries.filter(entry => !roomGroup(entry)), ...entries.filter(roomGroup)];
  return [html`<p key="order-note" role="status" class=${notice.failed ? "order-note" : "visually-hidden"}>${notice.text}</p>`,
    hasAgents && html`<h2 key="agents-heading" class="list-heading" data-group="agents">Agents</h2>`,
    ...grouped.map(entry => html`
      <${ListRow} key=${`chat ${entry.id}`} entry=${entry} state=${states.get(entry.id)} current=${entry.id === activeId}
                  agent=${byEntry.get(entry.id)} picture=${pictures.get(entry.id)}
                  entries=${grouped} onSelect=${onSelect} onMove=${onMove} />
    `)];
}

// The server has checked each link.
export function QuickLinks({ links }) {
  if (!links.length) return null;
  return html`
    <h2>Links</h2>
    ${links.map(({ label, url }) => html`<a href=${url} target="_blank" rel="noopener noreferrer">${label}</a>`)}
  `;
}
