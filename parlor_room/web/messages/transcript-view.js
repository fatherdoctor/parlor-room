// What the rows of a transcript are made from: the kind of an item, the result of a peer message, and the forms of a
// time. Nothing here draws; row.js and rows.js do.
export function isToolStep(item) {
  return item.kind === "tool" || (item.kind === "notice" && item.role === "system"
    && /^Tool (?:step failed|failed|declined)\b/.test(item.text));
}

// Everything between two bubbles: tool steps, messages of other sessions and notices.
export function isStep(item) {
  // The line about an answered permission request (approvals/answered.js) is no work of the agent.
  if (item.kind === "answered") return false;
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

// The name of a tool call, as the closed table of activity.js reads it: the whole summary, or the whole text of the
// adapter's name-only call form. A tool of an MCP server keeps its long name, so it is never one of the agent's own.
export function toolName(item) {
  if (!isToolStep(item) || isToolResult(item)) return "";
  const summary = typeof item.summary === "string"
    ? item.summary.replace(/^Tool (?:failed|declined): /, "").trim() : "";
  if (summary) return summary;
  const text = typeof item.text === "string" ? item.text.trim() : "";
  return /^[A-Za-z][\w-]*$/.test(text) ? text : "";
}

const EDIT_CALLS = new Set(["Edit", "Write", "MultiEdit", "NotebookEdit"]);
const HELPER_CALLS = new Set(["Task", "Agent"]);

// The helper calls of `items` that run now: the distinct call IDs of Task or Agent calls that no tool_result has
// closed, a failure among them. Completed and detached helpers stay out of the count.
export function helperCalls(items) {
  const open = new Set();
  for (const item of items) {
    const id = item.call_id;
    if (!isToolStep(item) || typeof id !== "string" || !id) continue;
    if (isToolResult(item)) {
      open.delete(id);
      continue;
    }
    if (HELPER_CALLS.has(toolName(item))) open.add(id);
  }
  return open.size;
}

// True while the view has a live working status: connected, nothing waits for approval, and the session works now.
export function workingNow(state) {
  if (state.connection !== "connected") return false;
  if (state.pendingCount ?? state.pending?.length) return false;
  if (state.status === "Terminal status is slow.") return false;
  if (state.status?.includes("did not come back") || state.status?.startsWith("Reconnecting")
      || state.status?.includes("unavailable") || state.status?.startsWith("Session moved")) return false;
  return Boolean(state.controls?.active) || state.status === "Working" || state.status?.startsWith("The session is busy.");
}

function isPromptBoundary(item) {
  return item.turn_boundary === true && item.kind !== "peer" && item.mid_turn !== true;
}

// Claude needs an explicit prompt boundary. Codex needs a turn ID and either all earlier history or an earlier turn ID.
function provenStart(items, start, clipped, codex) {
  const first = items[start];
  if (!first) return false;
  if (codex) {
    if (typeof first.turn_id !== "string" || !first.turn_id) return false;
    return !clipped || items.slice(0, start).some(item => typeof item.turn_id === "string" && item.turn_id && item.turn_id !== first.turn_id);
  }
  return isPromptBoundary(first);
}

// The number of helper calls that run now, from the proven start of the current turn to the last confirmed row.
// Progress bubbles and queued user messages stand in the scan. A clipped or unproven start, or a view without a
// live working status, has no number.
export function helperCount(state) {
  if (!workingNow(state)) return 0;
  const items = [...(state.older ?? []), ...(state.events ?? [])];
  if (!items.length || items.some(item => typeof item.turn_id === "string" && item.turn_id)) return 0;
  const starts = turnStarts(items);
  const start = starts.at(-1);
  if (!provenStart(items, start, Boolean(state.earlier), false)) return 0;
  const group = items.slice(start);
  if (group.some(item => item.role === "assistant" && Number.isFinite(item.duration_seconds))) return 0;
  return helperCalls(group);
}

// The places where a turn of `items` starts. Codex names its turns: a new `turn_id` is a boundary, even across a
// row without one. Claude marks the prompts that start a turn (`turn_boundary`), and a reply with a recorded
// duration ends its turn, so a turn that a colleague or a finished helper starts has a group of its own. A queued
// prompt or a progress bubble splits nothing.
export function turnStarts(items) {
  const codex = items.some(item => typeof item.turn_id === "string" && item.turn_id);
  const starts = [0];
  let lastTurnId = codex && typeof items[0]?.turn_id === "string" && items[0].turn_id ? items[0].turn_id : null;
  let completed = false;
  for (let index = 1; index < items.length; index++) {
    const item = items[index], before = items[index - 1];
    let split = false;
    if (codex) {
      const id = typeof item.turn_id === "string" && item.turn_id ? item.turn_id : null;
      if (id !== null && id !== lastTurnId) {
        split = true;
        lastTurnId = id;
      }
    } else {
      completed ||= before.role === "assistant" && Number.isFinite(before.duration_seconds);
      // A peer message or a tool step can be the first evidence of work after completion. A progress bubble or
      // queued prompt can appear first, and belongs to the group already on screen.
      split = isPromptBoundary(item) || (completed && item.mid_turn !== true
        && (isToolStep(item) || (item.kind === "peer" && item.direction === "received")
          || (item.role === "assistant" && Number.isFinite(item.duration_seconds))));
      if (split) completed = false;
    }
    if (split) starts.push(index);
  }
  return starts;
}

// True when the last group of `items` may show its chip now: the view is live, nothing waits for approval, and one of
// two proofs says the turn is over. The status alone proves it; otherwise the final reply must record a duration and
// no work may follow it in the group. A view-only message alone is no proof.
export function turnLive(state, items, start) {
  if (state.connection !== "connected") return false;
  if (state.pendingCount ?? state.pending?.length) return false;
  if (state.status === "Connected") return true;
  const group = items.slice(start);
  const reply = group.findLastIndex(item => item.role === "assistant" && !isStep(item));
  return reply >= 0 && Number.isFinite(group[reply].duration_seconds)
    && !group.slice(reply + 1).some(isStep);
}

// The diff of one group: the summed files of its changes, or null when no chip may show. A step that says its diff
// is unavailable leaves the count unknown, and so does a Claude edit whose result is lost: a lost result is unknown,
// not zero. A group without a reply, or with no line changed at all, shows no chip either.
function groupDiff(group, claude) {
  if (group.some(item => item.diff_unavailable === true)) return null;
  const files = new Map();
  for (const item of group) {
    if (!Array.isArray(item.changes)) continue;
    for (const change of item.changes) {
      if (typeof change?.path !== "string" || !Number.isInteger(change.added) || !Number.isInteger(change.removed)) continue;
      const known = files.get(change.path) ?? { path: change.path, added: 0, removed: 0 };
      known.added += change.added;
      known.removed += change.removed;
      files.set(change.path, known);
    }
  }
  const results = new Map();
  for (const item of group) {
    if (isToolResult(item) && typeof item.call_id === "string" && item.call_id) {
      results.set(item.call_id, Array.isArray(item.changes) || item.failed === true);
    }
  }
  if (claude) {
    for (const item of group) {
      if (isToolStep(item) && !isToolResult(item) && EDIT_CALLS.has(toolName(item))) {
        const id = typeof item.call_id === "string" ? item.call_id : null;
        if (id === null || !results.get(id)) return null;
      }
    }
  }
  const added = [...files.values()].reduce((sum, file) => sum + file.added, 0);
  const removed = [...files.values()].reduce((sum, file) => sum + file.removed, 0);
  const reply = group.findLastIndex(item => item.role === "assistant" && !isStep(item));
  if (reply < 0 || added + removed <= 0) return null;
  return { files: [...files.values()], added, removed, reply };
}

// The chips of `items`: one below the last reply of each proven finished group, keyed by the index of that reply.
// `clipped` says the history before the first row may be missing, and `latest` says the last group may show its
// chip now. A group whose start is cut from the history shows no chip until Load earlier supplies it.
export function turnChips(items, { clipped = false, latest = false } = {}) {
  const starts = turnStarts(items);
  const codex = items.some(item => typeof item.turn_id === "string" && item.turn_id);
  const chips = new Map();
  for (const [position, start] of starts.entries()) {
    const end = starts[position + 1] ?? items.length;
    const diff = groupDiff(items.slice(start, end), !codex);
    if (!diff) continue;
    if (!provenStart(items, start, clipped, codex)) continue;
    if (position === starts.length - 1 && !latest) continue;
    chips.set(start + diff.reply, { replyId: String(items[start + diff.reply].id), files: diff.files,
      added: diff.added, removed: diff.removed });
  }
  return chips;
}

// The chips that the view may show now. `items` are its confirmed rows, without the messages of the outbox.
export function shownChips(state, items) {
  return turnChips(items, { clipped: Boolean(state.earlier), latest: turnLive(state, items, turnStarts(items).at(-1)) });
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
