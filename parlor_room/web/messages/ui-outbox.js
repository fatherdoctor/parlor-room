// The messages that this page sent to the selected session, from the press on Send until the transcript shows them. Each
// one is a row of its own at once. Its `delivery` is the mark on the row:
//   sent       on its way, or taken by the gate and not confirmed yet
//   delivered  the gate confirmed it
//   unsent     refused before anything was typed; `line` says so, and a press sends it again
//   unsure     nobody knows; `line` says so. A message must never be typed twice, so sending it again takes two presses
// `stage` is "queued" before the request, "asked" while it runs, and "answered" after it.
import { browserSession } from "../lib/device-prefs.js";

// The agent has the message, and its row says so until the transcript shows it.
export const QUEUED = "Queued: Codex reads it after this step";
const UNSENT = "Not sent. Tap to try again";
const UNSURE = "Not sure it arrived. Look before you send it again";
const ONCE_MORE = "Tap again to send it once more";
const ONCE_MORE_MS = 6000;
// A message that nobody confirmed and an entry with the same text belong together only when the entry came soon after it.
// Another device can send the same words. The clocks of the device and the server can differ.
const LATE_ENTRY_S = 600;
const CLOCKS_S = 120;

function isUserTranscriptEntry(item) {
  return Boolean(item) && item.role === "user" && item.kind !== "peer" && item.kind !== "tool"
    && typeof item.text === "string";
}

// The server shows a text of Claude Code without the marks of a paste (transcript.py), so a message that holds such marks
// itself is compared without them too.
const PASTE = /<pasted_content id="([^"<>]*)">\n([^]*?)\n<\/pasted_content id="\1">/g;
const sameText = text => text.replace(PASTE, "$2").replace(/\r\n?/g, "\n").replace(/[^\S\n]+/g, " ").trim();

// --- The copy of the browser tab: no text is lost in a reload ---

const outboxKey = id => `parlor-room:outbox:${id}`;

export function saveOutbox(state) {
  if (!state?.id) return;
  const copies = [...(state.heldMessages?.copies ?? []), ...(state.outbox ?? [])];
  try {
    if (!copies.length) browserSession()?.removeItem(outboxKey(state.id));
    else {
      browserSession()?.setItem(outboxKey(state.id), JSON.stringify(copies.map(({ text, mark, at, generation, delivery, stage, before }) =>
        ({ text, mark, at, generation, delivery, stage, before: [...before] }))));
    }
  } catch {
    // Storage can be turned off or full. The messages then live as long as the page.
  }
}

// Called once for each session, before its first events are drawn. The messages wait until those show whether it is still
// the same conversation (reconcileOutbox).
export function restoreOutbox(state) {
  if (!state?.id || state.restored) return;
  state.restored = true;
  let saved = null;
  try {
    saved = JSON.parse(browserSession()?.getItem(outboxKey(state.id)) ?? "null");
  } catch {
    // As above.
  }
  if (!Array.isArray(saved)) return;
  const copies = saved.filter(item => typeof item?.text === "string" && Array.isArray(item.before)).map(item => {
    const copy = newCopy(state, item.text, item.generation, new Set(item.before));
    // The reload ended the request, so its answer is lost. A message that had to wait for it never left.
    Object.assign(copy, { mark: item.mark, at: item.at });
    if (item.stage === "queued") settle(copy, "unsent");
    else if (item.stage === "asked") settle(copy, "unsure");
    else settle(copy, ["sent", "delivered", "unsent"].includes(item.delivery) ? item.delivery : "unsure");
    return copy;
  });
  if (!copies.length) return;
  state.heldMessages = { ids: new Set(copies.flatMap(copy => [...copy.before])), copies };
}

// --- The list ---

function newCopy(state, text, generation, before) {
  state.nextSentId = (state.nextSentId ?? 0) + 1;
  return { id: `sent-${state.nextSentId}`, text, generation, before, delivery: "sent", stage: "queued", line: "",
    // The server names the message by it when it says what became of it.
    mark: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("") };
}

// The messages that the transcript already has are not this one.
function knownEntries(state) {
  return new Set([...(state.older ?? []), ...(state.events ?? [])].filter(isUserTranscriptEntry).map(item => item.id));
}

// Gemini records a message without the empty lines at its start, and the server compares the whole text (transcript.py).
export function addToOutbox(state, text, generation) {
  const copy = newCopy(state, text.replace(/^(?:[ \t]*\n)+/, ""), generation, knownEntries(state));
  state.outbox = [...(state.outbox ?? []), copy];
  saveOutbox(state);
  return copy;
}

// The request goes out now, so an entry that came while the message waited is not its own.
export function askFor(state, copy) {
  copy.stage = "asked";
  copy.at = Math.floor(Date.now() / 1000);
  copy.before = knownEntries(state);
  saveOutbox(state);
}

export function settle(copy, delivery, line = "") {
  copy.stage = "answered";
  copy.delivery = delivery;
  copy.line = { unsent: line || UNSENT, unsure: UNSURE, delivered: line }[delivery] ?? "";
}

// True when the press sends the message again: at once when it never left, and at the second press when nobody knows.
export function pressedAgain(copy, now = Date.now()) {
  if (copy.delivery === "unsent" || (copy.delivery === "unsure" && copy.asked && now - copy.asked < ONCE_MORE_MS)) return true;
  copy.asked = now;
  copy.line = ONCE_MORE;
  return false;
}

// Puts the message at the end of the list, as a new one with the text it had.
export function sendOnceMore(state, copy, generation) {
  state.outbox = (state.outbox ?? []).filter(item => item !== copy);
  return addToOutbox(state, copy.text, generation);
}

// The view got a new generation. A terminal that drops out for a moment causes that too, so the messages are held until
// the next events show whether this is still the same conversation. The matched entries keep their mark: their IDs
// belong to one conversation.
export function holdOutbox(state) {
  if (!state) return;
  const ids = (state.events ?? []).map(item => item.id).filter(id => id !== undefined && id !== null);
  const held = state.heldMessages;
  state.heldMessages = {
    ids: ids.length || !held ? new Set(ids) : held.ids,
    copies: [...(held?.copies ?? []), ...(state.outbox ?? [])],
  };
  state.outbox = [];
}

function release(state) {
  const { ids, copies } = state.heldMessages;
  state.heldMessages = undefined;
  // With nothing to compare it counts as the same: the text then stays in sight.
  if (!ids.size || state.events.some(item => ids.has(item.id))) state.outbox = [...copies, ...(state.outbox ?? [])];
  else {
    // Another conversation. Its row would be wrong here, and the text must not be lost.
    const lost = copies.filter(copy => copy.delivery !== "delivered").map(copy => copy.text);
    if (lost.length) state.recoveredDrafts = [...(state.recoveredDrafts ?? []), ...lost];
  }
}

// One entry of the transcript can bring several messages, joined with a line break.
function broughtBy(item, copies) {
  const target = sameText(item.text);
  for (let start = 0; start < copies.length; start++) {
    let combined = "";
    for (let end = start; end < copies.length && !copies[end].before.has(item.id); end++) {
      combined = end === start ? copies[end].text : `${combined}\n${copies[end].text}`;
      if (sameText(combined) === target) return copies.slice(start, end + 1);
    }
  }
  return null;
}

// Moves each message to its next state. An entry of the transcript takes the place of its message and keeps the mark
// (`state.matchedEventIds`). The server reports only on the newest message that the session took, from any device, and names
// it (`state.deliveryId`). Returns true when a row changed.
export function reconcileOutbox(state) {
  let changed = false;
  if (state?.heldMessages && state.events?.length) {
    release(state);
    changed = true;
  }
  const named = state?.deliveryId && state.outbox?.find(copy => copy.mark === state.deliveryId && copy.stage === "answered");
  const now = { confirmed: "delivered", unconfirmed: "unsure" }[state?.delivery];
  if (named && now && !state.takenBack?.includes(named.mark) && ["sent", "unsure"].includes(named.delivery) && named.delivery !== now) {
    settle(named, now);
    changed = true;
  }
  // The agent had the message in its queue, and somebody took it out or the session ended. Nobody has read it.
  for (const copy of state?.takenBack?.length ? state.outbox ?? [] : []) {
    if (!state.takenBack.includes(copy.mark) || !["sent", "delivered"].includes(copy.delivery)) continue;
    settle(copy, "unsure");
    changed = true;
  }
  const matched = state?.matchedEventIds ?? new Set();
  const others = state ? state.othersEventIds ??= new Set() : null;
  for (const item of state?.outbox?.length ? state.events ?? [] : []) {
    if (!isUserTranscriptEntry(item) || matched.has(item.id)) continue;
    // The server knows which message an entry shows, if this server took it. A name that is not here is one of another device.
    const mark = state.sentAs?.[item.id];
    if (state.outbox.some(copy => copy.mark === mark)) {
      matched.add(item.id);
      state.outbox = state.outbox.filter(copy => copy.mark !== mark);
      changed = true;
      continue;
    }
    // The server forgets after some messages, so the page remembers it.
    if (mark) others.add(item.id);
    if (others.has(item.id)) continue;
    // Not one that never left. Of two messages with the same text, the one on its way comes before the uncertain one.
    const waiting = state.outbox.filter(copy => copy.stage !== "queued" && copy.delivery !== "unsent");
    const soon = copy => copy.delivery !== "unsure" || !item.timestamp
      || (item.timestamp > copy.at - CLOCKS_S && item.timestamp < copy.at + LATE_ENTRY_S);
    const brought = broughtBy(item, waiting.filter(copy => copy.delivery !== "unsure")) ?? broughtBy(item, waiting.filter(soon));
    if (!brought) continue;
    matched.add(item.id);
    state.outbox = state.outbox.filter(copy => !brought.includes(copy));
    changed = true;
  }
  if (changed) saveOutbox(state);
  return changed;
}

// The rows of the messages that the transcript does not have yet. `again` is what a press on the line does.
export function outboxRows(state, again) {
  return (state.outbox ?? []).map(copy => ({
    id: copy.id, role: "user", text: copy.text, sent: copy.delivery === "sent", delivery: copy.delivery, line: copy.line,
    again: copy.line && copy.delivery !== "delivered" ? copy.again ??= () => again(state, copy) : undefined,
  }));
}
