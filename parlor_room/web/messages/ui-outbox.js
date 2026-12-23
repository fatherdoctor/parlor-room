// The messages that this page sent to the selected session, from the press on Send until the transcript shows them. Each
// one is a row of its own at once. Its `delivery` is the mark on the row:
//   sent       on its way, or taken by the gate and not confirmed yet
//   delivered  the gate confirmed it
//   unsent     refused before anything was typed; `line` says so, and a press sends it again
//   unsure     nobody knows; `line` says so. A message must never be typed twice, so sending it again takes two presses
// `stage` is "queued" before the request, "uploading" while its pictures go to the server, "asked" while the request runs, and
// "answered" after it.
// `mark` names the message at the server. For a message with `pictures` it is the ID of the submission: the server keeps it, and
// one ID is one send for ever. `repeats` is then the ID of the uncertain submission that this one sends once more.
import { browserSession } from "../lib/device-prefs.js";

// The agent has the message, and its row says so until the transcript shows it.
export const QUEUED = "Queued: Codex reads it after this step";
const UNSENT = "Not sent. Tap to try again";
const UNSURE = "Not sure it arrived. Look before you send it again";
const ONCE_MORE = "Tap again to send it once more";
const ONCE_MORE_MS = 6000;
const RETRY_PICTURE = "Tap to try again";
const PICTURE_UNSENT = "The picture did not reach the agent. Nothing was sent.";
export const PICTURE_LOST = "Not sent. The picture is lost. Tap to get the text back";
export const PICTURE_ASIDE = "Your draft is put aside there. Ctrl+S brings it back.";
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
      browserSession()?.setItem(outboxKey(state.id), JSON.stringify(copies.map(({ text, mark, at, generation, delivery, stage, before,
        pictures, repeats }) => ({ text, mark, at, generation, delivery, stage, before: [...before],
        // The file itself is too large for this storage.
        ...(pictures.length ? { repeats, pictures: pictures.map(({ clientId, id, at: since, width, height }) =>
          ({ clientId, id, at: since, width, height })) } : {}) }))));
    }
  } catch {
    // Storage can be turned off or full. The messages then live as long as the page.
  }
}

// Two keys of the snapshot that core/stream.js does not hand on: whether the session takes pictures now, and the last
// submissions with their states. It calls restoreOutbox for each snapshot, inside its listener, so the event is at hand.
function readPictureKeys(state) {
  const event = globalThis.event;
  if (event?.type !== "snapshot" || typeof event.data !== "string") return;
  const snapshot = JSON.parse(event.data);
  state.pictures = snapshot.send === true && snapshot.pictures === true;
  state.submissions = Array.isArray(snapshot.submissions) ? snapshot.submissions : [];
}

// Called for each snapshot, before its events are drawn. The first call brings the saved messages back. They wait until the
// events show whether it is still the same conversation (reconcileOutbox).
export function restoreOutbox(state) {
  if (state) readPictureKeys(state);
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
    const copy = newCopy(state, item.text, item.generation, new Set(item.before),
      Array.isArray(item.pictures) ? item.pictures.map(picture => ({ ...picture, file: null })) : [], item.repeats ?? null);
    // The reload ended the request, so its answer is lost. A message that had to wait for it never left.
    Object.assign(copy, { mark: item.mark, at: item.at });
    if (picturesLost(copy)) settle(copy, "unsent", PICTURE_LOST);
    else if (item.stage === "queued" || item.stage === "uploading") settle(copy, "unsent");
    else if (item.stage === "asked") settle(copy, "unsure");
    else settle(copy, ["sent", "delivered", "unsent"].includes(item.delivery) ? item.delivery : "unsure");
    return copy;
  });
  if (!copies.length) return;
  state.heldMessages = { ids: new Set(copies.flatMap(copy => [...copy.before])), copies };
}

// --- The list ---

// Each of `pictures` is { clientId, id, at, file, width, height }: `id` is the one of the server since `at`, and `file` is
// null after a reload.
function newCopy(state, text, generation, before, pictures = [], repeats = null) {
  state.nextSentId = (state.nextSentId ?? 0) + 1;
  return { id: `sent-${state.nextSentId}`, text, generation, before, pictures, repeats, delivery: "sent", stage: "queued", line: "",
    // The server names the message by it when it says what became of it.
    mark: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("") };
}

// The messages that the transcript already has are not this one.
function knownEntries(state) {
  return new Set([...(state.older ?? []), ...(state.events ?? [])].filter(isUserTranscriptEntry).map(item => item.id));
}

// Gemini records a message without the empty lines at its start, and the server compares the whole text (transcript.py).
export function addToOutbox(state, text, generation, pictures, repeats) {
  const copy = newCopy(state, text.replace(/^(?:[ \t]*\n)+/, ""), generation, knownEntries(state), pictures, repeats);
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

// True for a picture that neither the server nor this page has any more.
export const picturesLost = copy => copy.pictures.some(picture => !picture.file && !picture.id);

// What the line says when a message with pictures was not sent. `answer` is the one of the server, if there is one.
export function pictureLine(answer) {
  const later = answer?.reason === "picture_later";
  const reason = later ? "Codex takes no picture in this step. Send it again in a moment."
    : answer?.reason === "draft" ? "The terminal has a draft." : PICTURE_UNSENT;
  return [reason, answer?.aside === true && PICTURE_ASIDE, !later && RETRY_PICTURE].filter(Boolean).join(" ");
}

// True when the press sends the message again: at once when it never left, and at the second press when nobody knows.
export function pressedAgain(copy, now = Date.now()) {
  if (copy.delivery === "unsent" || (copy.delivery === "unsure" && copy.asked && now - copy.asked < ONCE_MORE_MS)) return true;
  copy.asked = now;
  copy.line = ONCE_MORE;
  return false;
}

// Puts the message at the end of the list, as a new one with the text and the pictures it had. The pictures of an uncertain
// submission stay bound to it, so the new one names it and the server makes copies. A third try names the first one too:
// the page knows the IDs of its pictures and not those of the copies.
export function sendOnceMore(state, copy, generation) {
  state.outbox = (state.outbox ?? []).filter(item => item !== copy);
  const repeats = copy.pictures.length && copy.delivery === "unsure" ? copy.repeats ?? copy.mark : copy.repeats;
  return addToOutbox(state, copy.text, generation, copy.pictures, repeats);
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
    const lost = copies.filter(copy => copy.delivery !== "delivered").map(copy => copy.text).filter(Boolean);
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

const idsOf = pictures => pictures.map(picture => picture.id).join(" ");
const sizesOf = pictures => pictures.map(({ width, height }) => `${width}x${height}`).join(" ");

// The messages with pictures. The page asks for the state of a submission here, by its ID in the list of the snapshot, and
// sends nothing for it. An entry has pictures only when the server bound a submission to the ID of its message, so its
// pictures say which submission it is. The text plays no part. Returns true when a row changed.
function reconcilePictures(state, matched) {
  if (!state?.outbox?.some(copy => copy.pictures.length)) return false;
  let changed = false;
  const states = new Map((state.submissions ?? []).map(row => [row?.id, row?.state]));
  for (const copy of state.outbox) {
    const now = states.get(copy.mark);
    if (!copy.pictures.length || copy.stage !== "answered" || !["sent", "unsure"].includes(copy.delivery)
      || now === copy.delivery || !["delivered", "unsent", "unsure"].includes(now)) continue;
    settle(copy, now, now === "unsent" ? pictureLine() : "");
    changed = true;
  }
  for (const item of state.events ?? []) {
    if (!isUserTranscriptEntry(item) || !item.pictures?.length || matched.has(item.id)) continue;
    const ids = idsOf(item.pictures);
    const same = state.outbox.filter(copy => copy.pictures.length && idsOf(copy.pictures) === ids);
    // The server made the copies of a second send, and the page does not know their IDs. They have the sizes of the first ones.
    const own = same.find(copy => !copy.repeats) ?? (same.length ? null : state.outbox.find(copy => copy.repeats
      && (copy.delivery === "delivered" || states.get(copy.mark) === "delivered") && !copy.before.has(item.id)
      && sizesOf(copy.pictures) === sizesOf(item.pictures)));
    if (!own && !same.length) continue;
    // With no row of its own it is the first one, which arrived after it was sent once more. Both bubbles stay.
    matched.add(item.id);
    if (own) state.outbox = state.outbox.filter(copy => copy !== own);
    changed = true;
  }
  return changed;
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
  if (reconcilePictures(state, matched)) changed = true;
  for (const item of state?.outbox?.length ? state.events ?? [] : []) {
    if (!isUserTranscriptEntry(item) || item.pictures?.length || matched.has(item.id)) continue;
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
    const waiting = state.outbox.filter(copy => copy.stage !== "queued" && copy.delivery !== "unsent" && !copy.pictures.length);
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
    ...(copy.pictures.length ? { pictures: copy.pictures, session: state.id } : {}),
  }));
}
