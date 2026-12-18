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

export const rowClock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
export const rowDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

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

function transcriptRow(item, openTools, currentTurn = false) {
  const text = typeof item.text === "string" ? item.text : "";
  if (isToolStep(item)) {
    const row = document.createElement("details");
    row.className = "activity";
    row.dataset.tool = String(item.id);
    const failed = item.kind === "notice" || item.status === "failed" || item.failed === true;
    row.open = failed || openTools.has(row.dataset.tool);
    row.classList.toggle("failed", failed);
    const label = typeof item.summary === "string" ? item.summary : failed ? "Tool step failed" : "Tool step";
    const summary = textElement("summary", label);
    const stamp = rowTimestamp(item);
    if (stamp) summary.append(stamp);
    row.append(summary, textElement("div", text, "copy"));
    return row;
  }
  const role = item.role === "user" || item.role === "assistant" ? item.role : "system";
  const row = document.createElement("article");
  row.className = `message ${role}`;
  row.dataset.currentTurn = String(currentTurn);
  const stamp = rowTimestamp(item);
  if (stamp) {
    const heading = textElement("p", "", "role");
    heading.append(stamp);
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

export function eventRows(items, openTools) {
  items = items.filter(item => !isToolStep(item) || visibleToolStep(item));
  const rows = [];
  const turnStart = items.findLastIndex(item => item.role === "user");
  for (let index = 0; index < items.length;) {
    const currentTurn = index > turnStart;
    const first = items[index++];
    if (!isToolStep(first) || !items[index] || !isToolStep(items[index])) {
      rows.push(transcriptRow(first, openTools, currentTurn));
      continue;
    }
    const group = document.createElement("details");
    group.className = "activity activity-group";
    group.dataset.currentTurn = String(currentTurn);
    group.dataset.tool = `group:${first.id}`;
    group.open = openTools.has(group.dataset.tool);
    const groupItems = [first];
    while (items[index] && isToolStep(items[index])) groupItems.push(items[index++]);
    const summary = textElement("summary", "");
    const stamp = rowTimestamp(first);
    if (stamp) summary.append(stamp);
    summary.append(textElement("span", `${groupItems.length} tool steps`, "tool-count"),
      textElement("span", "Tool steps", "active-tool-label"));
    group.append(summary, ...groupItems.map(item => transcriptRow(item, openTools, currentTurn)));
    rows.push(group);
  }
  return rows;
}

// Historical turn-start times and generic labels do not describe an individual step.
function visibleToolStep(item) {
  return showToolSteps && typeof item.summary === "string" && !!item.summary.trim()
    && !/^(Tool step|Command|Tool call)$/i.test(item.summary.trim())
    && typeof item.text === "string" && !!item.text.trim()
    && !/^(Tool step|Command|Tool call|File change|Web search)$/i.test(item.text.trim())
    && item.time_source !== "turn_start" && rowTimestamp(item) !== null;
}
