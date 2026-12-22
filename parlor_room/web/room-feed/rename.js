// The dialog "Name and icon": the face, the color, the name and the word after the "@" of one member, or how the person who
// runs the room is shown. It only asks the server to keep them. The room shows them at once or with the next snapshot, and no
// message goes to an agent.
import { useStore } from "../core/store.js";
import { allFaces, currentLook } from "../looks.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Face, memberName, text } from "./members.js";

// The words of LOOKS in site_config.py. The look of the page draws each one.
const COLORS = ["teal", "blue", "violet", "rose", "amber", "green", "slate", "brown"];
const capital = word => `${word[0].toUpperCase()}${word.slice(1)}`;

const REFUSED = {
  invalid_name: ["name", "1 to 40 visible characters; not You, operator, everyone or all."],
  name_taken: ["name", "Somebody in a room has this name. Choose another one."],
  invalid_handle: ["handle", "2 to 20 letters, digits or -; not everyone, all, operator, you, room or notice."],
  handle_taken: ["handle", "Another agent has this @ name. Choose another one."],
  invalid_look: ["look", "The room does not know this color."],
  invalid_face: ["face", "The room cannot store this face."],
};

// The words that the server keeps for itself (RESERVED_HANDLES in site_config.py).
const RESERVED = ["everyone", "all", "operator", "you", "room", "notice"];
const isAllowed = handle => /^[a-z0-9-]{2,20}$/.test(handle) && !RESERVED.includes(handle);

// What is typed or pasted in the field, without the "@" that already stands before it.
const typedHandle = value => value.toLowerCase().replace(/^[\s@]+/, "");

// The server's rule for a handle from a name: lower case, no accents, and a "-" for all other characters.
const handleFrom = words => words.toLowerCase().normalize("NFKD").replace(/\p{M}+/gu, "")
  .replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

// The short form of a chat name, or null: the first word, or the whole name when that word is too short or taken.
function offerFor(name, present, taken) {
  const first = handleFrom(name.trim().split(/\s+/)[0]);
  const offer = first.length < 2 || taken.includes(first) ? handleFrom(name) : first;
  return isAllowed(offer) && offer !== present && !taken.includes(offer) ? offer : null;
}

function refusal(error) {
  const [field, note] = REFUSED[error.error]
    ?? ["", error.status === 404 ? "Not available yet." : "This did not work. Try again."];
  return { field, note };
}

// The style file is asked for when a menu opens, so that it is there before the dialog is.
const STYLE = "/room-feed/rename.css";
export function loadRenameStyle() {
  if (document.querySelector(`link[href="${STYLE}"]`)) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = STYLE;
  document.head.append(link);
}

// `subject` is whom it is about: { id, role, profile: { name, look, face }, face, color, handle }, a member, the person from
// usePerson() or an entry of the chat list. `members` are those whose faces are taken, and `removed` those who were taken out and keep
// their handles. `save` gets { name, look, face }, with null for the standard, and `handle` when it changed, and fails with the error of the server. `title` and `hint` replace the words for a member.
export function RenameDialog({ subject, members = [], removed, title, hint, save, onClose }) {
  const look = useStore(currentLook);
  const dialog = useRef(null);
  const sent = useRef(false);
  const person = subject.role === "operator";
  // What was chosen stays through every snapshot. An empty name and a null are the values of the configuration.
  const [name, setName] = useState(text(subject.profile?.name) ?? "");
  const [nameTyped, setNameTyped] = useState(false);
  const [firstHandle] = useState(text(subject.handle) ?? "");
  const [handle, setHandle] = useState(firstHandle);
  const [color, setColor] = useState(subject.profile?.look ?? null);
  const [face, setFace] = useState(subject.profile?.face ?? null);
  const [refused, setRefused] = useState({ field: "", note: "" });

  // The focus goes to the chosen face, so that no keyboard covers the faces of a phone. At the end the browser gives it
  // back to what opened the dialog.
  useLayoutEffect(() => {
    dialog.current.showModal();
    dialog.current.querySelector('.face-choices [aria-pressed="true"], .name-form button')?.focus();
  }, []);
  useLayoutEffect(() => {
    if (refused.field) dialog.current.querySelector(`[data-part="${refused.field}"] :is(input, button)`)?.focus();
  }, [refused]);

  // A server that can change the handle says so with the key `handles`: the present one and the old ones that still work.
  const hasHandles = Array.isArray(subject.handles);
  // A member that was taken out keeps its handle. An old handle of another member is free.
  const taken = [...members.filter(({ id }) => id !== subject.id), ...(Array.isArray(removed) ? removed : [])]
    .map(other => text(other?.handle)?.toLowerCase()).filter(Boolean);
  const offer = hasHandles && nameTyped ? offerFor(name, subject.handle, taken) : null;

  function typeHandle({ target }) {
    const value = typedHandle(target.value);
    if (value !== target.value) {
      // Written here and not by the next draw, which would put the cursor at the end.
      const caret = typedHandle(target.value.slice(0, target.selectionStart)).length;
      target.value = value;
      target.setSelectionRange(caret, caret);
    }
    setHandle(value);
  }

  function takeOffer() {
    setHandle(offer);
    // The button goes now, and the focus must not go with it.
    dialog.current.querySelector('[data-part="handle"] input').focus();
  }

  async function send(event) {
    event.preventDefault();
    if (sent.current) return;
    sent.current = true;
    setRefused({ field: "", note: "" });
    const values = { name: name.trim() || null, look: color, face };
    // The route needs the other three each time. The handle goes only when the person changed it.
    if (hasHandles && handle.trim() !== firstHandle) values.handle = handle.trim() || null;
    try {
      await save(values);
    } catch (error) {
      sent.current = false;
      setRefused(refusal(error));
      return;
    }
    dialog.current?.close();
  }

  const note = field => html`<p class="field-note" id=${`rename-note-${field || "all"}`} role="alert">${
    refused.field === field ? refused.note : ""}</p>`;
  // No two members share a face while one is left (faceWords in looks.js), so a face in use cannot be had.
  const holders = new Map(members.filter(({ id }) => id !== subject.id).map(other => [other.face, memberName(other)]));
  const faces = look ? [...person ? [look.person] : [], ...allFaces(look)] : [];
  // With no choice, the face on the page is the one that the look gives.
  const drawn = { face: face ?? (person ? look?.person : subject.profile?.face ? "blank" : subject.face),
    color: color ?? (subject.profile?.look ? undefined : subject.color) };
  const standard = (value, set) => html`<button type="button" class="quiet" aria-pressed=${String(value === null)}
    onClick=${() => set(null)}>Standard</button>`;

  return html`
    <dialog class="room-dialog rename" ref=${dialog} aria-labelledby="rename-title" onClose=${onClose}>
      <form class="name-form" noValidate onSubmit=${send}>
        <div class="dialog-head" data-role=${person ? "operator" : "agent"}>
          <${Face} member=${drawn} />
          <h2 id="rename-title">${title ?? (person ? "Your name and icon" : `Name and icon of ${memberName(subject)}`)}</h2>
        </div>
        ${faces.length > 0 && html`<div data-part="face" role="group" aria-labelledby="rename-face" aria-describedby="rename-note-face">
          <div class="part-head"><p id="rename-face">Icon</p>${standard(face, setFace)}</div>
          <div class="face-choices" data-role=${person ? "operator" : "agent"}>
            ${faces.map(word => {
              const words = holders.has(word) ? `${capital(word)}, used by ${holders.get(word)}` : capital(word);
              const shown = face === word || (person && face === null && word === look.person);
              return html`<button type="button" class="secondary" key=${word} title=${words} aria-label=${words}
                aria-pressed=${String(shown)} disabled=${holders.has(word)} onClick=${() => setFace(word)}>
                <${Face} member=${{ face: word, color: drawn.color }} /></button>`;
            })}
          </div>
          ${note("face")}
        </div>`}
        <div data-part="look" role="group" aria-labelledby="rename-look" aria-describedby="rename-note-look">
          <div class="part-head"><p id="rename-look">Color${color && `: ${capital(color)}`}</p>${standard(color, setColor)}</div>
          <div class="colors">
            ${COLORS.map(word => html`<button type="button" class="secondary" key=${word} data-color=${word}
              title=${capital(word)} aria-label=${capital(word)} aria-pressed=${String(color === word)}
              onClick=${() => setColor(word)}></button>`)}
          </div>
          ${note("look")}
        </div>
        <div data-part="name">
          <div class="part-head"><label for="rename-name">Name</label>
            <button type="button" class="quiet" aria-pressed=${String(!name.trim())}
              onClick=${() => { setName(""); setNameTyped(true); }}>Standard</button></div>
          <input id="rename-name" type="text" autocomplete="off" value=${name}
            onInput=${event => { setName(event.target.value); setNameTyped(true); }}
            aria-invalid=${refused.field === "name" ? "true" : "false"} aria-describedby="rename-hint rename-note-name" />
          <p class="hint" id="rename-hint">${hint ?? (person ? 'Empty: "You". Only this page shows the name.'
            : html`Empty: the name from the configuration. ${!hasHandles && subject.handle && `@${subject.handle} stays.`}`)}</p>
          ${note("name")}
          ${offer && offer !== handle.trim() && html`<button type="button" class="secondary offer"
            onClick=${takeOffer}>Use @${offer}</button>`}
        </div>
        ${hasHandles && html`<div data-part="handle">
          <div class="part-head"><label for="rename-handle">@ name</label></div>
          <div class="at-name">
            <span aria-hidden="true">@</span>
            <input id="rename-handle" type="text" autocomplete="off" autocapitalize="none" spellcheck=${false}
              value=${handle} onInput=${typeHandle} aria-invalid=${refused.field === "handle" ? "true" : "false"}
              aria-describedby="rename-handle-hint rename-note-handle" />
          </div>
          <p class="hint" id="rename-handle-hint">2 to 20 letters, digits or -. The old name goes on to work until another agent takes it.</p>
          ${note("handle")}
        </div>`}
        ${note("")}
        <div class="actions">
          <button type="button" class="secondary" onClick=${() => dialog.current.close()}>Cancel</button>
          <button type="submit" class="primary" onClick=${event => {
            // The second press of a double click sends nothing, also when the first one was refused at once.
            if (event.detail > 1) event.preventDefault();
          }}>Save</button>
        </div>
      </form>
    </dialog>
  `;
}
