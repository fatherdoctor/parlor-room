// The message box, shared by the view of a session and the view of a room (docs/architecture.md, section 5.4).
//
// ComposerBox({ viewId, kind, onSubmit, controls })
//   viewId    the entry the text belongs to
//   kind      "session" or "room". A room has no Stop and no Voice, whatever `controls` says.
//   onSubmit  called with the text on Enter and on Send, also while Send is blocked: the view then says why. The box
//             never clears the text, because only the view knows whether the message went out.
//   controls  what the view decides:
//     disabled, placeholder   the text field
//     reason                  why Send is blocked, or ""
//     onInput(text)           after each edit
//     multiline               false: Shift+Enter adds no line and calls onRefusedLine()
//     text, working           session: the text in the field; a turn runs, so Send reads "Send now" on a desktop
//     stop, onStop            session: { disabled } while a turn can be stopped, else null
//     voice, onVoice          session: { listening, disabled } where voice entry is allowed, else null
//     before                  room: what stands before the text
//     actions                 room: more buttons for the row of Send
//
// Send is an arrow in a session and the word "Send" in a room.
//
// The text of a room is `drafts[viewId]` in the store. The text of a session stays in the field itself, because the
// v0.1 modules still read and write it there (core/legacy-dom.js).
import { useSlot } from "../core/slots.js";
import { createSlice, useStore } from "../core/store.js";
import { html, useRef } from "../vendor/preact-htm.js";

const draftsSlice = createSlice("drafts", {});

// The one way to change a room's text from outside the box: `change` is the new text, or a function of the current one.
export function writeDraft(viewId, change) {
  draftsSlice.update(drafts => {
    const current = drafts[viewId] ?? "";
    const next = typeof change === "function" ? change(current) : change;
    return next === current ? drafts : { ...drafts, [viewId]: next };
  });
}

// The v0.1 modules and styles find the session's box by these ids. A room's box can be in the page at the same time,
// so its field gets an id of its own.
const SESSION_IDS = { form: "composer", field: "message", stop: "stop-turn", voice: "voice", send: "send" };

export function ComposerBox({ viewId, kind, onSubmit, controls }) {
  const room = kind === "room";
  const ids = room ? { field: `message-${encodeURIComponent(viewId)}` } : SESSION_IDS;
  const field = useRef(null);
  const draft = useStore(({ drafts }) => drafts[viewId] ?? "");
  const extras = useSlot("composer-extra:room");
  const text = room ? draft : controls.text ?? "";
  const empty = !text.trim();
  const reason = controls.reason || (empty ? "Type a message to send." : "");
  const { stop, voice } = controls;

  function submit(event) {
    event.preventDefault();
    onSubmit(field.current.value);
  }

  function edit(event) {
    if (room) writeDraft(viewId, event.target.value);
    controls.onInput?.(event.target.value);
  }

  // The mention picker handles a key first and marks it with preventDefault.
  function press(event) {
    if (event.defaultPrevented || event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
    if (!event.shiftKey) return submit(event);
    if (controls.multiline === false) {
      event.preventDefault();
      controls.onRefusedLine?.();
    }
  }

  // Send never gets the native `disabled`: a press on a blocked Send must still say why. Its mouse press is stopped so
  // that the field keeps its focus and the phone keyboard stays open.
  return html`
    <form id=${ids.form} class="composer" aria-label="Send a message" onSubmit=${submit}>
      <label class="visually-hidden" for=${ids.field}>Message</label>
      ${room && html`<div class="composer-extra">
        ${extras.map(Extra => html`<${Extra} viewId=${viewId} text=${text} field=${field} />`)}
      </div>`}
      ${room && controls.before}
      <textarea id=${ids.field} name="message" rows="1" placeholder=${controls.placeholder ?? "Message"}
        autocorrect="on" autocapitalize="sentences" spellcheck="true" disabled=${Boolean(controls.disabled)}
        ref=${field} onInput=${edit} onKeyDown=${press} ...${room ? { value: text } : {}} />
      <div class="composer-actions">
        ${room ? controls.actions : html`
          <button type="button" id=${ids.stop} class="icon-button stop-turn" title="Stop current reply" aria-label="Stop"
            hidden=${!stop} disabled=${Boolean(stop?.disabled)} onClick=${() => controls.onStop?.()}>
            <span class="stop-symbol" aria-hidden="true"></span>
          </button>
          <button type="button" id=${ids.voice} class="secondary" hidden=${!empty || !voice}
            disabled=${Boolean(voice?.disabled)} onClick=${() => controls.onVoice?.()}>
            ${voice?.listening ? "Cancel" : "Voice"}
          </button>`}
        <button type="submit" id=${ids.send} class="icon-button send-button" title=${reason || "Send"} aria-label="Send"
          aria-disabled=${reason ? "true" : null} data-reason=${reason || null} data-turn=${String(Boolean(controls.working))}
          hidden=${!room && empty} onMouseDown=${event => event.preventDefault()}>
          ${room ? "Send" : html`<span class="send-arrow" aria-hidden="true"></span>`}
        </button>
      </div>
    </form>
  `;
}
