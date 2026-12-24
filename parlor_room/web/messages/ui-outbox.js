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
// `at` is the send time in seconds. `after` starts at the last entry shown and can move forward when an earlier message
// arrives. A message that did not arrive stands behind that entry when it is loaded.
import { browserSession } from "../lib/device-prefs.js";

// The agent has the message, and its row says so until the transcript shows it.
export const QUEUED = "Queued: Codex reads it after this step";
const UNSENT = "Not sent. Tap to try again";
const UNSURE = "Not sure it arrived. Look before you send it again";
const ONCE_MORE = "Tap again to send it once more";
const ONCE_MORE_MS = 6000;
const RETRY_PICTURE = "Tap to try again";
const PICTURE_UNSENT = "The picture did not reach the agent. Nothing was sent.";
const PICTURE_LEFT = "A picture is still in the box of the terminal. Remove it there.";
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
      browserSession()?.setItem(outboxKey(state.id), JSON.stringify(copies.map(({ text, mark, at, after, generation, delivery, stage, line, before,
        pictures, repeats, messageId }) => ({ text, mark, at, after, generation, delivery, stage, line, before: [...before],
        // The file itself is too large for this storage.
        ...(pictures.length ? { repeats, messageId, pictures: pictures.map(({ clientId, id, at: since, width, height }) =>
          ({ clientId, id, at: since, width, height })) } : {}) }))));
    }
  } catch {
    // Storage can be turned off or full. The messages then live as long as the page.
  }
}

// Each snapshot updates the capability and submission status. Only the first restores the tab's copy.
export function restoreOutbox(state, snapshot) {
  if (state && snapshot) {
    state.pictures = snapshot.send === true && snapshot.pictures === true;
    state.submissions = Array.isArray(snapshot.submissions) ? snapshot.submissions : [];
  }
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
    Object.assign(copy, { mark: item.mark, at: item.at, after: item.after, messageId: item.messageId });
    if (picturesLost(copy)) settle(copy, "unsent", PICTURE_LOST);
    else if (item.stage === "queued" || item.stage === "uploading") settle(copy, "unsent");
    else if (item.stage === "asked") settle(copy, "unsure");
    else settle(copy, ["sent", "delivered", "unsent"].includes(item.delivery) ? item.delivery : "unsure", item.line);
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

// Where a message that goes out now stands in the conversation.
const placeNow = state => ({ at: Math.floor(Date.now() / 1000),
  after: [...(state.older ?? []), ...(state.events ?? [])].at(-1)?.id ?? null });

// Gemini records a message without the empty lines at its start, and the server compares the whole text (transcript.py).
export function addToOutbox(state, text, generation, pictures, repeats) {
  const copy = newCopy(state, text.replace(/^(?:[ \t]*\n)+/, ""), generation, knownEntries(state), pictures, repeats);
  // Without a network, or when an upload fails, no request goes out at all.
  Object.assign(copy, placeNow(state));
  state.outbox = [...(state.outbox ?? []), copy];
  saveOutbox(state);
  return copy;
}

// The request goes out now, so an entry that came while the message waited is not its own.
export function askFor(state, copy) {
  copy.stage = "asked";
  // The messages that wait behind this one go out later, so none of them stands above it.
  const place = placeNow(state);
  for (const item of [copy, ...(state.outbox ?? []).filter(({ stage }) => stage === "queued")]) Object.assign(item, place);
  copy.before = knownEntries(state);
  saveOutbox(state);
}

export function settle(copy, delivery, line = "") {
  copy.stage = "answered";
  copy.asked = null;
  copy.delivery = delivery;
  copy.line = { unsent: line || UNSENT, unsure: UNSURE, delivered: line }[delivery] ?? "";
}

// True for a picture that neither the server nor this page has any more.
export const picturesLost = copy => copy.pictures.some(picture => !picture.file && !picture.id);

// What the line says when a message with pictures was not sent. `answer` is the one of the server, if there is one.
export function pictureLine(answer) {
  const later = answer?.reason === "picture_later";
  const reason = later ? "Codex takes no picture in this step. Send it again in a moment."
    : { draft: "The terminal has a draft.", attached: PICTURE_LEFT }[answer?.reason] ?? PICTURE_UNSENT;
  return [reason, answer?.aside === true && PICTURE_ASIDE, !later && RETRY_PICTURE].filter(Boolean).join(" ");
}

// True when the press sends the message again: at once when it never left, and at the second press when nobody knows.
export function pressedAgain(copy, now = Date.now()) {
  if (copy.delivery === "unsent" || (copy.delivery === "unsure" && copy.asked && now - copy.asked < ONCE_MORE_MS)) return true;
  copy.asked = now;
  copy.line = ONCE_MORE;
  return false;
}

// An uncertain picture submission keeps its row while the server makes copies for the new one.
export function sendOnceMore(state, copy, generation) {
  const uncertain = copy.pictures.length && copy.delivery === "unsure";
  if (!uncertain) state.outbox = (state.outbox ?? []).filter(item => item !== copy);
  const status = uncertain ? state.submissions?.find(row => row?.id === copy.mark) : undefined;
  // A second send that the server does not know cannot be named. Its pictures are still those of the one before.
  const repeats = uncertain && (status || !copy.repeats) ? copy.mark : copy.repeats;
  const ids = status?.picture_ids;
  const pictures = copy.pictures.map((picture, index) => ({ ...picture, id: ids?.[index] ?? picture.id }));
  if (uncertain) settle(copy, "unsure");
  return addToOutbox(state, copy.text, generation, pictures, repeats);
}

// The view got a new generation. A terminal that drops out for a moment causes that too, so the messages are held until
// the next events show whether this is still the same conversation. The matched entries keep their mark: their IDs
// belong to one conversation.
export function holdOutbox(state, generation) {
  if (!state) return;
  const ids = (state.events ?? []).map(item => item.id).filter(id => id !== undefined && id !== null);
  const held = state.heldMessages;
  state.heldMessages = {
    ids: ids.length || !held ? new Set(ids) : held.ids,
    generation: ids.length || !held ? generation : held.generation,
    copies: [...(held?.copies ?? []), ...(state.outbox ?? [])],
  };
  state.outbox = [];
}

function release(state) {
  const { ids, copies, generation } = state.heldMessages;
  state.heldMessages = undefined;
  // A submission recorded by this session still belongs here after its terminal reconnects.
  const known = new Set((state.submissions ?? []).map(row => row?.id));
  const same = !ids.size || state.events.some(item => ids.has(item.id));
  if (ids.size && same && state.generation && generation && state.draftGeneration === generation) {
    state.draftGeneration = state.generation;
  }
  const kept = copies.filter(copy => same || (copy.pictures.length && known.has(copy.mark)));
  state.outbox = [...kept, ...(state.outbox ?? [])];
  const lost = copies.filter(copy => !kept.includes(copy) && copy.delivery !== "delivered").map(copy => copy.text).filter(Boolean);
  if (lost.length) state.recoveredDrafts = [...(state.recoveredDrafts ?? []), ...lost];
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

// `item` takes the place of the copies that match. What was sent after them stands below it.
function moveLaterCopies(state, item, matches) {
  const last = state.outbox.findLastIndex(matches);
  const transcript = [...(state.older ?? []), ...(state.events ?? [])];
  const index = transcript.findLastIndex(entry => entry.id === item.id);
  for (const copy of state.outbox.slice(last + 1)) {
    if (transcript.findLastIndex(entry => entry.id === copy.after) < index) copy.after = item.id;
  }
}

// The snapshot names each submission and the recorded message it belongs to.
function reconcilePictures(state, matched) {
  if (!state?.outbox?.some(copy => copy.pictures.length)) return false;
  let changed = false;
  const submissions = new Map((state.submissions ?? []).map(row => [row?.id, row]));
  const entries = new Map([...(state.older ?? []), ...(state.events ?? [])]
    .filter(item => isUserTranscriptEntry(item) && item.pictures?.length)
    .map(item => [item.message_id ?? item.id, item]));
  state.outbox = state.outbox.filter(copy => {
    if (!copy.pictures.length) return true;
    const submission = submissions.get(copy.mark);
    if (submission?.message_id && copy.messageId !== submission.message_id) {
      copy.messageId = submission.message_id;
      changed = true;
    }
    const item = entries.get(copy.messageId);
    if (item) {
      moveLaterCopies(state, item, row => row === copy);
      matched.add(item.id);
      changed = true;
      return false;
    }
    const now = submission?.state;
    if (copy.stage === "answered" && ["sent", "unsure"].includes(copy.delivery)
      && now !== copy.delivery && ["delivered", "unsent", "unsure"].includes(now)) {
      settle(copy, now, now === "unsent" ? pictureLine() : "");
      changed = true;
    }
    return true;
  });
  return changed;
}

// Moves each message to its next state. An entry of the transcript takes the place of its message and keeps the mark
// (`state.matchedEventIds`). The server reports only on the newest message that the session took, from any device, and names
// it (`state.deliveryId`). Returns true when a row changed.
export function reconcileOutbox(state) {
  let changed = false;
  if (state?.heldMessages && (state.events?.length || !state.heldMessages.ids.size)) {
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
      moveLaterCopies(state, item, copy => copy.mark === mark);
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
    moveLaterCopies(state, item, copy => brought.includes(copy));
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

export const didNotArrive = item => item.delivery === "unsent" || item.delivery === "unsure";

// A message that did not arrive stands after its saved entry, or by its send time when that entry is missing.
// Other outbox messages stand at the end.
export function rowsInOrder(transcript, state, again) {
  const rows = outboxRows(state, again);
  const failed = rows.flatMap((row, index) => didNotArrive(row) ? [{ row, copy: state.outbox[index] }] : []);
  if (!failed.length) return [...transcript, ...rows];
  // The index behind the entry of each one, or 0 when the page does not have that entry.
  const known = failed.map(({ copy }) => (copy.after ?? null) === null ? 0
    : transcript.findLastIndex(item => item.id === copy.after) + 1);
  const ordered = [];
  let from = 0;
  for (const [index, { row, copy }] of failed.entries()) {
    let to = known[index];
    if (!to) {
      // The time says it: before the first entry that is not older. Never below a message that was sent after it.
      const newer = transcript.findIndex(item => item.timestamp >= copy.at);
      to = Math.min(newer < 0 ? transcript.length : newer, known.slice(index + 1).find(Boolean) ?? transcript.length);
    }
    to = Math.max(from, to);
    ordered.push(...transcript.slice(from, to), row);
    from = to;
  }
  return [...ordered, ...transcript.slice(from), ...rows.filter(row => !didNotArrive(row))];
}
