// The dialog behind Rename in the menu of a face: the name, the word after the "@", the color and the face of one member.
// It only asks the server to keep them. The room shows them with the next snapshot, and no message goes to the agent.
import { request } from "../core/api.js";
import { useStore } from "../core/store.js";
import { currentLook } from "../looks.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Face, memberName, text } from "./members.js";

// The words of LOOKS in site_config.py. The look of the page draws each one.
const COLORS = ["teal", "blue", "violet", "rose", "amber", "green", "slate", "brown"];
const capital = word => `${word[0].toUpperCase()}${word.slice(1)}`;

const REFUSED = {
  invalid_name: ["name", "1 to 40 visible characters; not You, operator, everyone or all."],
  name_taken: ["name", "Another member has this name. Choose another one."],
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

export function RenameDialog({ roomId, member, members, onClose }) {
  const look = useStore(currentLook);
  const dialog = useRef(null);
  const sent = useRef(false);
  // What the person chose stays through every snapshot. An empty name and a null are the values of the configuration.
  const [name, setName] = useState(text(member.profile?.name) ?? "");
  const [nameTyped, setNameTyped] = useState(false);
  const [firstHandle] = useState(text(member.handle) ?? "");
  const [handle, setHandle] = useState(firstHandle);
  const [color, setColor] = useState(member.profile?.look ?? null);
  const [face, setFace] = useState(member.profile?.face ?? null);
  const [refused, setRefused] = useState({ field: "", note: "" });

  // The browser puts the focus on the name, and at the end gives it back to the face that opened the menu.
  useLayoutEffect(() => { dialog.current.showModal(); }, []);
  useLayoutEffect(() => {
    if (refused.field) dialog.current.querySelector(`[data-part="${refused.field}"] :is(input, button)`)?.focus();
  }, [refused]);

  // A server that can change the handle says so with the key `handles`: the present one and the old ones that still work.
  const hasHandles = Array.isArray(member.handles);
  // A member that was taken out keeps its handle. An old handle of another member is free.
  const removed = useStore(state => state.rooms?.[roomId]?.removed);
  const taken = [...members.filter(({ id }) => id !== member.id), ...(Array.isArray(removed) ? removed : [])]
    .map(other => text(other?.handle)?.toLowerCase()).filter(Boolean);
  const offer = hasHandles && nameTyped ? offerFor(name, member.handle, taken) : null;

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

  async function save(event) {
    event.preventDefault();
    if (sent.current) return;
    sent.current = true;
    setRefused({ field: "", note: "" });
    const body = { room: roomId, member: member.id, name: name.trim() || null, look: color, face };
    // The route needs the other three each time. The handle goes only when the person changed it.
    if (hasHandles && handle.trim() !== firstHandle) body.handle = handle.trim() || null;
    try {
      await request("/api/room/profile", body);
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
  const holders = new Map(members.filter(({ id }) => id !== member.id).map(other => [other.face, memberName(other)]));
  const faces = look?.faces ?? [];

  return html`
    <dialog class="room-dialog rename" ref=${dialog} aria-labelledby="rename-title" onClose=${onClose}>
      <form class="name-form" noValidate onSubmit=${save}>
        <h2 id="rename-title">Rename ${memberName(member)}</h2>
        <div data-part="name">
          <label for="rename-name">Name</label>
          <input id="rename-name" type="text" autocomplete="off" value=${name}
            onInput=${event => { setName(event.target.value); setNameTyped(true); }}
            aria-invalid=${refused.field === "name" ? "true" : "false"} aria-describedby="rename-hint rename-note-name" />
          <p class="hint" id="rename-hint">Empty: the name from the configuration. ${
            !hasHandles && member.handle && `@${member.handle} stays.`}</p>
          ${note("name")}
          ${offer && offer !== handle.trim() && html`<button type="button" class="secondary offer"
            onClick=${takeOffer}>Use @${offer}</button>`}
        </div>
        ${hasHandles && html`<div data-part="handle">
          <label for="rename-handle">@ name</label>
          <div class="at-name">
            <span aria-hidden="true">@</span>
            <input id="rename-handle" type="text" autocomplete="off" autocapitalize="none" spellcheck=${false}
              value=${handle} onInput=${typeHandle} aria-invalid=${refused.field === "handle" ? "true" : "false"}
              aria-describedby="rename-handle-hint rename-note-handle" />
          </div>
          <p class="hint" id="rename-handle-hint">2 to 20 letters, digits or -. The old name goes on to work until another agent takes it.</p>
          ${note("handle")}
        </div>`}
        <div data-part="look" role="group" aria-labelledby="rename-look" aria-describedby="rename-note-look">
          <p class="hint" id="rename-look">Color</p>
          <div class="colors">
            ${[null, ...COLORS].map(word => html`<button type="button" class="secondary" key=${word ?? "default"}
              data-color=${word ?? undefined} aria-pressed=${String(color === word)}
              onClick=${() => setColor(word)}>${word ? capital(word) : "Default"}</button>`)}
          </div>
          ${note("look")}
        </div>
        ${faces.length > 0 && html`<div data-part="face" role="group" aria-labelledby="rename-face" aria-describedby="rename-note-face">
          <p class="hint" id="rename-face">Face</p>
          <div class="face-choices">
            <button type="button" class="secondary" aria-pressed=${String(face === null)} onClick=${() => setFace(null)}>Default</button>
            ${faces.map(word => {
              const words = holders.has(word) ? `${capital(word)}, used by ${holders.get(word)}` : capital(word);
              return html`<button type="button" class="secondary" key=${word} title=${words} aria-label=${words}
                aria-pressed=${String(face === word)} disabled=${holders.has(word)} onClick=${() => setFace(word)}>
                <${Face} member=${{ face: word, color: color ?? member.color }} /></button>`;
            })}
          </div>
          ${note("face")}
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
