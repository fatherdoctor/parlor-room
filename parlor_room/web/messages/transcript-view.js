// What the rows of a transcript are made from: the kind of an item, the result of a peer message, and the forms of a
// time. Nothing here draws; row.js and rows.js do.
export function isToolStep(item) {
  return item.kind === "tool" || (item.kind === "notice" && item.role === "system"
    && /^Tool (?:step failed|failed|declined)\b/.test(item.text));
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

export const rowClock = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
// The chat list has no use for seconds.
export const listClock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
export const rowDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function elapsedLabel(seconds) {
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60) % 60;
  const remainder = String(seconds % 60).padStart(2, "0");
  if (seconds < 3600) return `${minutes}m ${remainder}s`;
  return `${Math.floor(seconds / 3600)}h ${String(minutes).padStart(2, "0")}m ${remainder}s`;
}
