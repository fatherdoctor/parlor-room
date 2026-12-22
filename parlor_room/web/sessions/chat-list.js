// The components of the chat list and of the quick links below it. ui-sessions.js draws them into the rail and the
// drawer. They get everything as props, because a chat's state is still changed in place (see ui-sessions.js) and a
// store hook would miss such a change.
import { useSlot } from "../core/slots.js";
import { listClock, rowDate } from "../messages/transcript-view.js";
import { sessionStatus } from "../messages/ui-messages.js";
import { html } from "../vendor/preact-htm.js";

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
export function SessionRow({ entry, state, current }) {
  const kind = rowStatus(entry, state, current);
  const date = rowTime(entry, state, current);
  // A chat with the name of its provider needs no second line that repeats it.
  const provider = entry.label.trim().toLowerCase() === entry.provider?.toLowerCase() ? null : entry.provider;
  return html`
    <span><strong>${entry.label}</strong>${provider && html`<small>${provider}</small>`}</span>
    <time class="session-list-time" hidden=${!date} dateTime=${date?.toISOString()}
          title=${date ? rowDate.format(date) : undefined}>${date && listClock.format(date)}</time>
    <span class="session-list-status">
      <span class="status-dot" data-state=${kind} aria-hidden="true"></span>
      <span>${chatStatusLabels[kind]}</span>
    </span>
  `;
}

// The list owns the button, so every kind of entry is selected in the same way. The components of the entry's
// `list-row:*` slot draw all of its content, the label included. Each one gets `entry` (from /api/sessions), `state`
// (the entry's value in the `chats` slice) and `current` (true for the selected entry).
function ListRow({ entry, state, current, onSelect }) {
  const parts = useSlot(entry.kind === "room" ? "list-row:room" : "list-row:session");
  return html`
    <button type="button" class="session-button" data-session=${entry.id} aria-current=${String(current)}
            onClick=${() => onSelect(entry.id)}>
      ${parts.map(Part => html`<${Part} entry=${entry} state=${state} current=${current} />`)}
    </button>
  `;
}

// The key keeps the button of an entry, and so the focus on it, when the list changes around it.
export function ChatList({ entries, states, activeId, onSelect }) {
  return entries.map(entry => html`
    <${ListRow} key=${entry.id} entry=${entry} state=${states.get(entry.id)} current=${entry.id === activeId}
                onSelect=${onSelect} />
  `);
}

// The server has checked each link.
export function QuickLinks({ links }) {
  if (!links.length) return null;
  return html`
    <h2>Links</h2>
    ${links.map(({ label, url }) => html`<a href=${url} target="_blank" rel="noopener noreferrer">${label}</a>`)}
  `;
}
