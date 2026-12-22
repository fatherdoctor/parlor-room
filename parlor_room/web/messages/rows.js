// The rows of a session's transcript: a message, a group of tool steps, or a message from or to another session.
import { showToolSteps } from "../settings/settings.js";
import { html, render } from "../vendor/preact-htm.js";
import { Markdown, MessageRow, rowTime } from "./row.js";
import { isToolResult, isToolStep, peerResults } from "./transcript-view.js";

function ActivityItem({ item, tool }) {
  const detail = tool || isToolResult(item);
  const title = detail && typeof item.summary === "string" && item.summary !== item.text ? item.summary : "";
  return html`
    <div class=${`activity-item${activityFailed(item, tool) ? " activity-failed" : ""}`}
      data-activity-id=${String(item.id)}>
      ${title !== "" && html`<p class="activity-title">${title}</p>`}
      <${Markdown} text=${typeof item.text === "string" ? item.text : ""} literal=${detail} />
    </div>
  `;
}

function activityFailed(item, tool) {
  return (tool || isToolResult(item)) && (item.kind === "notice" || item.status === "failed" || item.failed === true);
}

function activityLabel(items, tool) {
  if (tool) {
    const count = new Set(items.map(item => item.call_id ?? item.id)).size;
    return `Ran ${count} tool ${count === 1 ? "call" : "calls"}`;
  }
  const { direction } = items[0];
  return direction === "sent" ? "Sent a message to another session"
    : direction === "received" ? "Received a message from another session" : "Message from another session";
}

function ActivityRow({ items, tool, open }) {
  const failed = items.some(item => activityFailed(item, tool));
  return html`
    <details class=${`activity${failed ? " failed" : ""}`} open=${open}>
      <summary>
        <span class="activity-caret" aria-hidden="true"></span>
        <span class="row-meta">
          ${rowTime(items[0])}
          <span>${activityLabel(items, tool)}</span>
          ${failed && html`<span> · failed</span>`}
        </span>
      </summary>
      <div class="activity-body">
        ${items.map(item => html`<${ActivityItem} item=${item} tool=${tool} />`)}
      </div>
    </details>
  `;
}

// A row the reader opened or closed stays so when the list is built again.
function startsOpen(items, activityStates, tool) {
  const savedStates = items.map(item => activityStates.get(String(item.id))).filter(open => open !== undefined);
  const savedPeer = tool ? undefined : activityStates.get(String(items[0].id));
  return savedPeer ?? (savedStates.length ? savedStates.includes(true) : tool && showToolSteps);
}

// Each row is a Preact root of its own, and the caller puts its node into the list. The list itself is not a root:
// modules that are not converted yet replace its content directly (no access, first setup), and a root there would
// then redraw rows that are no longer in the page.
function draw(row) {
  const host = document.createElement("div");
  render(row, host);
  return host.firstChild;
}

export function eventRows(items, activityStates = new Map()) {
  const rows = [];
  const paired = peerResults(items);
  if (paired.size) {
    const folded = new Set(paired.values());
    items = items.filter(item => !folded.has(item));
  }
  const activity = (group, tool) => draw(html`
    <${ActivityRow} items=${group} tool=${tool} open=${startsOpen(group, activityStates, tool)} />
  `);
  const turnStart = items.findLastIndex(item => item.role === "user" && item.kind !== "peer");
  for (let index = 0; index < items.length;) {
    const currentTurn = index > turnStart;
    const first = items[index++];
    if (isToolStep(first)) {
      const group = [first];
      while (items[index] && isToolStep(items[index])) group.push(items[index++]);
      rows.push(activity(group, true));
    } else if (first.kind === "peer") {
      const result = paired.get(first);
      rows.push(activity(result ? [first, result] : [first], false));
    } else {
      const row = draw(html`<${MessageRow} item=${first} />`);
      // Belongs to the list, not to the message: renderEvents changes it when a later user message arrives.
      row.dataset.currentTurn = String(currentTurn);
      rows.push(row);
    }
  }
  return rows;
}
