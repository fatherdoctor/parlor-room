// The messages that this page sent to the selected session, from the press on Send until the transcript shows them. Each
// one is a row of its own at once. Its `delivery` is the mark on the row:
//   sent       on its way, or taken by the gate and not confirmed yet
//   delivered  the gate confirmed it
//   unsent     refused before anything was typed, or NOT_REPEATED when the first send may have arrived
//   unsure     nobody knows, and the person can choose Send again
// `stage` is "queued" before the request, "uploading" while its pictures go to the server, "asked" while awaiting an
// answer or when the answer was lost, and "answered" after the request is settled with an answer.
// `mark` names the message at the server. For a message with `pictures` or a `file` it is the ID of the submission: the server
// keeps it, and one ID is one send for ever. `repeats` is then the ID of the uncertain submission that this one sends once more.
// Such a message has its attachments (`attached`): each goes to the server first, and the message then names it.
// `at` is the send time in seconds. `after` is the ID of the last entry that the page showed then, and it moves forward when a
// message that was sent earlier arrives. A message that did not arrive stands behind that entry (rowsInOrder).
import { answered, request } from "../core/api.js";
import { message, upcalls } from "../core/legacy-dom.js";
import { getState } from "../core/store.js";
import { browserSession } from "../lib/device-prefs.js";
import { PictureCanvas, newPictureId } from "../lib/pictures.js";
import { html, render } from "../vendor/preact-htm.js";

// The agent has the message, and its row says so until the transcript shows it.
export const QUEUED = "Queued: Codex reads it after this step";
const UNSENT = "The message did not reach the agent.";
// Why the server refused a send (refusedSend). WRITE_OFF is also the reason of a refused Edit or Remove.
export const WRITE_OFF = "Writing to this agent is off.";
const CHAT_GONE = "This chat is no longer here.";
const TAKES_NONE = "This session takes no message now. Look at the chat before you choose Send again.";
const UNSURE = "Not sure it arrived. Look before you send it again";
const PICTURE_UNSENT = "The picture did not reach the agent. Nothing was sent.";
const PICTURE_LEFT = "A picture is still in the box of the terminal. Remove it there.";
export const PICTURE_LOST = "The picture is lost.";
export const PICTURE_ASIDE = "Your terminal draft was saved. Restore it in the terminal.";
const FILE_UNSENT = "The file did not reach the agent. Nothing was sent.";
// The first send of this message is no longer uncertain at the server, so it can have arrived. The row with this line
// has no button: a press could send the message a second time (outboxRows).
export const NOT_REPEATED = "Not sent once more. Look whether the first one arrived.";
export const FILE_LOST = "The file is lost.";
// A message that left the agent's queue unread was never read, so its text goes back into the box of its chat
// (unreadReturns). A message that may have arrived never gets these words.
export const UNREAD_BACK = "Nobody read it. The text is back in the box, ready to change.";
export const UNREAD_FILES_GONE = "Its files are gone.";
export const UNREAD_FILE = "Add the file again.";
// A message of pictures alone has no text to bring back; its line says so instead of claiming a text.
export const UNREAD_PICTURES = "Nobody read it. It was pictures alone, and its files are gone.";
// A message that waits in the queue of Codex can be changed there. These lines stand in the menu of a row when it is not
// known what became of the message: after a lost answer to the change, or when it left the queue and no entry shows it.
export const NOT_SEEN = "Not sure it arrived";
export const NOT_SEEN_BACK = "Not sure it arrived. The text is back in the box.";
export const CHANGE_DOUBT = { edit: "Not sure it was changed", remove: "Not sure it was removed" };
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

// The pictures of a message, or its one file. Each is { clientId, id, at, file, ... }.
export const attached = copy => copy.file ? [copy.file] : copy.pictures ?? [];

export function saveOutbox(state) {
  if (!state?.id) return;
  const copies = [...(state.heldMessages?.copies ?? []), ...(state.outbox ?? [])];
  try {
    if (!copies.length) browserSession()?.removeItem(outboxKey(state.id));
    else {
      browserSession()?.setItem(outboxKey(state.id), JSON.stringify(copies.map(({ text, mark, at, after, generation, delivery, stage, line, before,
        pictures, file, repeats, messageId, edit, change, tried, doubt, leftAt }) => ({ text, mark, at, after, generation, delivery, stage,
        line, before: [...before],
        ...(edit ? { edit } : {}), ...(change ? { change } : {}), ...(tried ? { tried } : {}), ...(doubt ? { doubt } : {}),
        ...(leftAt ? { leftAt } : {}),
        // The file itself is too large for this storage.
        ...(pictures.length ? { repeats, messageId, pictures: pictures.map(({ clientId, id, at: since, width, height }) =>
          ({ clientId, id, at: since, width, height })) } : {}),
        ...(file ? { repeats, messageId, file: { clientId: file.clientId, id: file.id, at: file.at, name: file.name,
          kind: file.kind, size: file.size, lines: file.lines, preview: file.preview, cut: file.cut } } : {}) }))));
    }
  } catch {
    // Storage can be turned off or full. The messages then live as long as the page.
  }
}

// Each snapshot updates the capability and submission status. Only the first restores the tab's copy.
export function restoreOutbox(state, snapshot) {
  if (state && snapshot) {
    state.pictures = snapshot.send === true && snapshot.pictures === true;
    state.files = snapshot.send === true && Array.isArray(snapshot.files?.kinds) ? snapshot.files : null;
    // It can send now and takes nothing beside text. While it cannot send, nobody knows what it takes.
    state.textOnly = snapshot.send === true && !state.pictures && !state.files;
    state.submissions = Array.isArray(snapshot.submissions) ? snapshot.submissions : [];
    // Something stands in the box of the agent (agentBoxWaits).
    state.box = snapshot.box === true;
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
      Array.isArray(item.pictures) ? item.pictures.map(picture => ({ ...picture, file: null })) : [], item.repeats ?? null,
      item.file && typeof item.file === "object" ? { ...item.file, file: null } : null);
    // The reload ended the request, so its answer is lost. A message that had to wait for it never left.
    // A tab saved by the previous page has no `after`, and no `at` for a message that never left: it gets its place now.
    Object.assign(copy, { mark: item.mark, at: item.at ?? placeNow(state).at, after: item.after, messageId: item.messageId });
    if (item.delivery === "unsent" && item.line === NOT_REPEATED) settle(copy, "unsent", NOT_REPEATED);
    // Missing attachment bytes say nothing about a request that may have reached the agent.
    else if (picturesLost(copy) && item.stage !== "asked" && item.delivery !== "unsure") settle(copy, "unsent", lostLine(copy));
    else if (item.stage === "queued" || item.stage === "uploading") settle(copy, "unsent");
    else if (item.stage === "asked" && !attached(copy).length) {
      settle(copy, item.delivery === "delivered" ? "delivered" : "unsure", item.line, "asked");
    } else if (item.stage === "asked") settle(copy, "unsure");
    else settle(copy, ["sent", "delivered", "unsent"].includes(item.delivery) ? item.delivery : "unsure",
      item.delivery === "unsent" ? unsentReason(item.line) : item.line);
    copy.edit = editReference(item.edit);
    if (typeof item.tried === "string") copy.tried = item.tried;
    if (typeof item.doubt === "string") copy.doubt = item.doubt;
    // The wait is measured from the refusal, including across a reload.
    if (Number.isFinite(item.leftAt) && item.leftAt > 0) copy.leftAt = item.leftAt;
    else if (item.left === true) copy.leftAt = Date.now();
    // The answer to this change is lost with the page that asked for it.
    if (Object.hasOwn(CHANGE_DOUBT, item.change ?? "")) doubtChange(copy, CHANGE_DOUBT[item.change]);
    return copy;
  });
  if (!copies.length) return;
  state.heldMessages = { ids: new Set(copies.flatMap(copy => [...copy.before])), copies };
}

// --- The list ---

// Each of `pictures` is { clientId, id, at, file, width, height }: `id` is the one of the server since `at`, and `file` is
// null after a reload. `file` also has the { name, kind, size, lines, preview, cut } that the row shows.
function newCopy(state, text, generation, before, pictures = [], repeats = null, file = null) {
  state.nextSentId = (state.nextSentId ?? 0) + 1;
  return { id: `sent-${state.nextSentId}`, session: state.id, text, generation, before, pictures, file, repeats, delivery: "sent", stage: "queued", line: "",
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
export function addToOutbox(state, text, generation, pictures, repeats, file) {
  const copy = newCopy(state, text.replace(/^(?:[ \t]*\n)+/, ""), generation, knownEntries(state), pictures, repeats, file);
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

export function settle(copy, delivery, line = "", stage = "answered") {
  copy.stage = stage;
  copy.delivery = delivery;
  copy.line = { sent: line, unsent: line || UNSENT, unsure: UNSURE, delivered: line }[delivery] ?? "";
}

// The reason of a text that the server refused without words for the person, or "" when the status says no more than UNSENT.
export function refusedSend({ status, error }) {
  if (status === 404) return CHAT_GONE;
  if (status !== 409) return "";
  return error === "write_off" ? WRITE_OFF : TAKES_NONE;
}

// The sentence of a refusal with the name of the chat in it. The server (parlor_room/messages.py) does not know that name.
export function namedRefusal(sentence, label) {
  return sentence === "Send provider commands from the terminal." ? `Send ${label} commands from the terminal.` : sentence;
}

// --- The change of a message that waits in the queue of Codex ---
// `edit` is the reference from the receipt of the send, and the only name by which the server changes the message. `change`
// is "edit" or "remove" while its request runs, `tried` the text that such an edit asked for, and `editor` { text } the open
// editor of the row. `doubt` says why nobody knows what became of the message, and `leftAt` is there while the transcript
// gets its first chance to show a message that left the queue.

export const editReference = value => typeof value === "string" && /^[0-9a-f]{32}$/.test(value) ? value : null;

// Without a connection no new change starts. An open editor stays, because a stream that is replaced for a moment would
// else close the keyboard of a phone.
export function canChange(state, copy) {
  return Boolean(copy.edit) && copy.delivery === "delivered" && copy.stage === "answered" && Boolean(copy.text.trim())
    && !attached(copy).length && state.canSend === true && Boolean(state.generation) && copy.generation === state.generation
    && (state.connection === "connected" || Boolean(copy.editor || copy.change));
}

// No second change follows, and the row offers what each uncertain message offers.
export function doubtChange(copy, words) {
  copy.edit = copy.change = copy.editor = null;
  copy.doubt = words;
  settle(copy, "unsure");
}

// True for a picture or a file that neither the server nor this page has any more.
export const picturesLost = copy => attached(copy).some(item => !item.file && !item.id);

export const lostLine = copy => copy.file ? FILE_LOST : PICTURE_LOST;

// An uncertain send can still own its uploads. An edited draft needs uploads of its own.
export function draftAttachments(copy) {
  const local = item => copy.delivery === "unsure" || copy.repeats
    ? { ...item, clientId: newPictureId(), id: null, at: 0 } : { ...item };
  return { draftFile: copy.file ? local(copy.file) : null, draftPictures: (copy.pictures ?? []).map(local) };
}

// The agent of the chat that a message belongs to, by the name of its program.
function agentOf(copy) {
  const provider = getState().sessions?.find(session => session.id === copy.session)?.provider;
  return { claude: "Claude", codex: "Codex", gemini: "Gemini" }[provider] ?? "This agent";
}

// What the line says when a message with pictures was not sent. `answer` is the one of the server, if there is one.
function pictureLine(copy, answer) {
  const later = answer?.reason === "picture_later";
  const reason = later ? `${agentOf(copy)} takes no picture in this step. Send it again in a moment.`
    : { draft: "The terminal has a draft.", attached: PICTURE_LEFT }[answer?.reason] ?? PICTURE_UNSENT;
  return [reason, answer?.aside === true && PICTURE_ASIDE].filter(Boolean).join(" ");
}

// The same line for a message with pictures or with a file.
export function unsentLine(copy, answer) {
  if (!copy.file) return pictureLine(copy, answer);
  return FILE_UNSENT;
}

// Older tabs saved the whole receipt as their reason.
function unsentReason(line) {
  return typeof line === "string" ? line.replace(/^Not sent\.\s*/, "").replace(/\s*Tap to (?:try again|get the text back)$/, "") : "";
}

// An uncertain picture or file submission keeps its row while the server makes copies for the new one.
export function sendOnceMore(state, copy, generation) {
  const uncertain = attached(copy).length && copy.delivery === "unsure";
  if (!uncertain) state.outbox = (state.outbox ?? []).filter(item => item !== copy);
  const status = uncertain ? state.submissions?.find(row => row?.id === copy.mark) : undefined;
  // A second send that the server does not know cannot be named. Its attachments are still those of the one before.
  const repeats = uncertain && (status || !copy.repeats) ? copy.mark : copy.repeats;
  const ids = status?.picture_ids ?? status?.file_ids;
  const pictures = copy.pictures.map((picture, index) => ({ ...picture, id: ids?.[index] ?? picture.id }));
  const file = copy.file && { ...copy.file, id: ids?.[0] ?? copy.file.id };
  if (uncertain) settle(copy, "unsure");
  return addToOutbox(state, copy.text, generation, pictures, repeats, file);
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
  const kept = copies.filter(copy => same || (attached(copy).length && known.has(copy.mark)));
  state.outbox = [...kept, ...(state.outbox ?? [])];
  const lost = copies.filter(copy => !kept.includes(copy) && copy.delivery !== "delivered").map(copy => copy.text).filter(Boolean);
  if (lost.length) state.recoveredDrafts = [...(state.recoveredDrafts ?? []), ...lost];
}

// One entry of the transcript can bring several messages, joined with a line break. `words` gives the text of a copy.
function broughtBy(item, copies, words = copy => copy.text) {
  const target = sameText(item.text);
  for (let start = 0; start < copies.length; start++) {
    let combined = "";
    for (let end = start; end < copies.length && !copies[end].before.has(item.id); end++) {
      combined = end === start ? words(copies[end]) : `${combined}\n${words(copies[end])}`;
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
function reconcileAttached(state, matched) {
  if (!state?.outbox?.some(copy => attached(copy).length)) return false;
  let changed = false;
  const submissions = new Map((state.submissions ?? []).map(row => [row?.id, row]));
  const entries = new Map([...(state.older ?? []), ...(state.events ?? [])]
    .filter(item => isUserTranscriptEntry(item) && (item.pictures?.length || item.file))
    .map(item => [item.message_id ?? item.id, item]));
  state.outbox = state.outbox.filter(copy => {
    if (!attached(copy).length) return true;
    const submission = submissions.get(copy.mark);
    if (submission?.message_id && copy.messageId !== submission.message_id) {
      copy.messageId = submission.message_id;
      changed = true;
    }
    // The server can have forgotten a file that the transcript names; it still says which message the entry shows.
    const item = entries.get(copy.messageId)
      ?? (copy.file && [...entries.values()].find(entry => entry.file && state.sentAs?.[entry.id] === copy.mark));
    if (item) {
      moveLaterCopies(state, item, row => row === copy);
      matched.add(item.id);
      changed = true;
      return false;
    }
    const now = submission?.state;
    if (copy.stage === "answered" && ["sent", "unsure"].includes(copy.delivery)
      && now !== copy.delivery && ["delivered", "unsent", "unsure"].includes(now)) {
      settle(copy, now, now === "unsent" ? unsentLine(copy) : "");
      changed = true;
    }
    return true;
  });
  return changed;
}

// The messages that left the agent's queue unread: somebody took them out of the queue, or the session ended, and
// nobody has read them. A message that may have arrived is never one of these. Each text goes back into the draft of
// its chat, before the draft that is there, and the copies go to the composer: it draws the text in the box, ready to
// change, and says that the files of a message with pictures are gone.
export function unreadReturns(state) {
  // A new generation holds the messages (holdOutbox), and one of them can be unread too.
  const back = (state?.takenBack?.length ? [...(state.heldMessages?.copies ?? []), ...(state.outbox ?? [])] : [])
    .filter(copy => state.takenBack.includes(copy.mark) && ["sent", "delivered"].includes(copy.delivery));
  if (!back.length) return back;
  state.outbox = (state.outbox ?? []).filter(copy => !back.includes(copy));
  if (state.heldMessages) state.heldMessages.copies = state.heldMessages.copies.filter(copy => !back.includes(copy));
  // Text from before a change waits for the person's look, and so does a draft from before one.
  const current = state.generation ?? state.lastGeneration;
  const older = back.find(copy => copy.generation !== current);
  if (older) state.draftGeneration = older.generation;
  else if (!state.draft?.trim() && !state.draftPictures?.length && !state.draftFile) state.draftGeneration = current;
  state.draft = [...back.map(copy => copy.text), state.draft ?? ""].filter(text => text.trim()).join("\n");
  state.unreadBack = [...(state.unreadBack ?? []), ...back];
  return back;
}

// Moves each message to its next state. An entry of the transcript takes the place of its message and keeps the mark
// (`state.matchedEventIds`). The server reports only on the newest message that the session took, from any device, and names
// it (`state.deliveryId`). Returns true when a row changed.
export function reconcileOutbox(state) {
  // The agent had the message in its queue, and somebody took it out or the session ended. Nobody has read it, so
  // its text goes back into the draft of its chat, and the composer draws it in the box. This comes before release,
  // which drops a delivered message of another conversation.
  let changed = unreadReturns(state).length > 0;
  if (state?.heldMessages && (state.events?.length || !state.heldMessages.ids.size)) {
    release(state);
    changed = true;
  }
  const named = state?.deliveryId && state.outbox?.find(copy => copy.mark === state.deliveryId
    && (copy.stage === "answered" || copy.delivery === "unsure"));
  const now = { confirmed: "delivered", unconfirmed: "unsure" }[state?.delivery];
  if (named && now && !named.doubt && !state.takenBack?.includes(named.mark)
    && ["sent", "unsure"].includes(named.delivery) && named.delivery !== now) {
    // What the answer said about the queue stays true.
    settle(named, now, now === "delivered" && named.line === QUEUED ? QUEUED : "", named.stage);
    changed = true;
  }
  const matched = state?.matchedEventIds ?? new Set();
  const others = state ? state.othersEventIds ??= new Set() : null;
  if (reconcileAttached(state, matched)) changed = true;
  for (const item of state?.outbox?.length ? state.events ?? [] : []) {
    if (!isUserTranscriptEntry(item) || item.pictures?.length || item.file || matched.has(item.id)) continue;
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
    // Not one that never left, and not one still without its answer: a send whose answer has not come back is matched
    // by its ID alone, for an equal text can belong to another device. Of two messages with the same text, the one on
    // its way comes before the uncertain one.
    const waiting = state.outbox.filter(copy => copy.stage === "answered" && copy.delivery !== "unsent"
      && !attached(copy).length);
    // A message with a `doubt` was in the queue, where it can wait for the whole of a long turn.
    const soon = copy => copy.delivery !== "unsure" || !item.timestamp
      || (item.timestamp > copy.at - CLOCKS_S && (copy.doubt || item.timestamp < copy.at + LATE_ENTRY_S));
    const find = words => broughtBy(item, waiting.filter(copy => copy.delivery !== "unsure"), words)
      ?? broughtBy(item, waiting.filter(soon), words);
    // After an edit without an answer the agent can have read either text.
    const brought = find() ?? find(copy => copy.tried ?? copy.text);
    if (!brought) continue;
    moveLaterCopies(state, item, copy => brought.includes(copy));
    matched.add(item.id);
    state.outbox = state.outbox.filter(copy => !brought.includes(copy));
    changed = true;
  }
  if (changed) saveOutbox(state);
  return changed;
}

// The press on a waiting row names the chat, the generation and the reference that the row was drawn with.
function changeOf(state, copy, change) {
  const asked = { edit: copy.edit, generation: copy.generation };
  return (action, text) => change(state, copy, asked, action, text);
}

// NOT_REPEATED stays a status line because the first send may have arrived. A row has the keys `change`, `editor` and `busy`
// only while its message can be changed.
export function outboxRows(state, again, change) {
  return (state.outbox ?? []).map(copy => ({
    id: copy.id, role: "user", text: copy.text,
    // A message that just left the queue was most likely read, and the conversation shows it in a moment: no warning yet.
    ...(copy.leftAt ? { sent: true, delivery: "sent", line: "" }
      : { sent: copy.delivery === "sent", delivery: copy.delivery, line: copy.line }),
    again: copy.line && !copy.leftAt && copy.line !== NOT_REPEATED && !["sent", "delivered"].includes(copy.delivery)
      ? copy.again ??= (action) => again(state, copy, action) : undefined,
    canResend: !picturesLost(copy),
    ...(copy.doubt ? { doubt: copy.doubt } : {}),
    ...(change && canChange(state, copy) ? { change: copy.onChange ??= changeOf(state, copy, change),
      editor: copy.editor ?? null, busy: copy.change ?? null } : {}),
    ...(copy.pictures.length ? { pictures: copy.pictures, session: state.id } : {}),
    ...(copy.file ? { file: copy.file } : {}),
  }));
}

// Asked of a row, not of its message: a row that just left the queue still says "sent" (outboxRows).
export const didNotArrive = row => row.delivery === "unsent" || row.delivery === "unsure";

// The entries of the transcript with the rows of the outbox. A message that did not arrive stands behind its saved entry, or
// by its send time when that entry is not there. The others stand at the end.
export function rowsInOrder(transcript, state, again, change) {
  const rows = outboxRows(state, again, change);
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

// --- What stands in the box of the agent ---
// The terminal of an agent can hold a draft that nobody sent: a text that a person typed there, or the pictures of a send
// that stopped half way. A strip over the message box offers to look at it, to take it over into the message box, or to clear
// it. The server gives the draft only in the answer to a look (parlor_room/sessions_api.py). The page keeps it in
// `state.agentBox` while the strip shows it, and in no storage: { look, busy, note, error, undo }. `look` is that answer,
// `undo` the fingerprint with which the draft that Claude Code saved can be put back. Take never sends anything.

const AGENT_BOX_WAITS = "Something is waiting in the agent's box";
const AGENT_BOX_SHOWN = "In the agent's box";
const AGENT_BOX_PICTURE = "A picture is in the agent's box";
const AGENT_BOX_ONLY_CLEAR = "It cannot be taken over, only cleared.";
const AGENT_BOX_MASKED = "The text is not shown: a part of it looks like an access code. It can only be cleared.";
const AGENT_BOX_FULL = "Your message box has no room for these pictures. Send or clear your draft first.";
// Claude Code keeps a cleared draft and puts it back by itself after the next message, of anybody.
const AGENT_BOX_ASIDE = "Claude keeps it aside and puts it back into its box after the next message.";
const AGENT_BOX_NOT_SURE = "The clear was not confirmed. The agent's box may still hold it: look at the terminal.";
const AGENT_BOX_UNKNOWN = "The agent's box could not be checked. Nothing was changed there.";
// Why the gate pressed no key, by its word (`AgentBox.box` in parlor_room/claude_terminal_parts.py).
const AGENT_BOX_REFUSED = {
  busy: "The agent is at work. Try again when it waits.",
  menu: "A question or a menu is open in the terminal. Answer it there first.",
  unreadable: "The agent's box cannot be read whole now. Look at the terminal.",
  stale: "The agent's box changed. Look again.",
  empty: "Nothing stands in the agent's box.",
  draft: "There is text in the agent's box, so the saved draft was not put back.",
  aside: "Another draft is put aside in the terminal already. Restore it there first.",
  narrow: "The terminal is too narrow to check this. Do it in the terminal.",
  off: "Browser input is off.",
  write_off: WRITE_OFF,
};
const AGENT_BOX_ANSWER_MS = 8000;
// The limits of a draft of the page (composer/ui-composer-parts.js): four pictures, and pictures or one file.
const AGENT_BOX_PICTURES = 4;
const AGENT_BOX_SIDE = 96;

// The gate says it with the field `box` of the snapshot. The status does not: a gate with a draft in the box still takes a
// message, so its status is "Connected".
const agentBoxWaits = (session, state) => session?.send === true && state?.connection === "connected" && state.box === true;

// The message of this tab whose pictures stand in the box, when the gate named its submission and the tab still has the
// file of each one. Without it a picture in the box is only a sign, which holds no pixel.
async function agentBoxOriginals(state, look) {
  const copy = look.submission && [...(state.outbox ?? []), ...(state.heldMessages?.copies ?? [])]
    .find(item => item.mark === look.submission);
  if (!copy || copy.file || copy.pictures?.length !== look.pictures) return null;
  const originals = await Promise.all(copy.pictures.map(async picture => {
    if (picture.file) return picture;
    if (!/^[0-9a-f]{32}$/.test(picture.id ?? "")) return null;
    const query = new URLSearchParams({ session: state.id, id: picture.id });
    try {
      const response = await fetch("/api/picture?" + query, { cache: "no-store" });
      if (response.ok && response.headers.get("Content-Type")?.startsWith("image/")) {
        const file = await response.blob();
        if (file.size) return { ...picture, file, id: null, at: 0, clientId: newPictureId() };
      }
    } catch {
      // A missing original leaves the picture available only for an explicit discard.
    }
    return null;
  }));
  return originals.every(Boolean) ? { ...copy, pictures: originals } : null;
}

// Why the draft cannot be taken over, or "". The box stays as it is then.
function agentBoxNoTake(state, look, copy) {
  if (look.masked) return AGENT_BOX_MASKED;
  if (look.aside) return AGENT_BOX_REFUSED.aside;
  if (!look.clear) return AGENT_BOX_REFUSED[look.reason] ?? AGENT_BOX_REFUSED.empty;
  if (look.pictures && !copy) return AGENT_BOX_ONLY_CLEAR;
  const waiting = state.draftPictures?.length ?? 0;
  return copy && (state.draftFile || waiting + copy.pictures.length > AGENT_BOX_PICTURES) ? AGENT_BOX_FULL : "";
}

// Puts the text behind the draft of the page, and the pictures behind its pictures, as an edited message gets its
// attachments back (draftAttachments). Keep the outbox copy until the clear is confirmed.
function agentBoxStage(state, look, copy) {
  const shown = getState().activeId === state.id;
  const before = shown ? message.value : state.draft ?? "";
  if (!before.trim() && !state.draftPictures?.length && !state.draftFile) {
    state.draftGeneration = state.generation ?? state.lastGeneration;
  }
  if (copy) {
    state.draftPictures = [...(state.draftPictures ?? []), ...draftAttachments(copy).draftPictures];
  }
  // A send can stop between its pictures and its text. Its row goes after the clear, so a text that is not in the box
  // comes along.
  const bare = text => (text ?? "").replace(/\s+/g, "");
  const unplaced = copy && !bare(look.text).includes(bare(copy.text)) ? copy.text : "";
  state.draft = [before, unplaced, look.text ?? ""].filter(text => text.length).join("\n");
  if (shown) message.value = state.draft;
}

function agentBoxAsk(session, generation, action, mark) {
  // The name of the field is bound apart, as in stopTurn (composer/ui-composer.js).
  const field = "token";
  return answered(request("/api/control", { session: session.id, action, generation, [field]: mark }),
    AGENT_BOX_ANSWER_MS);
}

// One press on the strip: "look", "take", "clear", "discard" (the press that names a picture without its original),
// "restore" or "close". A take and a clear first look, unless the strip shows a look already: the fingerprint of that
// look lets the gate refuse when the box is another one by then. The copy of a take stands in the message box before the
// gate is asked to clear, so a clear that fails loses nothing.
async function agentBoxPress(session, state, press, redraw) {
  const generation = state.generation;
  if (state.agentBox?.generation !== generation) state.agentBox = { generation };
  const view = state.agentBox ??= { generation };
  if (view.busy) return;
  if (press === "close") {
    state.agentBox = null;
    return redraw();
  }
  Object.assign(view, { busy: true, note: "", error: false });
  redraw();
  let staged = false;
  let pressing = false;
  try {
    if (press === "restore") {
      pressing = true;
      await agentBoxAsk(session, generation, "box_restore", view.undo ?? view.look?.fingerprint);
      return Object.assign(view, { undo: null, look: null, originals: null, note: "The draft is back in the agent's box." });
    }
    if (!view.look) {
      const { box } = await agentBoxAsk(session, generation, "box_look", newPictureId());
      view.originals = box.pictures && !box.masked ? await agentBoxOriginals(state, box) : null;
      view.look = box;
    }
    if (state.generation !== generation || state.agentBox !== view) return;
    const { look, originals: copy } = view;
    const why = press === "take" ? agentBoxNoTake(state, look, copy) : "";
    if (press === "look" || why || !look.clear || (press === "clear" && look.pictures && !copy)) {
      return Object.assign(view, { note: why });
    }
    // One clear empties the whole box, so the question also names a text that goes with the pictures.
    const named = (look.pictures === 1 ? "picture" : "pictures")
      + (look.masked || look.text?.trim() ? " and the text" : "");
    if (press !== "take" && look.pictures && !globalThis.confirm(`Clear the ${named} in the agent's box?`)) return;
    if (press === "take") {
      agentBoxStage(state, look, copy);
      staged = true;
    }
    Object.assign(view, { look: null, originals: null, undo: null });
    pressing = true;
    const cleared = (await agentBoxAsk(session, generation, "box_clear", look.fingerprint)).box;
    if (staged && copy) {
      state.outbox = (state.outbox ?? []).filter(item => item.mark !== copy.mark);
      if (state.heldMessages) state.heldMessages.copies = state.heldMessages.copies.filter(item => item.mark !== copy.mark);
      saveOutbox(state);
    }
    if (cleared.aside) view.undo = cleared.fingerprint;
    view.note = [staged ? "Taken over into your message box. Nothing was sent." : "Cleared.",
      cleared.aside && AGENT_BOX_ASIDE].filter(Boolean).join(" ");
  } catch (error) {
    if (error.status === 401) return upcalls("accessRequired").accessRequired();
    // The server refuses before a key is pressed. After every other failure of a clear nobody knows.
    const refused = error.status >= 400 && error.status < 500;
    const why = refused ? AGENT_BOX_REFUSED[error.error] ?? AGENT_BOX_UNKNOWN
      : !pressing ? AGENT_BOX_UNKNOWN : press === "restore" ? "Not confirmed. Look at the terminal." : AGENT_BOX_NOT_SURE;
    Object.assign(view, { look: null, originals: null });
    view.error = true;
    view.note = staged ? `The copy is in your message box. ${refused ? `${why} The source may still be in the agent's box.` : why}` : why;
  } finally {
    view.busy = false;
    redraw();
  }
}

const agentBoxNode = (tag, text, fields) => Object.assign(document.createElement(tag), { textContent: text }, fields);

// Draws the strip for the chat that is open. It is drawn again only when what it shows changed, so a button keeps the
// focus while the snapshots come. A page without the message box, as in a test of another part, has no strip.
export function drawAgentBox(session, state, redraw) {
  const form = globalThis.document?.getElementById?.("composer");
  if (!form?.before || !state) return;
  let strip = document.getElementById("agent-box");
  if (!strip) {
    strip = agentBoxNode("section", "", { id: "agent-box", className: "draft-recovery", hidden: true });
    strip.setAttribute("aria-label", "The agent's box");
    strip.style.maxHeight = "42vh";
    form.before(strip);
  }
  if (session.send !== true || state.agentBox?.generation !== state.generation) state.agentBox = null;
  const view = state.agentBox;
  const waits = agentBoxWaits(session, state);
  // A look shows the box as it stood. When the terminal has no draft any more, it shows nothing true.
  if (view?.look && !waits && !view.busy && !view.look.restore) Object.assign(view, { look: null, originals: null });
  const look = view?.look;
  const shown = Boolean(waits || look || view?.busy || view?.note);
  const copy = look && view.originals;
  const takeRefusal = look && agentBoxNoTake(state, look, copy);
  const drawn = JSON.stringify([session.id, shown, waits, view?.busy, view?.note, view?.error, look?.fingerprint,
    view?.undo, takeRefusal]);
  if (strip.dataset.drawn === drawn) return;
  strip.dataset.drawn = drawn;
  strip.hidden = !shown;
  if (!shown) return strip.replaceChildren();
  const button = (label, press, off = false) => agentBoxNode("button", label, { type: "button", className: "secondary",
    disabled: off || Boolean(view?.busy), onclick: () => void agentBoxPress(session, state, press, redraw) });
  const lone = Boolean(look?.pictures && !copy);
  const parts = [];
  if (look || waits && !view?.undo) {
    parts.push(agentBoxNode("p", lone ? AGENT_BOX_PICTURE : look ? AGENT_BOX_SHOWN : AGENT_BOX_WAITS));
  }
  if (look?.masked) parts.push(agentBoxNode("p", AGENT_BOX_MASKED));
  if (look?.text) {
    const text = agentBoxNode("p", look.text);
    // A long draft scrolls by itself, so the buttons below it stay in view.
    Object.assign(text.style, { whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: "14vh", overflowY: "auto" });
    text.tabIndex = 0;
    parts.push(text);
  }
  if (copy) {
    const pictures = agentBoxNode("p", "");
    render(copy.pictures.map((picture, index) => html`<${PictureCanvas} file=${picture.file} side=${AGENT_BOX_SIDE}
      label=${`Picture ${index + 1}`} place />`), pictures);
    parts.push(pictures);
  }
  if (lone) parts.push(agentBoxNode("p", AGENT_BOX_ONLY_CLEAR));
  if (takeRefusal && ![AGENT_BOX_ONLY_CLEAR, AGENT_BOX_MASKED, AGENT_BOX_REFUSED.aside,
    AGENT_BOX_REFUSED.empty].includes(takeRefusal) && takeRefusal !== view?.note) {
    parts.push(agentBoxNode("p", takeRefusal));
  }
  if (look && !look.masked && !look.text && !look.pictures) parts.push(agentBoxNode("p", AGENT_BOX_REFUSED.empty));
  if (look?.aside) parts.push(agentBoxNode("p", AGENT_BOX_REFUSED.aside));
  const note = view?.busy ? "Checking the terminal…" : view?.note;
  if (note) {
    const line = agentBoxNode("p", note, { className: view.error && !view.busy ? "notice error" : "notice" });
    line.setAttribute("role", "status");
    parts.push(line);
  }
  const buttons = lone ? [button("Clear picture", "discard", !look.clear), button("Close", "close")]
    : look ? [button("Take", "take", Boolean(takeRefusal)), button("Clear", "clear", !look.clear),
      ...(look.restore ? [button("Put it back", "restore")] : []), button("Close", "close")]
    : view?.undo ? [button("Put it back", "restore"), button("Close", "close")]
    : waits ? [button("Look", "look"), button("Take", "take"), button("Clear", "clear")]
    : [button("Close", "close")];
  const row = agentBoxNode("p", "");
  row.append(...buttons.flatMap(item => [item, " "]));
  strip.replaceChildren(...parts, row);
}
