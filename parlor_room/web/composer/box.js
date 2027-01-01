// The message box, shared by the view of a session and the view of a room (docs/architecture.md, section 5.4).
//
// ComposerBox({ viewId, kind, onSubmit, controls })
//   viewId    the entry the text belongs to
//   kind      "session" or "room". A room has no Stop, whatever `controls` says.
//   onSubmit  called with the text on the sending key and on Send, also while Send is blocked: the view then says
//             why. The box never clears the text, because only the view knows whether the message went out.
//
// The keys. With a mouse as the main pointer, Enter sends and Shift+Enter makes a line. With a finger as the main
// pointer (`(pointer: coarse)`, as in core/stream.js) the keyboard on the screen has no Shift+Enter, so Enter makes a
// line and the arrow sends. A phone or a tablet with a real keyboard cannot be told apart safely, so Ctrl+Enter and
// Cmd+Enter send on every device. A key that the mention picker took, and one in the middle of an input method's
// word, is left alone. A key that is held down presses once: its repeats send nothing until the key is free and
// pressed again, and a repeat that adds a line is the browser's.
//   controls  what the view decides:
//     disabled, placeholder   the text field
//     reason                  why Send is blocked, or ""
//     onInput(text)           after each edit
//     multiline               false: no key adds a line. Shift+Enter calls onRefusedLine(), and Enter sends also
//                             under a finger
//     text                    session: the text in the field
//     stop, onStop            session: { disabled } while a turn can be stopped, else null. Stop then has the place of
//                             Send for as long as the text is blank
//     actions                 room: more buttons for the row of Send
//     pictures                session: { offered, label, items, note, onAdd, onRemove, file, files, refusal, onRemoveFile,
//                             onGoOn } or null. `offered` draws the "+", named `label`. Each of `items` waits above the text;
//                             one without its `file` is not ready yet. With one of them the text can be blank. `note` is one
//                             quiet line about a file that was not added. `file` is the one file that waits instead of
//                             pictures, `files` what the session says about files, and `refusal` { name, reason } the box of a
//                             file that was not added
//
// The text of a room is `drafts[viewId]` in the store. The text of a session stays in the field itself, because the
// v0.1 modules still read and write it there (core/legacy-dom.js).
import { useSlot } from "../core/slots.js";
import { createSlice, useStore } from "../core/store.js";
import { clearDrafts, readDraft, saveDraft } from "../lib/device-prefs.js";
import { PictureCanvas, fileFacts, isTextKind } from "../lib/pictures.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const draftsSlice = createSlice("drafts", {});
const unsavedDraftsSlice = createSlice("unsavedRoomDrafts", new Set());

function markSaved(viewId, saved) {
  unsavedDraftsSlice.update(unsaved => {
    if (unsaved.has(viewId) === !saved) return unsaved;
    const next = new Set(unsaved);
    if (saved) next.delete(viewId);
    else next.add(viewId);
    return next;
  });
}
// Room IDs whose saved draft was already read in this window, so switching back keeps what this window shows.
const restored = new Set();

const FINGER = "(pointer: coarse)";

// Whether a finger is the main pointer now. A tablet can get a mouse, or lose it, while the page is open, so a key
// press asks this again; the state here is only for the label of the Enter key on the screen.
function useFinger() {
  const [finger, setFinger] = useState(() => window.matchMedia(FINGER).matches);
  useEffect(() => {
    const query = window.matchMedia(FINGER);
    const changed = () => setFinger(query.matches);
    query.addEventListener("change", changed);
    changed();
    return () => query.removeEventListener("change", changed);
  }, []);
  return finger;
}

// Reads a room's saved draft into the store once per window, so two windows keep what each one shows.
export function restoreDraft(viewId) {
  if (!viewId || restored.has(viewId)) return;
  restored.add(viewId);
  const saved = readDraft(viewId, true);
  if (!saved) return;
  draftsSlice.update(drafts => Object.hasOwn(drafts, viewId) ? drafts : { ...drafts, [viewId]: saved });
}

// The one way to change a room's text from outside the box: `change` is the new text, or a function of the current one.
export function writeDraft(viewId, change) {
  if (typeof change === "function") restoreDraft(viewId);
  else if (viewId) restored.add(viewId);
  draftsSlice.update(drafts => {
    const current = drafts[viewId] ?? "";
    const next = typeof change === "function" ? change(current) : change;
    if (next === current) return drafts;
    markSaved(viewId, saveDraft(viewId, next, true));
    if (next) return { ...drafts, [viewId]: next };
    const { [viewId]: _, ...rest } = drafts;
    return rest;
  });
}

// Removes one room's draft from the store and from this browser (used when the room is deleted).
export function forgetDraft(viewId) {
  restored.delete(viewId);
  saveDraft(viewId, "", true);
  markSaved(viewId, true);
  draftsSlice.update(drafts => {
    if (!Object.hasOwn(drafts, viewId)) return drafts;
    const { [viewId]: _, ...rest } = drafts;
    return rest;
  });
}

// Removes every room draft from the store and every saved chat or room draft from this browser (used at sign-out).
export function clearRoomDrafts() {
  restored.clear();
  clearDrafts();
  unsavedDraftsSlice.update(unsaved => unsaved.size ? new Set() : unsaved);
  draftsSlice.update(drafts => Object.keys(drafts).length ? {} : drafts);
}

// The v0.1 modules and styles find the session's box by these ids. A room's box can be in the page at the same time,
// so its field gets an id of its own.
const SESSION_IDS = { form: "composer", field: "message", stop: "stop-turn", send: "send" };

// After a send the box is empty and the agent works, so Stop comes to the place under the finger. A press that began
// sooner than this after that was meant for Send.
const STOP_GUARD_MS = 1000;

// The presses of Stop that count. `shown` says whether Stop has the place of the arrow now. An event's `timeStamp` is on
// the clock of `performance.now()`, so a press that waited behind a slow draw still has the time when it began.
function useStopGuard(shown, viewId, onStop) {
  const shownAt = useRef(Infinity);
  const pressedAt = useRef(null);
  // The Stop of another chat is another button, also when no arrow was drawn in between.
  useLayoutEffect(() => {
    shownAt.current = shown ? performance.now() : Infinity;
  }, [shown, viewId]);
  return {
    onPointerDown(event) {
      pressedAt.current = event.timeStamp;
    },
    onKeyDown(event) {
      if (event.key !== "Enter" && event.key !== " ") return;
      // A key that is held can have gone down on another element.
      if (event.repeat) pressedAt.current ??= -Infinity;
      else pressedAt.current = event.timeStamp;
    },
    onClick(event) {
      // A screen reader can click with no pointer and no key before it. That click is the whole press.
      const began = pressedAt.current ?? event.timeStamp;
      pressedAt.current = null;
      if (began - shownAt.current >= STOP_GUARD_MS) onStop();
    },
  };
}

// A browser without `field-sizing: content` keeps the field at one line, so there the script gives it the height of its
// text. The `max-height` of the stylesheet still holds. Each edit draws the box with the new text, which measures again.
function useMeasuredHeight(field, text) {
  const measures = globalThis.CSS?.supports?.("field-sizing", "content") === false;
  function measure() {
    const node = field.current;
    if (!node) return;
    // `auto` lets the field shrink too. The form keeps its height meanwhile: else the history above it grows for a
    // moment, and one that stands at its end loses its place.
    const form = node.parentNode;
    form.style.minHeight = `${form.getBoundingClientRect().height}px`;
    // A scrollbar at the temporary one-line height would narrow the text and change how it wraps.
    const overflow = node.style.overflowY;
    node.style.overflowY = "hidden";
    node.style.height = "auto";
    node.style.height = `${node.scrollHeight}px`;
    node.style.overflowY = overflow ?? "";
    form.style.minHeight = "";
  }
  useLayoutEffect(() => {
    if (measures) measure();
  }, [measures, text]);
  // Another width wraps the text anew, and a box that was hidden had no height to measure. In the next frame, because
  // an observer must not change the size it watches.
  useLayoutEffect(() => {
    if (!measures) return undefined;
    const observer = new ResizeObserver(() => requestAnimationFrame(measure));
    observer.observe(field.current);
    return () => observer.disconnect();
  }, [measures]);
}

// Twice the size on the page, for a screen with small pixels.
const WAITING_SIDE = 144;

function WaitingPictures({ items, note, onRemove }) {
  return html`
    ${items.length > 0 && html`<ul aria-label="Pictures of the message">
      ${items.map((item, index) => html`<li key=${item.clientId} aria-busy=${item.file ? null : "true"}>
        ${item.file && html`<${PictureCanvas} file=${item.file} side=${WAITING_SIDE} label=${`Picture ${index + 1}`} place />`}
        <button type="button" class="picture-remove" title="Remove" aria-label=${`Remove picture ${index + 1}`}
          onClick=${() => onRemove(item)}><span class="close-cross" aria-hidden="true"></span></button>
      </li>`)}
    </ul>`}
    ${note ? html`<p class="picture-note" role="status">${note}</p>` : null}
  `;
}

const ASKS = "The agent may ask in its terminal before it reads this file.";
const TOOL = "The agent needs a tool on its computer to read this kind of file.";

// What the agent does first with this file, as far as the session says, or "".
function fileNote({ kind, size }, files) {
  const note = files?.notes?.[kind];
  if (note === "asks" || (isTextKind(kind) && files?.asks_over && size > files.asks_over)) return ASKS;
  return note === "tool" ? TOOL : "";
}

// The file that waits, for a look before it goes. Its name and content are text and never markup.
function WaitingFile({ file, files, onRemove }) {
  const text = isTextKind(file.kind);
  const note = fileNote(file, files);
  return html`
    <section class="composer-file" aria-label="File of the message" aria-busy=${file.reading ? "true" : null}>
      <header>
        <div><b class="file-name">${file.name}</b><small>${fileFacts(file)}</small></div>
        <button type="button" class="file-press" aria-label="Remove the file" onClick=${onRemove}>Remove</button>
      </header>
      ${text && !file.reading && html`<pre tabindex="0" aria-label="Content of the file">${file.preview}</pre>`}
      ${file.cut && html`<p class="file-cut">The rest is not shown here. The agent gets the whole file.</p>`}
      <p>Everyone who can read this chat can see this file's ${text ? "name and text" : "name"}. Leave out anything secret.</p>
      ${note && html`<p>${note}</p>`}
    </section>
  `;
}

function RefusedFile({ refusal, onAdd, onGoOn }) {
  return html`
    <div class="composer-file composer-refusal" role="alert">
      <b class="file-name">${refusal.name} was not added</b>
      <p>${refusal.reason}</p>
      <div>
        <button type="button" class="file-press" onClick=${onAdd}>Choose another file</button>
        <button type="button" class="file-press" onClick=${onGoOn}>Go on without a file</button>
      </div>
    </div>
  `;
}

export function ComposerBox({ viewId, kind, onSubmit, controls }) {
  const room = kind === "room";
  const ids = room ? { field: `message-${encodeURIComponent(viewId)}` } : SESSION_IDS;
  const field = useRef(null);
  const draft = useStore(({ drafts }) => drafts[viewId] ?? "");
  const roomUnsaved = useStore(({ unsavedRoomDrafts }) => room && unsavedRoomDrafts.has(viewId));
  useLayoutEffect(() => {
    if (room) restoreDraft(viewId);
  }, [room, viewId]);
  const extras = useSlot("composer-extra:room");
  const text = room ? draft : controls.text ?? "";
  const unsaved = text && (room ? roomUnsaved : controls.draftSaved === false);
  const warningId = `${ids.field}-save-warning`;
  const pictures = room ? null : controls.pictures;
  const waiting = pictures?.items ?? [];
  const addLabel = pictures?.label ?? "Add a picture";
  const empty = !text.trim() && !waiting.length && !pictures?.file;
  const reason = controls.reason || (empty ? "Type a message to send." : "");
  const stop = room ? null : controls.stop;
  const stopShown = Boolean(stop) && empty;
  const stopButton = useRef(null);
  const sendButton = useRef(null);
  const guard = useStopGuard(stopShown, viewId, () => {
    if (!stop?.disabled) controls.onStop?.();
  });
  // Read before the draw: a browser can drop the focus of a button as soon as it is hidden.
  const focused = document.activeElement;
  useLayoutEffect(() => {
    if (!focused || ![stopButton.current, sendButton.current].includes(focused)) return;
    (stopShown ? stopButton : sendButton).current.focus({ preventScroll: true });
  }, [stopShown]);

  function submit(event) {
    event.preventDefault();
    onSubmit(field.current.value);
  }

  useMeasuredHeight(field, text);

  function edit(event) {
    if (room) writeDraft(viewId, event.target.value);
    controls.onInput?.(event.target.value);
  }

  const lines = controls.multiline !== false;
  // What the Enter key of a keyboard on the screen says: a new line where it makes one.
  const enterKey = useFinger() && lines ? "enter" : "send";

  // The mention picker handles a key first and marks it with preventDefault.
  function press(event) {
    if (event.defaultPrevented || event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
    const modifier = event.ctrlKey || event.metaKey;
    // What the key asks for: a line, unless a modifier asks to send. The pointer is asked at the press, not at the
    // start of the page.
    const line = !modifier && (event.shiftKey || (lines && window.matchMedia(FINGER).matches));
    // A key that is held down presses once. The first press of a hold can be taken by a warning about a changed
    // conversation or by a choice in the mention list, so the repeats of that hold wait until the key is free and
    // pressed again. One that would send or be refused adds no line of its own; one that makes a line is the browser's.
    if (event.repeat) {
      if (!line || !lines) event.preventDefault();
      return;
    }
    if (!line) return submit(event);
    if (!lines) {
      event.preventDefault();
      controls.onRefusedLine?.();
    }
  }

  // Stop and Send share one place: one of the two is always hidden. Send is gray while the box is empty.
  // Neither gets the native `disabled`: a press on a blocked Send must still say why, and a gray Stop keeps the focus of
  // the keyboard. The mouse press is stopped so that the field keeps its focus and the phone keyboard stays open.
  const keepFocus = event => event.preventDefault();
  return html`
    <form id=${ids.form} class="composer" aria-label="Send a message" onSubmit=${submit}>
      <label class="visually-hidden" for=${ids.field}>Message</label>
      ${room && html`<div class="composer-extra">
        ${extras.map(Extra => html`<${Extra} viewId=${viewId} text=${text} field=${field} />`)}
      </div>`}
      ${waiting.length || pictures?.note ? html`<div class="composer-pictures">
        <${WaitingPictures} items=${waiting} note=${pictures.note} onRemove=${pictures.onRemove} />
      </div>` : null}
      ${pictures?.refusal ? html`<${RefusedFile} refusal=${pictures.refusal} onAdd=${pictures.onAdd} onGoOn=${pictures.onGoOn} />` : null}
      ${pictures?.file ? html`<${WaitingFile} file=${pictures.file} files=${pictures.files} onRemove=${pictures.onRemoveFile} />` : null}
      <textarea id=${ids.field} name="message" rows="1" placeholder=${controls.placeholder ?? "Message"}
        autocorrect="on" autocapitalize="sentences" spellcheck="true" enterkeyhint=${enterKey}
        aria-describedby=${unsaved ? warningId : null}
        disabled=${Boolean(controls.disabled)}
        ref=${field} onInput=${edit} onKeyDown=${press} ...${room ? { value: text } : {}} />
      <div class="composer-actions">
        ${pictures?.offered ? html`<button type="button" class="icon-button add-picture" title=${addLabel}
          aria-label=${addLabel} onClick=${pictures.onAdd}>+</button>` : null}
        ${room ? controls.actions : html`
          <button type="button" id=${ids.stop} class="icon-button send-button stop-turn" title="Stop" aria-label="Stop"
            ref=${stopButton} hidden=${!stopShown} aria-disabled=${stop?.disabled ? "true" : null}
            onMouseDown=${keepFocus} ...${guard}>
            <span class="stop-symbol" aria-hidden="true"></span>
          </button>`}
        <button type="submit" id=${ids.send} class="icon-button send-button" title=${reason || "Send"} aria-label="Send"
          ref=${sendButton} aria-disabled=${reason ? "true" : null} data-reason=${reason || null}
          hidden=${stopShown} onMouseDown=${keepFocus}>
          <span class="send-arrow" aria-hidden="true"></span>
        </button>
      </div>
      <div id=${warningId} class="composer-extra notice" role="status">${unsaved
        ? "Draft not saved on this device. Copy your text before closing or reloading."
        : null}</div>
    </form>
  `;
}
