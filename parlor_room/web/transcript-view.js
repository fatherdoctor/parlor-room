import { renderMarkdown } from "./markdown.js";
import { showToolSteps } from "./settings.js";

function textElement(tag, text, className = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

export function isToolStep(item) {
  return item.kind === "tool" || (item.kind === "notice" && item.role === "system"
    && /^Tool (?:step failed|failed|declined)\b/.test(item.text));
}

function isPeerSend(item) {
  return item.kind === "peer" && item.direction === "sent";
}

function isToolResult(item) {
  return isToolStep(item) && item.tool_result === true;
}

function peerCallId(item) {
  return (isPeerSend(item) || isToolResult(item)) && typeof item.call_id === "string" && item.call_id
    ? item.call_id : null;
}

export function hasPeerResultChanges(previous, added) {
  // A repeat can invalidate an existing match, just as a late result can complete one.
  const calls = new Set(added.map(peerCallId).filter(Boolean));
  return calls.size > 0 && previous.some(item => calls.has(peerCallId(item)));
}

function peerResults(items) {
  const sends = new Map(), results = new Map();
  for (const [index, item] of items.entries()) {
    const id = peerCallId(item);
    if (id === null) continue;
    const matches = isPeerSend(item) ? sends : results;
    matches.set(id, matches.has(id) ? null : index);
  }
  const paired = new Map();
  for (const [id, from] of sends) {
    const to = results.get(id);
    if (from !== null && Number.isInteger(to) && to > from) paired.set(items[from], items[to]);
  }
  return paired;
}

export const rowClock = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
export const rowDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function elapsedLabel(seconds) {
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60) % 60;
  const remainder = String(seconds % 60).padStart(2, "0");
  if (seconds < 3600) return `${minutes}m ${remainder}s`;
  return `${Math.floor(seconds / 3600)}h ${String(minutes).padStart(2, "0")}m ${remainder}s`;
}

function rowTimestamp(item) {
  if (!Number.isSafeInteger(item.timestamp) || item.timestamp <= 0) return null;
  const date = new Date(item.timestamp * 1000);
  if (!Number.isFinite(date.getTime())) return null;
  const turnStart = item.time_source === "turn_start";
  const stamp = textElement("time", (turnStart ? "~" : "") + rowClock.format(date), "row-time");
  stamp.dateTime = date.toISOString();
  stamp.title = (turnStart ? "Turn started " : "") + rowDate.format(date);
  return stamp;
}

function transcriptRow(item, currentTurn = false) {
  const text = typeof item.text === "string" ? item.text : "";
  const role = item.role === "user" || item.role === "assistant" ? item.role : "system";
  const row = document.createElement("article");
  row.className = `message ${role}`;
  row.dataset.currentTurn = String(currentTurn);
  const stamp = rowTimestamp(item);
  const duration = role === "assistant" && Number.isFinite(item.duration_seconds)
    && item.duration_seconds >= 0 && item.duration_seconds <= Number.MAX_SAFE_INTEGER
    ? `Worked for ${elapsedLabel(Math.floor(item.duration_seconds))}` : null;
  if (stamp || duration) {
    const heading = textElement("p", "", "row-meta");
    if (stamp) heading.append(stamp);
    if (duration) heading.append(textElement("span", `${stamp ? " · " : ""}${duration}`));
    row.append(heading);
  }
  const content = role === "system" ? textElement("p", text, "copy system-copy") : renderMarkdown(text);
  row.dataset.rawText = text;
  row.append(content);
  if (role === "assistant") row.append(replyActions());
  return row;
}

// Copy and read aloud work in the browser alone; one listener on the conversation handles
// them (initReplyActions), so the rows hold no handlers.
function replyActions() {
  const actions = textElement("div", "", "reply-actions");
  for (const [action, label] of [["copy", "Copy"], ["speak", "Read aloud"]]) {
    const button = textElement("button", "", `icon-button reply-${action}`);
    button.type = "button";
    button.dataset.action = action;
    button.title = label;
    button.append(textElement("span", label, "visually-hidden"));
    actions.append(button);
  }
  return actions;
}

function activityRow(items, activityStates, tool) {
  const first = items[0];
  const group = document.createElement("details");
  group.className = "activity";
  const savedStates = items.map(item => activityStates.get(String(item.id))).filter(open => open !== undefined);
  const savedPeer = tool ? undefined : activityStates.get(String(first.id));
  group.open = savedPeer ?? (savedStates.length ? savedStates.includes(true) : tool && showToolSteps);
  const summary = textElement("summary", "");
  const caret = textElement("span", "", "activity-caret");
  caret.setAttribute("aria-hidden", "true");
  const meta = textElement("span", "", "row-meta");
  const stamp = rowTimestamp(first);
  if (stamp) meta.append(stamp);
  const callCount = tool ? new Set(items.map(item => item.call_id ?? item.id)).size : 0;
  const peerLabel = first.direction === "sent" ? "Sent a message to another session"
    : first.direction === "received" ? "Received a message from another session" : "Message from another session";
  const label = tool ? `Ran ${callCount} tool ${callCount === 1 ? "call" : "calls"}`
    : peerLabel;
  meta.append(textElement("span", `${stamp ? " · " : ""}${label}`));
  summary.append(caret, meta);
  const body = textElement("div", "", "activity-body");
  let failed = false;
  for (const item of items) {
    const toolDetail = tool || isToolResult(item);
    const entry = textElement("div", "", "activity-item");
    entry.dataset.activityId = String(item.id);
    if (toolDetail && typeof item.summary === "string" && item.summary && item.summary !== item.text) {
      entry.append(textElement("p", item.summary, "activity-title"));
    }
    if (toolDetail && (item.kind === "notice" || item.status === "failed" || item.failed === true)) {
      entry.classList.add("activity-failed");
      failed = true;
    }
    entry.append(renderMarkdown(typeof item.text === "string" ? item.text : "", { literal: toolDetail }));
    body.append(entry);
  }
  if (failed) {
    group.classList.add("failed");
    meta.append(textElement("span", " · failed"));
  }
  group.append(summary, body);
  return group;
}

export function eventRows(items, activityStates = new Map()) {
  const rows = [];
  const paired = peerResults(items);
  if (paired.size) {
    const folded = new Set(paired.values());
    items = items.filter(item => !folded.has(item));
  }
  const turnStart = items.findLastIndex(item => item.role === "user" && item.kind !== "peer");
  for (let index = 0; index < items.length;) {
    const currentTurn = index > turnStart;
    const first = items[index++];
    if (isToolStep(first)) {
      const group = [first];
      while (items[index] && isToolStep(items[index])) group.push(items[index++]);
      rows.push(activityRow(group, activityStates, true));
    } else if (first.kind === "peer") {
      const result = paired.get(first);
      rows.push(activityRow(result ? [first, result] : [first], activityStates, false));
    } else {
      rows.push(transcriptRow(first, currentTurn));
    }
  }
  return rows;
}
