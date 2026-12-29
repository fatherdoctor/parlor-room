// The composer of a session and the footer around it: the draft, Send and Stop, delivery notices and recovered
// drafts. ComposerBox (box.js) draws the box; this file decides what it shows.
import { cardsCover, renderApprovals } from "../approvals/ui-approvals.js";
import { answered, request } from "../core/api.js";
import {
  activityStatus, answerUpcalls, composer, conversationHistory, element, events, followSessions, message, notice, setNotice,
  textElement, upcalls,
} from "../core/legacy-dom.js";
import { followPictures, madeSmall, newPictureId, pickPictures, postPicture } from "../lib/pictures.js";
import { renderContextChips } from "../menu/session-details.js";
import { renderEvents, renderSessionStatus } from "../messages/ui-messages.js";
import {
  NOT_REPEATED, PICTURE_ASIDE, QUEUED, UNREAD_BACK, UNREAD_FILE, UNREAD_FILES_GONE, UNREAD_PICTURES, addToOutbox, askFor, attached,
  lostLine, picturesLost, pressedAgain, reconcileOutbox, saveOutbox, sendOnceMore, settle, unsentLine,
} from "../messages/ui-outbox.js";
import { html, render } from "../vendor/preact-htm.js";
import { ComposerBox } from "./box.js";

// The selected entry and the per-session states, read from the store. sessions/ui-sessions.js owns and writes them.
let active;
let states;
followSessions((entry, chats) => {
  active = entry;
  states = chats;
});
// A call into the module above this one (see core/legacy-dom.js). The name is bound through a pattern because the
// function has one plain declaration, in the module that owns it.
const { accessRequired } = upcalls("accessRequired");
// approvals/ui-approvals.js is below this module and redraws the footer after a decision.
// messages/ui-messages.js draws the line of a message that did not arrive.
answerUpcalls({ renderFooter, sendAgain });

// What the Stop button shows. renderTurnControls writes it and drawBox hands it to the box; it is not the element.
const stopButton = { hidden: true, disabled: false };

export let displayedRecovery;

// A reconnect, a terminal that dropped out for a moment, or a new conversation all give the live view a new
// generation. A draft typed before that waits for the operator: one press of Send adopts it, a reload is never needed.
export const STALE_DRAFT = "The session changed after you typed this. Check the conversation, then press Send to keep the draft.";
export const STALE_DRAFT_KEPT = "Draft kept for the conversation shown now. Press Send again to send it.";

export function sendBlockReason(session, state, draft = "") {
  if (!session || !state) return "Select a session.";
  if (!session.send) return state.status && state.status !== "Connected" ? state.status : "Read-only session.";
  if (state.connection !== "connected") {
    if (state.connection === "connecting") return "Connecting…";
    if (state.connection === "stalled") return "No recent updates. Waiting for connection…";
    return "Connection lost. Reconnecting…";
  }
  const hasDraft = Boolean(draft.trim() || state.draftPictures?.length || state.draftFile);
  if (hasDraft && state.generation && state.draftGeneration !== state.generation) return STALE_DRAFT;
  // While a session takes one message at a time, the next one waits in the conversation (emptyOutbox).
  // A draft of another conversation does not wait while none is shown.
  if (!state.canSend && (state.delivery !== "pending"
    || (hasDraft && !state.generation && state.draftGeneration !== state.generation))) {
    if (state.status &&state.status !== "Connected") return state.status;
    return !state.lastGeneration ? "Send from the terminal." : "Cannot send right now.";
  }
  // The question never goes alone after a file that was refused, unless the person says so.
  if (state.fileRefusal) return "The file was not added.";
  if (!hasDraft) {
    return "Type a message to send.";
  }
  if (state.draftFile) {
    if (!state.files) return "This session takes no files now.";
    if (state.draftFile.reading) return "Reading the file…";
    if (!draft.trim()) return "Type a question about the file.";
    // The server counts characters, not UTF-16 units, and a tab as four spaces (parlor_room/files.py, messages.py).
    if ([...draft.replaceAll("\t", "    ")].length > 4800) return "With a file the question can have 4,800 characters.";
  }
  if (state.draftPictures?.length && !state.pictures) return "This session takes no pictures now.";
  if (state.draftPictures?.some(picture => !picture.file)) return "Preparing the picture…";
  return "";
}

export function hasPermissionPrompt(state) {
  return (state.pendingCount ?? state.pending?.length ?? 0) > 0 ||
    ["A question is open in the terminal.", "Respond to the dialog in the terminal."].includes(state.status);
}

// One console line each time the reason changes, so a report of a stuck Send names its cause.
function logBlockReason(session, state, reason) {
  if (!state || state.loggedReason === reason) return;
  state.loggedReason = reason;
  console.info(reason ? `Parlor Room: Send blocked for ${session.id}: ${reason}` :
    `Parlor Room: Send ready for ${session.id}`);
}

// The phone never shows a button's title: a reason that stops a draft is written under the conversation.
function visibleBlockReason(session, state, reason) {
  if (!reason || !session?.send || !(message.value.trim() || state?.draftPictures?.length || state?.draftFile)) return "";
  // The box of the picture or the file shows these itself.
  return ["Preparing the picture…", "Reading the file…", "The file was not added."].includes(reason) ? "" : reason;
}

export function syncComposer() {
  const state = active && states.get(active.id);
  const canSubmit = active?.send && (state.canSend || state.delivery === "pending") && state.connection === "connected";
  const reason = sendBlockReason(active, state, message.value);
  if (active) logBlockReason(active, state, reason);
  drawBox({
    text: message.value,
    // Only a missing or read-only session locks the field. A field locked while connecting drops
    // focus, closes the phone keyboard and resets spell check; Send carries the block instead.
    disabled: !active?.send,
    reason,
    multiline: active?.multiline !== false,
    placeholder: !active ? "Select a session" : !active.send ? "Read-only session" :
      state.connection !== "connected" ? "Waiting for connection…" :
      canSubmit ? `Message ${active.label}` :
      !state.lastGeneration ? "Send from the terminal" : "Draft a message…",
  });
}

// The first draw takes over the form of index.html, so the elements that core/legacy-dom.js looked up stay the ones in
// the page. For Preact the form is the one child of this stand-in for its parent. So only the first draw reads the page,
// and each later one compares with the draw before. Preact's `replaceNode` would read the page at each draw: a new element
// then takes the first one of its tag that is there, and a canvas loses its size. The draw is done when this returns, so
// a caller can focus the field next. An unchanged attribute of the field is never written: a phone keyboard can restart
// its input session on such a write.
const boxRoot = {
  nodeType: 1, firstChild: composer, childNodes: [composer],
  insertBefore: (node, before) => composer.parentNode.insertBefore(node, before),
  appendChild: node => composer.parentNode.appendChild(node),
  removeChild: node => composer.parentNode.removeChild(node),
};

function drawBox(controls) {
  const stop = active && !stopButton.hidden ? { disabled: stopButton.disabled } : null;
  render(html`<${ComposerBox} viewId=${active?.id ?? ""} kind="session" onSubmit=${sendMessage} controls=${{
    ...controls, stop, onStop: stopTurn, onInput: editDraft, onRefusedLine: refuseLine, pictures: waitingPictures(),
  }} />`, boxRoot);
}

// --- The pictures or the file of a draft ---

const MAX_PICTURES = 4;
const MIXED = "A message holds pictures or one file.";
const TAKES_NEITHER = "This agent takes no pictures or files yet.";

// What the box shows of them: the "+" while the session takes something, and what waits. They stay with the state of
// their chat while another one is open, and go with it when the sign-in ends.
function waitingPictures() {
  const session = active;
  const state = session && states.get(session.id);
  if (!state) return null;
  const pictures = takesPictures(session, state);
  const files = takesFiles(session, state);
  const choose = () => chooseFiles(session, state);
  const redraw = () => {
    renderFooter();
    message.focus({ preventScroll: true });
  };
  return {
    offered: offersAdd(session, state), items: state.draftPictures ?? [], note: state.pictureNote ?? "",
    label: pictures && !files ? "Add a picture" : files && !pictures ? "Add a file" : "Add a picture or a file",
    file: state.draftFile ?? null, files: state.files ?? null, refusal: state.fileRefusal ?? null,
    onAdd: choose,
    onRemove: item => {
      dropPicture(state, item);
      state.pictureNote = "";
      redraw();
    },
    onRemoveFile: () => {
      dropFile(state);
      state.pictureNote = "";
      redraw();
    },
    onGoOn: () => {
      state.fileRefusal = null;
      redraw();
    },
  };
}

const takesPictures = (session, state) => session.send === true && state.pictures === true;
const takesFiles = (session, state) => session.send === true && Boolean(state.files);
// A Gemini session that takes neither has the "+" too: the person hears why.
const offersAdd = (session, state) => takesPictures(session, state) || takesFiles(session, state)
  || (session.send === true && session.provider === "gemini" && state.textOnly === true);

function chooseFiles(session, state) {
  const pictures = takesPictures(session, state);
  const files = takesFiles(session, state);
  if (!pictures && !files) return sayNote(state, TAKES_NEITHER);
  pickPictures({
    accept: [...(pictures ? ["image/*"] : []), ...(files ? state.files.kinds.map(kind => `.${kind}`) : [])].join(","),
    multiple: pictures, take: chosen => addChosen(session, state, chosen), done: () => message.focus({ preventScroll: true }),
  });
}

function redrawFor(state) {
  if (active && states.get(active.id) === state) renderFooter();
}

function sayNote(state, note) {
  state.pictureNote = note;
  redrawFor(state);
}

const extension = name => name.includes(".") ? name.slice(name.lastIndexOf(".") + 1).toLowerCase() : "";

// What the person chose, pasted or dropped. By its name each one is a file or a picture, and a message holds pictures
// or one file.
function addChosen(session, state, chosen) {
  const pictures = takesPictures(session, state);
  const files = takesFiles(session, state);
  if (!pictures && !files) return sayNote(state, TAKES_NEITHER);
  const isPicture = source => pictures && (!files || (!state.files.kinds.includes(extension(source.name))
    && (source.type.startsWith("image/") || /^(png|jpe?g|gif|webp|bmp|avif|hei[cf])$/.test(extension(source.name)))));
  if (isPicture(chosen[0])) {
    if (state.draftFile) return sayNote(state, MIXED);
    state.fileRefusal = null;
    const taken = chosen.filter(isPicture);
    void addPictures(state, taken);
    if (taken.length < chosen.length) sayNote(state, MIXED);
    return;
  }
  if (state.draftFile || state.draftPictures?.length) return sayNote(state, MIXED);
  void addFile(state, chosen[0]);
  if (chosen.length > 1) sayNote(state, MIXED);
}

// A draft that begins with what was added belongs to the conversation shown now.
function startDraft(state) {
  if (!state.draftPictures?.length && !state.draftFile && !state.draft?.trim()) {
    state.draftGeneration = state.generation ?? state.lastGeneration;
    state.feedback = null;
  }
}

function dropPicture(state, item) {
  state.draftPictures = (state.draftPictures ?? []).filter(other => other !== item);
  if (!state.draftPictures.length && !state.draft?.trim()) state.draftGeneration = null;
}

function dropFile(state) {
  state.draftFile = null;
  if (!state.draft?.trim()) state.draftGeneration = null;
}

// --- The file of a draft ---

// The limits of parlor_room/files.py. The server checks the whole file again.
const MAX_FILE_BYTES = 20 * 1024 * 1024;
const HEAD_BYTES = 64 * 1024;
const TEXT_KINDS = ["txt", "md", "csv"];
const PREVIEW_CHARS = 4000;
const NOT_TEXT = "It is not plain text.";
const BAD_NAME = "Its name has a character that cannot be sent.";
const BAD_KIND = "Only text, Markdown, CSV, PDF and office files can be added.";
// Control characters, but for tab, line feed, form feed and carriage return.
const CONTROLS = /[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]/;

// Why the file cannot be added, as far as its name and size say, or "". The name rules are those of `checked_name`.
function fileProblem({ name, size }, kinds) {
  // As Python's `isprintable`: of the separators only the plain space passes.
  if (/(?! )[\p{C}\p{Z}]|[/\\"]/u.test(name) || /^[.\- ]| $/.test(name)
    || [...name].length > 120 || new TextEncoder().encode(name).length > 200) return BAD_NAME;
  if (!kinds.includes(extension(name))) return BAD_KIND;
  // Rounded up, so that a file just over the limit does not read as one at it.
  if (size > MAX_FILE_BYTES) return `It is ${Math.ceil(size / 1024 / 102.4) / 10} MB. A file can be 20 MB at most.`;
  return size ? "" : "It is empty.";
}

function refuseFile(state, name, reason) {
  state.fileRefusal = { name, reason };
  redrawFor(state);
}

// The first part of a text file, as the server reads it, or null when it is no plain text.
async function readHead(source) {
  const bytes = await source.slice(0, HEAD_BYTES).arrayBuffer();
  const whole = source.size <= HEAD_BYTES;
  let text;
  try {
    // A character that is cut at the end of the first part is no fault.
    text = new TextDecoder("utf-8", { fatal: true }).decode(bytes, { stream: !whole });
  } catch {
    return null;
  }
  if (CONTROLS.test(text)) return null;
  text = text.replace(/\r\n?/g, "\n");
  const characters = [...text];
  return {
    preview: characters.slice(0, PREVIEW_CHARS).join(""),
    lines: whole ? text.split("\n").length - (text.endsWith("\n") || !text ? 1 : 0) : null,
    cut: !whole || characters.length > PREVIEW_CHARS,
  };
}

// `state` as for the pictures: another chat can be open before the file is read.
async function addFile(state, source) {
  state.fileRefusal = null;
  state.pictureNote = "";
  const { name, size } = source;
  const problem = fileProblem(source, state.files.kinds);
  if (problem) return refuseFile(state, name, problem);
  const kind = extension(name);
  const item = { clientId: newPictureId(), id: null, at: 0, file: source, name, kind, size, lines: null, preview: "",
    cut: false, reading: TEXT_KINDS.includes(kind) };
  startDraft(state);
  state.draftFile = item;
  redrawFor(state);
  if (!item.reading) return;
  let read, failed = NOT_TEXT;
  try {
    read = await readHead(source);
  } catch {
    failed = "It cannot be read here.";
  }
  // Removed, or gone with the sign-in, while it was read.
  if (state.draftFile !== item) return;
  if (!read) {
    dropFile(state);
    return refuseFile(state, name, failed);
  }
  Object.assign(item, read, { reading: false });
  redrawFor(state);
}

// `state` is the one of the chat that the person chose the files for: another chat can be open before they are ready.
async function addPictures(state, files) {
  const redraw = () => redrawFor(state);
  const waiting = state.draftPictures ?? [];
  const free = MAX_PICTURES - waiting.length;
  // Each has its place in the order at once, and no `file` until it is made small.
  const added = files.slice(0, free).map(source => ({ source,
    item: { clientId: newPictureId(), id: null, at: 0, file: null, width: 0, height: 0 } }));
  startDraft(state);
  state.draftPictures = [...waiting, ...added.map(({ item }) => item)];
  state.pictureNote = files.length > free ? "A message holds four pictures." : "";
  redraw();
  // One after the other: a phone has no memory for four large photos.
  for (const { source, item } of added) {
    if (!state.draftPictures.includes(item)) continue;
    try {
      Object.assign(item, await madeSmall(source));
    } catch {
      if (state.draftPictures.includes(item)) {
        dropPicture(state, item);
        state.pictureNote = "This picture cannot be opened here.";
      }
    }
    redraw();
  }
}

function renderActivity(state) {
  const reason = visibleBlockReason(active, state, sendBlockReason(active, state, message.value));
  const text = reason && (notice.hidden || notice.textContent !== reason) ? reason : "";
  if (activityStatus.textContent !== text) activityStatus.textContent = text;
  activityStatus.hidden = !text;
}

function renderTurnControls(state) {
  judgeStop(state);
  const token = state.controls?.stop;
  stopButton.hidden = typeof token !== "string";
  // One press for each token.
  stopButton.disabled = state.connection !== "connected" || Boolean(state.controlPending)
    || state.stopPress?.token === token;
}

// A turn that still has its token this long after the server took the stop did not stop.
const STOP_WAIT_MS = 8000;

// Whether the last snapshot shows that the turn of `token` is over. A snapshot of a slow or lost provider has no
// controls and cannot send: that says nothing about the turn.
function turnIsOver({ controls, canSend, status }, token) {
  if (typeof controls?.stop === "string") return controls.stop !== token;
  return controls ? !controls.active : Boolean(canSend) && status !== "Working";
}

// The word on a stop that the server took comes from the stream alone, so a stream that is not connected gives none.
// `state.stopPress` is the last press: its token, `given` once the server took it, and the line of a failed one.
function judgeStop(state) {
  const press = state.stopPress;
  if (!press?.given) return;
  press.timer ??= setTimeout(() => {
    press.late = true;
    if (active && states.get(active.id) === state) renderFooter();
  }, STOP_WAIT_MS);
  if (state.connection !== "connected") return;
  if (turnIsOver(state, press.token)) {
    clearTimeout(press.timer);
    press.given = false;
    // After "It still works." the end of the turn is not the work of the stop: the line only goes.
    if (!press.failed) state.feedback = { text: "Stopped.", error: false };
    else if (state.feedback === press.failed) state.feedback = null;
  } else if (press.late && !press.failed && state.controls?.stop === press.token) {
    state.feedback = press.failed = { text: "Could not stop. It still works.", error: true };
  }
}

async function stopTurn() {
  const session = active;
  if (!session) return;
  const state = states.get(session.id);
  const token = state.controls?.stop;
  if (typeof token !== "string" || state.connection !== "connected" || state.controlPending
    || state.stopPress?.token === token) return;
  const press = state.stopPress = { token };
  state.controlPending = true;
  state.feedback = { text: "Stopping…", error: false };
  renderFooter();
  try {
    await request("/api/control", { session: session.id, action: "stop", token, generation: state.generation });
    press.given = true;
  } catch (error) {
    if (error.status === 401) return accessRequired();
    // A 422 brings the whole sentence for the person. After it, and after no answer, the page judges nothing more.
    state.feedback = {
      text: error.status === 422 && typeof error.error === "string" ? error.error
        : "Could not stop: no answer. Look at the session.",
      error: true,
    };
  } finally {
    state.controlPending = false;
    if (active?.id === session.id) renderFooter();
  }
}

export function renderFooter() {
  if (!active) return;
  const state = states.get(active.id);
  takeUnreadBack(state);
  showDraftRecovery(state);
  renderSessionStatus(state, active.label);
  renderApprovals(active, state);
  renderTurnControls(state);
  renderContextChips(element("composer-context"), active, state);
  // Hides the actions of a reply that is still being written.
  events.dataset.working = String(Boolean(state.controls?.active || state.status === "Working"));
  if (state.feedback?.blocked && !sendBlockReason(active, state, message.value)) {
    state.feedback = null;
  }
  // A snapshot from just before a confirmed decision still says that the question is open. The person answered that one.
  // `resolved` holds only such questions: a snapshot without the question takes its ID out (core/stream.js).
  const answeredHere = !state.pending?.length && state.resolved?.size > 0;
  // The terminal can report a dialog independently of the permission cards.
  const separateWait = state.status === "Respond to the dialog in the terminal."
    || state.pendingCount > (state.pending?.length ?? 0) + (state.resolved?.size ?? 0);
  const inTerminal = state.connection === "connected" && (separateWait
    || (hasPermissionPrompt(state) && !answeredHere && !cardsCover(active, state)));
  const decision = state.feedback?.decision;
  // The line about one question must not stand beside the card of another one.
  if (decision && state.pending?.some(item => !decision.known.includes(String(item.id)))) state.feedback = null;
  if (!inTerminal) {
    if (state.feedback) state.feedback.beforeQuestion = true;
  } else if (state.feedback) {
    // No older line hides such a question. The reason of a stale draft then stands in the line of renderActivity.
    // The words after a press of Stop stay while its turn does.
    const { beforeQuestion, text } = state.feedback;
    const stopPressed = typeof state.controls?.stop === "string" && state.stopPress?.token === state.controls.stop;
    if ((beforeQuestion && !stopPressed) || text === STALE_DRAFT || (decision && decision.list !== state.pending)) {
      state.feedback = null;
    }
  }
  if (state.feedback) {
    const { text, error } = state.feedback;
    // The word on one question must not hide another one that has no card. The error lines name the terminal themselves.
    const others = state.pending?.filter(item => String(item.id) !== decision?.id) ?? [];
    // Nor does any other line that stays, such as the word on a stop. Only "Stopping…" stands alone: its verdict comes.
    const anotherWaits = inTerminal && (decision
      ? !error && (separateWait || decision.passed || (others.length > 0 && !cardsCover(active, { pending: others })))
      : text !== "Stopping…" && !text.includes("in the terminal"));
    setNotice(anotherWaits ? `${text} Answer permission prompts in the terminal.` : text, error);
  } else if (inTerminal) {
    // A question of a terminal session with a Stop to offer: one Escape says no to it (docs/designs/stop-a-turn.md,
    // section 4). Stop never says yes. Approvals that wait for a decision (`pending`) keep the old line, and so does
    // a Stop that cannot be pressed: the box shows it only while its text is blank, and one press uses up its token.
    const token = state.controls?.stop;
    setNotice(state.status === "A question is open in the terminal." && typeof token === "string"
      && !message.value.trim() && !state.draftPictures?.length && !state.draftFile && state.stopPress?.token !== token
      ?"Answer in the terminal, or press Stop: it says no and ends the turn."
      : "Answer permission prompts in the terminal.");
  } else {
    setNotice("");
  }
  renderActivity(state);
  syncComposer();
  // Messages that waited for a snapshot.
  if (state.outbox?.some(copy => copy.stage === "queued")) void emptyOutbox(active, state);
}

export function showDraftRecovery(state) {
  const drafts = state?.recoveredDrafts;
  if (drafts === displayedRecovery) return;
  displayedRecovery = drafts;
  const recovery = element("draft-recovery");
  element("recovered-drafts").replaceChildren(...(drafts ?? []).map(text => textElement("li", text)));
  recovery.hidden = !drafts?.length;
  recovery.open = false;
}

// The operator saw the conversation the page shows now and pressed Send: the draft belongs to it. The server
// still checks the generation, so a draft can never reach a conversation the page has not shown.
function keepStaleDraft(state) {
  state.draftGeneration = state.generation;
  state.feedback = { text: STALE_DRAFT_KEPT, error: false };
  renderFooter();
}

function sendMessage() {
  const session = active;
  const state = session && states.get(session.id);
  const reason = sendBlockReason(session, state, message.value);
  if (reason === STALE_DRAFT && state.generation) {
    keepStaleDraft(state);
    return;
  }
  if (reason) {
    if (state) {
      state.feedback = {
        text: reason,
        error: !state.canSend || state.connection !== "connected",
        blocked: true,
      };
      renderFooter();
      if (!message.disabled && !message.value.trim()) message.focus({ preventScroll: true });
    } else if (typeof setNotice === "function") {
      setNotice(reason, false);
    }
    return;
  }
  addToOutbox(state, message.value, state.draftGeneration, state.draftPictures, null, state.draftFile);
  state.draftPictures = [];
  state.draftFile = null;
  state.pictureNote = "";
  state.feedback = null;
  state.draft = message.value = "";
  state.draftGeneration = null;
  message.focus({ preventScroll: true });
  showOwnMessage(state);
  void emptyOutbox(session, state);
}

// The person's own message is always in sight at the moment it is sent.
function showOwnMessage(state) {
  // A window of older messages goes, and so does one that is still loading.
  state.found = state.finding = undefined;
  renderEvents(state);
  conversationHistory.scrollTop = conversationHistory.scrollHeight;
  renderFooter();
}

// Some sessions take no message before the last one is confirmed. What the stream brings after
// an open answer says so: a snapshot, or a heartbeat when nothing changed.
const mayTakeNext = state => !state.answerPending && (state.canSend || state.delivery !== "pending");

// Sends the waiting messages one after the other, so that they keep their order. Nothing is ever sent again by itself.
async function emptyOutbox(session, state) {
  if (state.emptying) return;
  state.emptying = true;
  try {
    for (let copy; mayTakeNext(state) && (copy = state.outbox?.find(item => item.stage === "queued"));) {
      await put(session, state, copy);
      if (states.get(session.id) !== state) return;
      saveOutbox(state);
      if (active?.id === session.id) {
        renderEvents(state);
        renderFooter();
      }
    }
  } finally {
    state.emptying = false;
  }
}

// Longer than the server waits for an agent (transcript.py, codex_adapter.py).
const SEND_ANSWER_MS = 15000;

async function put(session, state, copy) {
  if (copy.pictures?.length || copy.file) return putAttached(session, state, copy);
  if (globalThis.navigator?.onLine === false) return settle(copy, "unsent");
  askFor(state, copy);
  try {
    const answer = await answered(request("/api/send", { session: session.id, text: copy.text, generation: copy.generation, id: copy.mark }), SEND_ANSWER_MS);
    // A sign-out can have dropped this state. Its texts must not come back into the tab's storage (reconcileOutbox saves).
    if (states.get(session.id) !== state) return;
    settle(copy, answer?.delivery === "confirmed" ? "delivered" : "sent", answer?.queued === true ? QUEUED : "");
    state.answerPending = answer?.delivery === "pending" && state.deliveryId !== copy.mark;
    // A snapshot can have brought the message while the request ran, so the row goes now, as in putAttached: an entry
    // that arrived during the request is matched after the answer, and not at the next snapshot.
    reconcileOutbox(state);
  } catch (error) {
    // The server refuses a message before anything is typed. After every other failure nobody knows.
    const refused = error.status >= 400 && error.status < 500;
    if (error.status === 422 && /[\n\t]/.test(copy.text) && backToBox(session, state, copy, error.message)) return;
    settle(copy, refused ? "unsent" : "unsure", error.status === 422 ? `Not sent. ${error.message} Tap to try again` : "",
      refused ? "answered" : "asked");
    if (error.status === 401 && states.get(session.id) === state) signInEnded(state);
  }
}

// The server drops an upload that no message used after an hour. Before that a second try needs no new upload.
const UPLOAD_KEPT_MS = 30 * 60 * 1000;

// First the pictures or the file, then the message that names them. Until its one request goes out the agent can have nothing. After
// that the page only looks for the submission in the snapshots (reconcileOutbox) and never sends it again by itself.
async function putAttached(session, state, copy) {
  if (globalThis.navigator?.onLine === false) return settle(copy, "unsent", unsentLine(copy));
  try {
    // The attachments of a message that is sent once more are at the server.
    if (!copy.repeats) {
      copy.stage = "uploading";
      saveOutbox(state);
      for (const item of attached(copy)) {
        if (states.get(session.id) !== state) return;
        await upload(session, state, item, copy.file === item);
      }
    }
  } catch (error) {
    if ([409, 410].includes(error.status)) uploadAfresh(copy);
    const why = copy.file && refusedUpload(copy.file, error);
    settle(copy, "unsent", picturesLost(copy) ? lostLine(copy) : why ? `Not sent. ${why} Tap to try again` : unsentLine(copy));
    if (error.status === 401 && states.get(session.id) === state) signInEnded(state);
    return;
  }
  // The conversation or the sign-in can have ended during the upload, and the text is then with the recovered drafts.
  if (states.get(session.id) !== state || ![...(state.outbox ?? []), ...(state.heldMessages?.copies ?? [])].includes(copy)) return;
  askFor(state, copy);
  try {
    const answer = await answered(request("/api/send", {
      session: session.id, text: copy.text, generation: copy.generation, submission: copy.mark,
      ...(copy.file ? { file: copy.file.id } : { pictures: copy.pictures.map(picture => picture.id) }),
      ...(copy.repeats ? { again: copy.repeats } : {}),
    }), SEND_ANSWER_MS);
    if (states.get(session.id) !== state) return;
    // "sent": the line with the file went to the agent, and its transcript will show whether it arrived.
    const known = ["delivered", "unsent", ...(copy.file ? ["sent"] : [])].includes(answer?.state) ? answer.state : "unsure";
    settle(copy, known, known === "unsent" ? unsentLine(copy, answer) : answer?.queued === true ? QUEUED : "");
    // The row goes when the conversation has the message, so these words stand under it.
    if (answer?.aside === true && known !== "unsent") state.feedback = { text: PICTURE_ASIDE, error: false };
  } catch (error) {
    if (states.get(session.id) !== state) return;
    attachedSendFailed(copy, error);
    if (error.status === 401) return signInEnded(state);
  }
  // A snapshot can have brought the message, or its state, before this answer.
  reconcileOutbox(state);
}

// What an upload refusal says about the file, or "" for every other failure.
function refusedUpload({ kind }, { status, error }) {
  if (status === 413) return "It is too large. A file can be 20 MB at most.";
  if (status === 415) return error === "file_type" ? BAD_KIND
    : TEXT_KINDS.includes(kind) ? NOT_TEXT : "Its content does not fit its name, or it is protected.";
  if (status !== 422) return "";
  return { file_empty: "It is empty.", file_name: BAD_NAME }[error] ?? "The server refused the file.";
}

async function upload(session, state, picture, isFile) {
  const fresh = picture.id && Date.now() - picture.at < UPLOAD_KEPT_MS;
  // After a reload the page has no file. The server says whether it still has the upload.
  if (fresh || !picture.file) return;
  if (picture.id) Object.assign(picture, { clientId: newPictureId(), id: null });
  const query = new URLSearchParams({ session: session.id, client_id: picture.clientId });
  // The name goes in the body, before the bytes: an address can be logged on its way (parlor_room/files_api.py).
  const named = () => new Blob([encodeURIComponent(picture.name), "\n", picture.file]);
  const record = await (isFile ? postPicture(`/api/file?${query}`, named(), "application/octet-stream")
    : postPicture(`/api/picture?${query}`, picture.file));
  if (states.get(session.id) !== state) return;
  if (!/^[0-9a-f]{32}$/.test(record?.id ?? "")) throw new Error("The upload has no ID");
  Object.assign(picture, { id: record.id, at: Date.now() });
  saveOutbox(state);
}

// The server does not have these uploads for this message, so the next press sends the files again, when they are here.
function uploadAfresh(copy) {
  copy.repeats = null;
  const afresh = item => ({ ...item, clientId: newPictureId(), id: null, at: 0 });
  copy.pictures = copy.pictures.map(afresh);
  if (copy.file) copy.file = afresh(copy.file);
}

// A refusal comes before anything is typed. After every other failure nobody knows.
function attachedSendFailed(copy, error) {
  if (!(error.status >= 400 && error.status < 500)) return settle(copy, "unsure");
  // The named submission is not uncertain there, or never arrived, so no second send of it is named.
  if (error.error === "not_unsure") copy.repeats = null;
  const gone = ["picture_unavailable", "picture_gone", "file_unavailable", "file_gone"];
  if (!copy.repeats && gone.includes(error.error)) uploadAfresh(copy);
  // After `not_unsure` a picture or a file says that the first send may have arrived, and its row has no button
  // (outboxRows): a press could send the message a second time. Every other refusal stays a row that a press sends again.
  const sentence = error.status === 422 && /\s/.test(error.error ?? "") ? `Not sent. ${error.error} Tap to try again`
    : error.error === "not_unsure" ? NOT_REPEATED : unsentLine(copy);
  settle(copy, "unsent", picturesLost(copy) ? lostLine(copy) : sentence);
}

// The sign-in screen collects the texts of every chat first. Then the refused chat leaves no copy in the browser tab.
function signInEnded(state) {
  accessRequired();
  state.outbox = [];
  state.heldMessages = undefined;
  saveOutbox(state);
}

// A text with a line break or a tab that the server refused with a sentence: nothing of it was typed, and the person
// may want it as one line. It goes back into the box with that sentence, and its row goes.
// A box that already holds a new draft, a waiting file or pictures keeps them, and the message then stays a row that
// was not sent. The text keeps the generation it was sent with: a session that changed since asks the person again.
function backToBox(session, state, copy, sentence) {
  const shown = active?.id === session.id;
  if ((shown ? message.value : state.draft ?? "").trim()) return false;
  if (state.draftFile || state.draftPictures?.length) return false;
  state.outbox = state.outbox.filter(item => item !== copy);
  state.draft = copy.text;
  state.draftGeneration = copy.generation ?? state.generation ?? state.lastGeneration;
  if (shown) message.value = copy.text;
  state.feedback = { text: sentence, error: true };
  return true;
}

// A message that left the agent's queue unread: nobody has read it, so unreadReturns put its text back into the
// draft, before the draft that was there. The box shows it, ready to change, and the line says that the files of a
// message with pictures are gone. A message of pictures alone has no text to bring back, and its line says so.
function takeUnreadBack(state) {
  const back = state?.unreadBack;
  if (!back?.length) return;
  state.unreadBack = [];
  const text = back.some(copy => copy.text.trim());
  const files = back.some(copy => copy.pictures?.length);
  const file = back.some(copy => copy.file);
  message.value = state.draft ?? "";
  state.feedback = { text: !text ? UNREAD_PICTURES
    : [UNREAD_BACK, files && UNREAD_FILES_GONE, file && UNREAD_FILE].filter(Boolean).join(" "), error: false };
  message.focus({ preventScroll: true });
}

function sendAgain(state, copy) {
  if (attached(copy).length && picturesLost(copy)) return bringTextBack(state, copy);
  // The draft in the box plays no part, so the reason is asked for the text of the message, or for its pictures alone.
  const reason = sendBlockReason(active, { ...state, draftGeneration: state.generation, draftPictures: [],
    draftFile: null, fileRefusal: null }, copy.text.trim() ? copy.text : "Pictures")
    || (copy.pictures?.length && !state.pictures ? "This session takes no pictures now." : "")
    || (copy.file && !state.files ? "This session takes no files now." : "");
  const status = state.submissions?.find(row => row?.id === copy.mark);
  if (reason) setNotice(reason, true);
  else if (copy.repeats && copy.delivery === "unsure" && status && (status.picture_ids ?? status.file_ids)?.length !== attached(copy).length) {
    setNotice("Waiting for the state of this submission.", false);
  } else if (pressedAgain(copy)) {
    sendOnceMore(state, copy, state.generation);
    showOwnMessage(state);
    return void emptyOutbox(active, state);
  }
  renderEvents(state);
}

// Neither the page nor the server has the pictures or the file of this message, so only its text can go on.
function bringTextBack(state, copy) {
  const lost = copy.file ? "file" : "picture";
  if (!backToBox(active, state, copy, `The ${lost} is lost.${copy.text.trim() ? " Add it again." : ""}`)) {
    return setNotice("Send or clear the box first. Then this one comes back to it.", true);
  }
  saveOutbox(state);
  renderEvents(state);
  renderFooter();
  message.focus({ preventScroll: true });
}

// After each edit of the field: typing, a paste, or the dictation of the keyboard.
function editDraft() {
  if (!active) return;
  const state = states.get(active.id);
  if (!state.draft?.trim() || !message.value) {
    // Pictures that wait are a draft already, and it belongs to the conversation they were added in.
    if (!state.draftPictures?.length && !state.draftFile) state.draftGeneration = message.value ? (state.generation ?? state.lastGeneration) : null;
    state.feedback = null;
  }
  state.pictureNote = "";
  state.draft = message.value;
  renderFooter();
}

function refuseLine() {
  if (!active) return;
  const state = states.get(active.id);
  state.feedback = { text: "This provider accepts one line. Send multiple lines from the terminal.", error: true };
  renderFooter();
}

// The box needs no start here: index.html holds it locked and empty, and the first syncComposer draws over it.
export function initComposer() {
  const chosen = () => active && states.get(active.id);
  if (composer) followPictures(composer, {
    wants: () => Boolean(chosen()) && offersAdd(active, chosen()), take: files => addChosen(active, chosen(), files),
  });
  element("clear-recovered-drafts").addEventListener("click", () => {
    if (!active) {
      showDraftRecovery();
      return;
    }
    const state = states.get(active.id);
    state.recoveredDrafts = [];
    renderFooter();
    if (!message.disabled) message.focus({ preventScroll: true });
  });
}
