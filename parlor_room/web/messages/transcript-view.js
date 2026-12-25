// What the rows of a transcript are made from: the kind of an item, the result of a peer message, and the forms of a
// time. Nothing here draws; row.js and rows.js do.
export function isToolStep(item) {
  return item.kind === "tool" || (item.kind === "notice" && item.role === "system"
    && /^Tool (?:step failed|failed|declined)\b/.test(item.text));
}

// Everything between two bubbles: tool steps, messages of other sessions and notices.
export function isStep(item) {
  return item.kind === "peer" || isToolStep(item) || (item.role !== "user" && item.role !== "assistant");
}

function isPeerSend(item) {
  return item.kind === "peer" && item.direction === "sent";
}

export function isToolResult(item) {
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

export function peerResults(items) {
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

const count = (number, one, many = `${one}s`) => `${number} ${number === 1 ? one : many}`;
const callOf = item => item.call_id ?? item.id;

export function stepFailed(item) {
  return isToolStep(item) && (item.kind === "notice" || item.status === "failed" || item.failed === true);
}

// What happened between two bubbles, as the parts of one line. `folded` has the results that belong to a sent message.
// `whole` keeps each noun, for a reader that hears the line.
export function stepParts(items, folded = new Set(), whole = false) {
  if (items.length === 1 && items[0].kind === "notice" && !isToolStep(items[0])) return [String(items[0].text ?? "")];
  const tools = items.filter(item => isToolStep(item) && !folded.has(item));
  const peers = items.filter(item => item.kind === "peer");
  const sent = peers.filter(isPeerSend).length, received = peers.length - sent;
  const notes = items.filter(item => item.kind !== "peer" && !isToolStep(item)).length;
  const calls = new Set(tools.map(callOf)).size;
  const failed = new Set(items.filter(stepFailed).map(callOf)).size;
  // A phone has room for two parts with all of their words. With more, "sent 2" and "got 3" say enough.
  const messages = !whole && [failed, calls, sent, received, notes].filter(Boolean).length > 2 ? String : number => count(number, "message");
  const parts = [failed && `${failed} failed`, calls && `ran ${count(calls, "tool")}`, sent && `sent ${messages(sent)}`,
    received && `got ${messages(received)}`, notes && count(notes, "note")].filter(Boolean);
  parts[0] = parts[0][0].toUpperCase() + parts[0].slice(1);
  return parts;
}

// The name of the tool that runs now, or null. Only the name: an input can be long, or private.
export function runningTool(items) {
  const last = items.at(-1);
  if (!last || last.kind !== "tool" || last.tool_result || !last.call_id || !last.summary) return null;
  return last.summary.split("__").at(-1);
}

const timeOf = item => item && item.time_source !== "turn_start" && Number.isSafeInteger(item.timestamp) ? item.timestamp : null;

// The seconds from the bubble before the steps to the one after them. A pause between two turns is not work: after the
// last reply of a turn, and before something that came from outside, the first step is the start.
export function stepSeconds(before, items, after) {
  const answered = after?.role === "assistant";
  if (answered && before?.role === "user" && Number.isFinite(after.duration_seconds)) return Math.floor(after.duration_seconds);
  const goesOn = before && !Number.isFinite(before.duration_seconds) && (isToolStep(items[0]) || isPeerSend(items[0]));
  const start = timeOf(goesOn ? before : items[0]), end = timeOf(answered ? after : items.at(-1));
  return start === null || end === null ? 0 : Math.max(0, end - start);
}

// No time in the page has seconds.
export const rowClock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
export const rowDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function elapsedLabel(seconds) {
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60) % 60;
  const remainder = String(seconds % 60).padStart(2, "0");
  if (seconds < 3600) return `${minutes}m ${remainder}s`;
  return `${Math.floor(seconds / 3600)}h ${String(minutes).padStart(2, "0")}m ${remainder}s`;
}
