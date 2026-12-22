// The components of the chat list and of the quick links below it. ui-sessions.js draws them into the rail and the
// drawer. They get everything as props, because a chat's state is still changed in place (see ui-sessions.js) and a
// store hook would miss such a change.
import { useSlot } from "../core/slots.js";
import { useStore } from "../core/store.js";
import { rowClock, rowDate } from "../messages/transcript-view.js";
import { sessionStatus } from "../messages/ui-messages.js";
import { Face } from "../room-feed/members.js";
import { html } from "../vendor/preact-htm.js";
import { canName, openNames, useAgents, useLongPress, useRoomPictures } from "./names.js";

const chatStatusLabels = {
  ready: "Connected", working: "Working", approval: "Waiting for approval",
  offline: "Unreachable", connecting: "Connecting…",
};

// Only the current chat has a stream, so only its own state is live. The others show the last summary.
function rowStatus(entry, state, current) {
  if (current) return sessionStatus(state, entry.label)[0];
  const { summary } = entry;
  if (!summary) return "connecting";
  return sessionStatus({
    connection: "connected", status: summary.status, controls: { active: summary.working },
    pendingCount: summary.pending,
  }, entry.label)[0];
}

function rowTime(entry, state, current) {
  const stamp = (current ? state.lastActivity : null) ?? entry.summary?.lastActivity;
  const date = Number.isSafeInteger(stamp) && stamp > 0 ? new Date(stamp * 1000) : null;
  return date && Number.isFinite(date.getTime()) ? date : null;
}

// What a session's row shows. index.js puts it in the slot `list-row:session`.
export function SessionRow({ entry, state, current, agent }) {
  const kind = rowStatus(entry, state, current);
  const date = rowTime(entry, state, current);
  return html`
    ${agent && html`<${Face} member=${agent} />`}
    <span class="session-name" title=${entry.label}><strong>${entry.label}</strong></span>
    <time class="session-list-time" hidden=${!date} dateTime=${date?.toISOString()}
          title=${date ? rowDate.format(date) : undefined}>${date && rowClock.format(date)}</time>
    <span class="session-list-status">
      <span class="status-dot" data-state=${kind} aria-hidden="true"></span>
      <span>${chatStatusLabels[kind]}</span>
    </span>
  `;
}

// The list owns the button, so every kind of entry is selected in the same way. The components of the entry's
// `list-row:*` slot draw all of its content, the label included. Each one gets `entry` (from /api/sessions), `state`
// (the entry's value in the `chats` slice), `current` (true for the selected entry), `agent` (the icon and the names of
// the one agent that the entry stands for; a room of several has none) and `picture` (what a room of several has instead).
function ListRow({ entry, state, current, agent, picture, onSelect }) {
  const parts = useSlot(entry.kind === "room" ? "list-row:room" : "list-row:session");
  const names = useStore(canName) && agent;
  const { handlers, ended } = useLongPress(names && (() => openNames(entry.id)));
  return html`
    <button type="button" class="session-button" data-session=${entry.id} aria-current=${String(current)}
            title=${names ? "Hold for name and icon" : undefined} onClick=${() => ended() || onSelect(entry.id)} ...${handlers}>
      ${parts.map(Part => html`<${Part} entry=${entry} state=${state} current=${current} agent=${agent}
        picture=${picture} />`)}
    </button>
  `;
}

// The key keeps the button of an entry, and so the focus on it, when the list changes around it. The heading of the rooms is
// put in its place by rooms/index.js (room-feed/row.js, placeHeading). A heading without a row below it is not there.
export function ChatList({ entries, states, activeId, onSelect }) {
  const { byEntry } = useAgents(entries);
  const pictures = useRoomPictures(entries);
  const hasAgents = entries.some(entry => entry.kind !== "room" || entry.form === "direct");
  return [hasAgents && html`<h2 key="agents-heading" class="list-heading" data-group="agents">Agents</h2>`,
    ...entries.map(entry => html`
      <${ListRow} key=${`chat ${entry.id}`} entry=${entry} state=${states.get(entry.id)} current=${entry.id === activeId}
                  agent=${byEntry.get(entry.id)} picture=${pictures.get(entry.id)}
                  onSelect=${onSelect} />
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
