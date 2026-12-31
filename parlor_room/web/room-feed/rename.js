// The dialog "Name and icon": the face, the color, the name and the word after the "@" of one member, or how the person who
// runs the room is shown. It only asks the server to keep them. The room shows them at once or with the next snapshot, and no
// message goes to an agent.
import { useStore } from "../core/store.js";
import { allFaces, currentLook } from "../looks.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Face, formalName, memberName, text } from "./members.js";

// The words of LOOKS in site_config.py. The look of the page draws each one.
const COLORS = ["teal", "blue", "violet", "rose", "amber", "green", "slate", "brown"];
const capital = word => `${word[0].toUpperCase()}${word.slice(1)}`;

// One word for each field of the form. An agent has two names: the one of the chat list and the one in a room, and each
// route has its own word for the one of the list (`/api/settings/chat` calls it `name`).
const REFUSED = {
  invalid_name: ["name", "1 to 40 visible characters; not You, operator, everyone or all."],
  invalid_room_name: ["name", "1 to 40 visible characters; not You, operator, everyone or all."],
  invalid_list_name: ["list-name", "1 to 40 visible characters; not You, operator, everyone or all."],
  name_taken: ["name", "Somebody in a room has this name. Choose another one."],
  invalid_handle: ["handle", "2 to 20 letters, digits or -, with a letter or digit at both ends; not everyone, all, operator, you, room or notice."],
  handle_taken: ["handle", "Another agent has this @ name. Choose another one."],
  invalid_look: ["look", "The room does not know this color."],
  invalid_face: ["face", "The room cannot store this face."],
};

// The words that the server keeps for itself (RESERVED_HANDLES in site_config.py).
const RESERVED = ["everyone", "all", "operator", "you", "room", "notice"];
// The longest @ name that the room takes (MAX_CHOSEN_HANDLE in site_config.py). The regular expression below holds the
// same limit as its {0,18}, as CHOSEN_HANDLE does beside MAX_CHOSEN_HANDLE on the server.
const MAX_HANDLE = 20;
export const isAllowed = handle => /^[a-z0-9][a-z0-9-]{0,18}[a-z0-9]$/.test(handle) && !RESERVED.includes(handle);

// The old handles that a member still has for itself: { handle, until }, with the time in seconds.
const oldNames = member => Array.isArray(member?.reserved)
  ? member.reserved.filter(entry => text(entry?.handle) && Number.isSafeInteger(entry.until)) : [];
// The sentence around the day is English, so the month is too.
const dayWords = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric" });
const day = until => dayWords.format(until * 1000);

// What is typed or pasted in the field, without the "@" that already stands before it.
const typedHandle = value => value.toLowerCase().replace(/^[\s@]+/, "");

// The server's rule for the default @ name of an agent (default_handle in site_config.py): lower case, no accents, and
// every character that is not a letter or a digit removed, so "Juniper Vale" gives "junipervale". A name longer than a
// chosen handle is cut at the end.
function handleFrom(name) {
  const handle = name.normalize("NFKD").toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, MAX_HANDLE);
  return isAllowed(handle) ? handle : null;
}

// The @ name that the whole name gives, or null when the server would refuse it: too short, a reserved word, or held.
function offerFor(name, present, taken) {
  const offer = handleFrom(name);
  return offer !== present && !taken.includes(offer) ? offer : null;
}

const failed = error => error.status === 404 ? "Not available yet." : "This did not work. Try again.";

const nameKey = name => text(name)?.normalize("NFKC").toLowerCase().replace(/^[@ ]+/, "");

function refusal(error, values = {}, others = [], removed = []) {
  // Outside agents of a shared room have no local profile here and do not cause local name conflicts.
  const roster = [...others.filter(other => other.site !== "outside"), ...removed];
  const handle = typeof values.handle === "string" ? values.handle.toLowerCase() : values.handle;
  const bringBack = (holder, name) => removed.includes(holder)
    ? ` ${name} is out of this room. Bring it back from Agents first.` : "";
  if (error.error === "handle_reserved") {
    const holder = error.agent ? roster.find(other => other.id === error.agent)
      : roster.find(other => oldNames(other).some(entry => entry.handle.toLowerCase() === handle));
    const name = text(error.holderName) ?? (holder && memberName(holder));
    const until = Number.isSafeInteger(error.until) ? error.until
      : oldNames(holder).find(entry => entry.handle.toLowerCase() === handle)?.until;
    if (name && Number.isSafeInteger(until) && Math.abs(until) <= 8.64e12) {
      return { field: "handle", note: `${handle ? `@${handle}` : "This @ name"} is kept for ${name} until ${day(until)}.${
        bringBack(holder, name)} You can free it in ${name}'s Name and icon dialog.` };
    }
    return { field: "handle", note: "This @ name is kept for another agent. Choose another one." };
  }
  const [field, note] = REFUSED[error.error] ?? ["", failed(error)];
  // These refusals carry no holder ID. A visible match can help, but the conflict can be in another room.
  if (error.error === "handle_taken" || error.error === "name_taken") {
    const key = nameKey(field === "handle" ? handle : values.name);
    if (key) {
      const current = field === "handle" ? roster.filter(other => nameKey(other.handle) === key) : [];
      const matches = current.length ? current : roster.filter(other =>
        [other.handle, other.label, other.profile?.name].some(name => nameKey(name) === key));
      if (matches.length === 1) {
        const [holder] = matches;
        const name = memberName(holder);
        // The server always counts the label (Profiles.names in roster.py), and this dialog cannot change it.
        if (nameKey(holder.label) === key) {
          return { field, note: `This is the standard name of ${name}${
            removed.includes(holder) ? ", which is out of this room" : ""}. No other agent can have it. Choose another one.` };
        }
        const hasHandle = nameKey(holder.handle) === key;
        const chatName = nameKey(holder.profile?.name) === key;
        const change = !hasHandle ? "Change its name in rooms"
          : `Change its @ name${chatName ? " and its name in rooms" : ""}${field === "handle" ? ", and free the old @ name," : ""}`;
        return { field, note: `${name} has this ${field === "handle" && hasHandle ? "@ name" : "name"}.${
          bringBack(holder, name)} ${change} in ${name}'s Name and icon dialog, or choose another name.` };
      }
      // The snapshot does not have the chat name of an agent that was taken out, so the page can only say who it can be.
      if (!matches.length && removed.length) {
        return { field, note: `${note} An agent that is out of this room can have it: ${removed.map(memberName).join(", ")}. ${
          "To free it, bring that agent back from Agents and change its name in its Name and icon dialog."}` };
      }
    }
  }
  return { field, note };
}

// The old handles of a member, each with the button that frees it. `free(handle)` asks the server.
function OldNames({ name, entries, free }) {
  const [asking, setAsking] = useState(null);
  const [note, setNote] = useState("");
  // The answer can be faster than the snapshot without the entry.
  const [freed, setFreed] = useState([]);
  const root = useRef(null);
  const next = useRef(null);
  const id = ({ handle, until }) => `${handle} ${until}`;
  const shown = entries.filter(entry => !freed.includes(id(entry)));

  // A button that goes must not take the focus with it. The group gets it and not the field, so no phone keyboard opens.
  const inside = root.current?.contains(document.activeElement) === true;
  useLayoutEffect(() => {
    if (next.current) {
      [...root.current.children].find(node => node.dataset.handle === next.current)?.querySelector("button:last-child")?.focus();
      next.current = null;
    }
    if (inside && !root.current.contains(document.activeElement)) root.current.focus();
  });

  function turn(entry, value) {
    // The last button of the line: "Free it now", or "Keep it" while the question stands.
    next.current = entry.handle;
    setNote("");
    setAsking(value);
  }

  async function run(entry) {
    setNote("");
    try {
      if (await free(entry.handle) === false) return;
    } catch (error) {
      setNote(failed(error));
      return;
    }
    setAsking(null);
    setFreed(list => [...list, id(entry)]);
  }

  // The second press of a double click does nothing. A phone can report it as a press of its own, so "Free it" never stands
  // where the first button was (rename.css).
  const once = act => event => { if (event.detail <= 1) act(); };
  return html`
    <div class="old-names" ref=${root} tabindex="-1" role="group" aria-label="Old @ names">
      ${shown.map((entry, index) => {
        const { handle, until } = entry;
        const words = `rename-old-${index}`;
        const asked = asking === id(entry);
        return html`<div class="old-name" key=${id(entry)} data-handle=${handle}>
          <p id=${words}>${asked ? `Another agent can then take @${handle}.` : `@${handle} still goes to ${name} until ${day(until)}.`}</p>
          <div>${asked ? html`
            <button type="button" key="free" class="secondary" aria-describedby=${words} onClick=${once(() => run(entry))}>Free it</button>
            <button type="button" key="keep" class="secondary" aria-describedby=${words} onClick=${once(() => turn(entry, null))}>Keep it</button>`
            : html`<button type="button" key="ask" class="secondary" aria-describedby=${words}
              onClick=${once(() => turn(entry, id(entry)))}>Free it now</button>`}</div>
          ${asked && html`<p class="field-note" role="alert">${note}</p>`}
        </div>`;
      })}
    </div>
  `;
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
// usePerson() or an entry of the chat list. `listName` is the formal name of an agent that has a row of the chat list, and
// its absence says that it has none, so the dialog then asks for the name in the rooms alone. `members` are those whose faces
// are taken, and `removed` those who were taken out and keep their handles. For the person `save` gets { name, look, face };
// for an agent it gets only the fields that changed (or `free` with an old handle), with null for the standard, and fails
// with the error of the server. `title` replaces the words of the heading, and `hint` those of the person's own name.
export function RenameDialog({ subject, members = [], removed, title, hint, save, onClose }) {
  const look = useStore(currentLook);
  const dialog = useRef(null);
  const sent = useRef(false);
  const person = subject.role === "operator";
  const hasListName = subject.listName !== undefined;
  // What was chosen stays through every snapshot. An empty name and a null are the values of the configuration.
  const [firstListName] = useState(text(subject.listName) ?? "");
  const [listName, setListName] = useState(firstListName);
  const [firstName] = useState(text(subject.profile?.name) ?? "");
  const [name, setName] = useState(firstName);
  const [nameTyped, setNameTyped] = useState(false);
  const [firstHandle] = useState(text(subject.handle) ?? "");
  const [handle, setHandle] = useState(firstHandle);
  const [firstColor] = useState(subject.profile?.look ?? null);
  const [color, setColor] = useState(firstColor);
  const [firstFace] = useState(subject.profile?.face ?? null);
  const [face, setFace] = useState(firstFace);
  const [refused, setRefused] = useState({ field: "", note: "" });

  // The focus goes to the chosen face, so that no keyboard covers the faces of a phone. At the end the browser gives it
  // back to what opened the dialog.
  useLayoutEffect(() => {
    dialog.current.showModal();
    const { current } = dialog;
    (current.querySelector('.face-choices [aria-pressed="true"]') ?? current.querySelector("button")).focus({ preventScroll: true });
  }, []);
  useLayoutEffect(() => {
    // The field of the part that the server refused, and its button when it has no field: the row of a label can stand
    // before the field of a part.
    const part = dialog.current.querySelector(`[data-part="${refused.field}"]`);
    (part?.querySelector("input") ?? part?.querySelector("button"))?.focus();
  }, [refused]);

  // A server that can change the handle says so with the key `handles`: the present one and the old ones that still work.
  const hasHandles = Array.isArray(subject.handles);
  // A server that keeps the old ones for their member has the key `reserved` too.
  const keepsOld = Array.isArray(subject.reserved);
  const others = members.filter(({ id }) => id !== subject.id);
  // A member that was taken out keeps its handle. An old handle of another member is free when it is not reserved.
  const out = Array.isArray(removed) ? removed.filter(other => other?.id && other.id !== subject.id) : [];
  const taken = [...others, ...others.flatMap(oldNames), ...out]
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
    let values;
    if (person) {
      // `/api/room/person` takes all three fields on every save.
      values = { name: name.trim() || null, look: color, face };
    } else {
      // Send only fields the user actually changed, so concurrent edits to other fields on another device stay intact.
      values = {};
      if (name.trim() !== firstName) values.name = name.trim() || null;
      if (color !== firstColor) values.look = color;
      if (face !== firstFace) values.face = face;
      if (hasListName && listName.trim() !== firstListName) values.list_name = listName.trim() || null;
      if (hasHandles && handle.trim() !== firstHandle) values.handle = handle.trim() || null;
      if (Object.keys(values).length === 0) {
        dialog.current?.close();
        return;
      }
    }
    // The present one can be longer than a new one, or have a "-" at an end. It stays valid.
    if (values.handle && values.handle !== firstHandle.toLowerCase() && !isAllowed(values.handle)) {
      setRefused(refusal({ error: "invalid_handle" }));
      return;
    }
    sent.current = true;
    setRefused({ field: "", note: "" });
    try {
      await save(values);
    } catch (error) {
      sent.current = false;
      setRefused(refusal(error, values, others, out));
      return;
    }
    dialog.current?.close();
  }

  // Frees one old handle and nothing else: the values are the present ones, and what was changed in the dialog stays there.
  // One request at a time, or these values could come after those of Save. False when nothing was sent.
  async function free(old) {
    if (sent.current) return false;
    sent.current = true;
    try {
      await save({ free: old });
    } finally {
      sent.current = false;
    }
    return true;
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

  // The row that holds the label of the name in the rooms is `name-line` too, so that the row above a name field keeps the
  // height of the person's one, and stands above the faces as it does there.
  return html`
    <dialog class="room-dialog rename desktop-window desktop-compact" ref=${dialog} aria-labelledby="rename-title" onClose=${onClose}>
      <form class="name-form" noValidate onSubmit=${send}>
        <div class="dialog-head" data-role=${person ? "operator" : "agent"}>
          <${Face} member=${drawn} />
          <h2 id="rename-title">${title ?? (person ? "Your name and icon" : `Name and icon of ${formalName(subject)}`)}</h2>
        </div>
        ${person ? html`<div data-part="name">
          <div class="name-line">
            <label for="rename-name">Name</label>
            <input id="rename-name" type="text" autocomplete="off" value=${name} onInput=${event => { setName(event.target.value); setNameTyped(true); }}
              placeholder="You" aria-invalid=${refused.field === "name" ? "true" : "false"}
              aria-describedby="rename-hint rename-note-name" />
            <button type="button" class="quiet" aria-pressed=${String(!name.trim())} onClick=${() => { setName(""); setNameTyped(true); }}>Standard</button>
          </div>
          <p class="visually-hidden" id="rename-hint">${hint ?? 'Empty: "You". Only this page shows the name.'}</p>
          ${note("name")}
        </div>` : html`
          ${hasListName && html`<div data-part="list-name">
            <div class="part-head">
              <label for="rename-list-name">Name in lists and in its own chat</label>
              <button type="button" class="quiet" aria-pressed=${String(!listName.trim())}
                onClick=${() => setListName("")}>Standard</button>
            </div>
            <input id="rename-list-name" type="text" autocomplete="off" value=${listName}
              onInput=${event => setListName(event.target.value)} placeholder=${subject.label}
              aria-invalid=${refused.field === "list-name" ? "true" : "false"}
              aria-describedby="rename-list-hint rename-note-list-name" />
            <p class="hint" id="rename-list-hint">Shows in the side menu and at the top of its chat.</p>
            ${note("list-name")}
          </div>`}
          <div data-part="name">
            <div class="part-head name-line">
              <label for="rename-name">Name in rooms</label>
              <button type="button" class="quiet" aria-pressed=${String(!name.trim())}
                onClick=${() => { setName(""); setNameTyped(true); }}>Standard</button>
            </div>
            <input id="rename-name" type="text" autocomplete="off" value=${name}
              onInput=${event => { setName(event.target.value); setNameTyped(true); }} placeholder=${subject.label}
              aria-invalid=${refused.field === "name" ? "true" : "false"} aria-describedby="rename-hint rename-note-name" />
            <p class="hint" id="rename-hint">Shows on its messages and in a room's member list.${
              // A server that cannot change the word after the "@" has no field for it, so this line says it stays.
              !hasHandles && subject.handle && ` @${subject.handle} stays.`}</p>
            ${note("name")}
            ${offer && offer !== handle.trim() && html`<button type="button" class="secondary offer"
              onClick=${takeOffer}>Use @${offer}</button>`}
          </div>`}
        ${hasHandles && html`<div data-part="handle">
          <div class="part-head"><label for="rename-handle">@ name</label></div>
          <div class="at-name">
            <span aria-hidden="true">@</span>
            <input id="rename-handle" type="text" autocomplete="off" autocapitalize="none" spellcheck=${false}
              value=${handle} onInput=${typeHandle} aria-invalid=${refused.field === "handle" ? "true" : "false"}
              aria-describedby="rename-handle-hint rename-note-handle" />
          </div>
          <p class="hint" id="rename-handle-hint">2 to 20 letters, digits or -.${keepsOld && " The old name stays this agent's for 30 days."}</p>
          ${note("handle")}
          ${keepsOld && html`<${OldNames} name=${memberName(subject)} entries=${oldNames(subject)} free=${free} />`}
        </div>`}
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
        ${note("")}
        <div class="actions desktop-actions">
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
