// What this device has shown of each one-to-one chat: the mark `{ id, at }` of the newest message of the agent that was
// in view. The number at the row of a chat counts what came after it; the server counts, from the marks of a request.

const key = chat => `parlor-room:chat-seen:${chat}`;
// Only the marks that storage did not take, because it is off or full. All others are read from storage each time, so
// two tabs agree.
const unstored = new Map();

export function seenMark(chat) {
  if (unstored.has(chat)) return unstored.get(chat);
  try {
    const mark = JSON.parse(localStorage.getItem(key(chat)));
    return typeof mark?.id === "string" && Number.isSafeInteger(mark.at) ? mark : null;
  } catch {
    return null;
  }
}

// Transcript order decides when both replies are present. Otherwise the time is the only available evidence.
// An empty ID is the initial mark of a chat with no replies, so any shown reply follows it.
function later(known, next, transcript) {
  if (!known.id && next.id) return true;
  const place = id => transcript.findIndex(item => item?.id === id);
  const seen = place(next.id), held = place(known.id);
  if (seen !== -1 && held !== -1) return seen > held;
  return next.at > known.at;
}

// True when the mark changed. Another window of this device can have moved the mark past what this window has seen:
// that advance stays until the stream of this window reaches it, so a reply that was read does not count again.
export function setSeenMark(chat, { id, at }, transcript = []) {
  const known = seenMark(chat);
  if (known?.id === id && known.at === at) return false;
  if (known && !later(known, { id, at }, transcript)) return false;
  try {
    localStorage.setItem(key(chat), JSON.stringify({ id, at }));
    unstored.delete(chat);
  } catch {
    unstored.set(chat, { id, at });
  }
  return true;
}

// The query of a list request, and by chat the ID of the mark that it sends.
export function askSeen(sessions) {
  const query = new URLSearchParams({ summary: "1" });
  const asked = new Map();
  for (const { id, kind } of sessions) {
    const mark = kind !== "room" && seenMark(id);
    if (!mark) continue;
    query.append("seen", JSON.stringify([id, mark.id, mark.at]));
    asked.set(id, mark.id);
  }
  return { query, asked };
}

// Takes the answer to such a request. Each summary keeps the mark it was asked for. A chat without a mark starts at what
// is there, so its history is not news; an answer without `lastReply` says nothing about the chat and sets none.
export function takeSeen(rows, asked) {
  for (const row of rows) {
    const summary = row?.summary;
    if (!summary) continue;
    summary.askedFor = asked.get(row.id);
    if (Object.hasOwn(summary, "lastReply") && !seenMark(row.id)) {
      setSeenMark(row.id, summary.lastReply ?? { id: "", at: summary.lastActivity ?? 0 });
    }
  }
}

// The number for the row of a chat. A count that was asked for another mark is old: the chat was shown since.
export function unseen({ id, summary }) {
  const mark = seenMark(id);
  return mark && summary?.askedFor === mark.id && Number.isSafeInteger(summary.newReplies) ? summary.newReplies : 0;
}
