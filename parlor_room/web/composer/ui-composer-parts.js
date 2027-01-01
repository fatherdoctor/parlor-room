// The pictures and files of a composer draft, and the upload and send of a message that carries them.
// composer/ui-composer.js imports this module; it never imports back.
import { answered, request } from "../core/api.js";
import { followSessions, message, upcalls } from "../core/legacy-dom.js";
import { madeSmall, newPictureId, pickPictures, postPicture } from "../lib/pictures.js";
import {
  NOT_REPEATED, PICTURE_ASIDE, QUEUED, askFor, attached, lostLine, picturesLost, reconcileOutbox, saveOutbox, settle,
  unsentLine,
} from "../messages/ui-outbox.js";

// The selected entry and the per-session states, read from the store. sessions/ui-sessions.js owns and writes them.
let active;
let states;
followSessions((entry, chats) => {
  active = entry;
  states = chats;
});
// Calls into the modules above this one (see core/legacy-dom.js). The names are bound through a pattern because each
// function has one plain declaration, in the module that owns it.
const { accessRequired, renderFooter } = upcalls("accessRequired", "renderFooter");

// --- The pictures or the file of a draft ---

const MAX_PICTURES = 4;
const MIXED = "A message holds pictures or one file.";
const TAKES_NEITHER = "This agent takes no pictures or files yet.";

// What the box shows of them: the "+" while the session takes something, and what waits. They stay with the state of
// their chat while another one is open, and go with it when the sign-in ends.
export function waitingPictures() {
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
export const offersAdd = (session, state) => takesPictures(session, state) || takesFiles(session, state)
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
export function addChosen(session, state, chosen) {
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
const MAX_NAME_CHARS = 120;
const MAX_NAME_BYTES = 200;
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
  if (/(?! )[\p{C}\p{Z}]|[/\\"]/u.test(name) || /^[.\- ]| $/.test(name)) return BAD_NAME;
  // Both lengths are of the whole name, with the extension.
  const characters = [...name].length;
  if (characters > MAX_NAME_CHARS) {
    return `Its name has ${characters} characters, with the extension. It can have ${MAX_NAME_CHARS} at most. Shorten the name.`;
  }
  const bytes = new TextEncoder().encode(name).length;
  if (bytes > MAX_NAME_BYTES) {
    return `Its name takes ${bytes} bytes, with the extension. It can take ${MAX_NAME_BYTES} at most, and a letter with an `
      + "accent, a symbol or a letter of another script takes more than one. Shorten the name.";
  }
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

// --- Uploading and sending attachments ---

// Longer than the server waits for an agent (transcript.py, codex_adapter.py).
export const SEND_ANSWER_MS = 15000;

// The server drops an upload that no message used after an hour. Before that a second try needs no new upload.
const UPLOAD_KEPT_MS = 30 * 60 * 1000;

// First the pictures or the file, then the message that names them. Until its one request goes out the agent can have nothing. After
// that the page only looks for the submission in the snapshots (reconcileOutbox) and never sends it again by itself.
export async function putAttached(session, state, copy) {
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
    const why = uploadLimit(error) || (copy.file && refusedUpload(copy.file, error));
    settle(copy, "unsent", picturesLost(copy) ? lostLine(copy) : why ? why : unsentLine(copy));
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
    // A menu of Claude met it: nothing was typed, and its uploads are free again at the server. It waits like a text
    // message (put in ui-composer.js). One ID is one send for ever, so it gets a new one.
    const atMenu = known === "unsent" && session.provider === "claude" && answer.reason === "picture_later";
    if (atMenu) {
      settle(copy, "sent", "", "queued");
      copy.mark = newPictureId();
      state.answerPending = state.menuWait = true;
    } else {
      settle(copy, known, known === "unsent" ? unsentLine(copy, answer) : answer?.queued === true ? QUEUED : "");
    }
    // The row goes when the conversation has the message, so these words stand under it.
    if (answer?.aside === true && (atMenu || known !== "unsent")) state.feedback = { text: PICTURE_ASIDE, error: false };
  } catch (error) {
    if (states.get(session.id) !== state) return;
    attachedSendFailed(copy, error);
    if (error.status === 401) return signInEnded(state);
  }
  // A snapshot can have brought the message, or its state, before this answer.
  reconcileOutbox(state);
}

// What the person can do when the server takes no more uploads now, of pictures or of a file, or "" for every other failure.
function uploadLimit({ status, retry_after: wait }) {
  if (status === 507) return "The storage for uploads is full. Nothing was sent. Contact the operator.";
  if (status !== 429) return "";
  // A proxy can refuse too, and then no wait is known.
  if (!Number.isFinite(wait) || wait <= 0) return "Too many uploads. Nothing was sent. Try again later.";
  const [count, unit] = wait < 120 ? [Math.ceil(wait), "second"] : [Math.ceil(wait / 60), "minute"];
  return `Too many uploads. Nothing was sent. Try again after ${count} ${unit}${count === 1 ? "" : "s"}.`;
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
  const sentence = error.status === 422 && /\s/.test(error.error ?? "") ? error.error
    : error.error === "not_unsure" ? NOT_REPEATED : unsentLine(copy);
  settle(copy, "unsent", sentence !== NOT_REPEATED && picturesLost(copy) ? lostLine(copy) : sentence);
}

// The sign-in screen collects the texts of every chat first. Then the refused chat leaves no copy in the browser tab.
export function signInEnded(state) {
  accessRequired();
  state.outbox = [];
  state.heldMessages = undefined;
  saveOutbox(state);
}
