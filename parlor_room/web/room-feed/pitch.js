// An agent may propose its own name. A reply that ends with the form below gets a card with "Use NAME", and an empty room
// with no names offers to ask for one. The pitch is plain text of an agent: only the person's press changes anything, and
// only for the agent that sent the message.
import { request } from "../core/api.js";
import { createSlice, useStore } from "../core/store.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Face, text } from "./members.js";
import { loadRenameStyle } from "./rename.js";

// The words of LOOKS in site_config.py, as in rename.js.
const COLORS = ["teal", "blue", "violet", "rose", "amber", "green", "slate", "brown"];
const MAX_NAME = 40;
const MAX_VOICE = 80;

// --- The form ---

const MARK = "[pitch]";
const LINE = /^(name|look|voice): (.+)$/;
// Not visible, or able to turn the direction of the words around it.
const HIDDEN = /[\p{C}\p{Zl}\p{Zp}]/u;
const fits = (value, limit) => value !== "" && [...value].length <= limit && !HIDDEN.test(value);

// The pitch at the end of a reply: { name, look, voice }, with null for no voice. Anything but the exact form is null.
export function parse(source) {
  if (typeof source !== "string") return null;
  const lines = source.trimEnd().split(/\r?\n/);
  const at = lines.lastIndexOf(MARK);
  const rows = at < 0 ? [] : lines.slice(at + 1);
  if (rows.length < 2 || rows.length > 3) return null;
  const found = new Map();
  for (const row of rows) {
    const [, key, value] = LINE.exec(row) ?? [];
    if (!key || found.has(key)) return null;
    found.set(key, value.trim());
  }
  const name = found.get("name") ?? "";
  const look = found.get("look");
  const voice = found.get("voice") ?? null;
  if (!fits(name, MAX_NAME) || !COLORS.includes(look) || (voice !== null && !fits(voice, MAX_VOICE))) return null;
  return { name, look, voice };
}

// What "Ask them to pitch" puts into the message box. The person can change it, and sends it.
const REQUEST = `@everyone Please pitch a chat name for yourself. End your reply with lines in this form, and nothing after them:
${MARK}
name: Gruff
look: rose
voice: Dry and short.
This is only an example, so choose your own. The name has at most ${MAX_NAME} characters. The look is one of ${
  COLORS.join(", ")}. The voice has at most ${MAX_VOICE} characters, and you may leave it out.`;

// A text that the person began stays, above the request. A second press adds nothing.
export function withRequest(draft) {
  if (draft.includes(REQUEST)) return draft;
  return draft.trim() ? `${draft.trimEnd()}\n\n${REQUEST}` : REQUEST;
}

// --- The style ---

// room-feed.css does not import it, so the view of a room asks for it when it opens: before a card or the first page.
const STYLE = "/room-feed/pitch.css";
export function loadPitchStyle() {
  if (document.querySelector(`link[href="${STYLE}"]`)) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = STYLE;
  document.head.append(link);
}

// --- The card ---

const REFUSED = {
  invalid_name: "The room cannot use this name.",
  name_taken: "Another member has this name.",
};

function refusal(error) {
  return REFUSED[error.error] ?? (error.status === 404 ? "Not available yet." : "This did not work. Try again.");
}

// `member` is the sender of the message, from the roster. Its label and its handle stay on the card whatever the pitch
// says, so that an agent cannot pass for another one.
export function PitchCard({ roomId, member, pitch }) {
  const [done, setDone] = useState(false);
  const [note, setNote] = useState("");
  const sending = useRef(false);
  const shown = member.profile?.name === pitch.name && member.profile?.look === pitch.look;
  const used = done || shown;
  // From here on the snapshot decides, so a later rename offers the pitch again.
  useEffect(() => { if (done && shown) setDone(false); }, [done, shown]);

  async function use(event) {
    // The second press of a double click sends nothing, also when the first one was refused at once.
    if (used || sending.current || event.detail > 1) return;
    sending.current = true;
    setNote("");
    try {
      // Only the name and the color. The server keeps a value that is not sent, so the face stays as it is stored there.
      await request("/api/room/profile", { room: roomId, member: member.id, name: pitch.name, look: pitch.look });
      setDone(true);
    } catch (error) {
      setNote(refusal(error));
    } finally {
      sending.current = false;
    }
  }

  // The button stays in its place after the press and only says that it is off, so that the focus is not lost.
  return html`
    <div class="pitch" role="group" aria-label="Pitch for a name" data-color=${pitch.look}>
      <${Face} member=${{ face: member.face, color: pitch.look }} />
      <div class="pitch-words">
        <b>${pitch.name}</b>
        <p class="pitch-from">For ${text(member.label) ?? member.id}${text(member.handle) && ` @${member.handle}`}</p>
        <p>Color: ${pitch.look}</p>
        ${pitch.voice && html`<p>Voice: ${pitch.voice}</p>`}
        <p>Only the name and the color are used.</p>
      </div>
      <button type="button" class="secondary" aria-disabled=${used ? "true" : undefined} onClick=${use}>Use ${pitch.name}</button>
      <p class="pitch-note" role="status">${used ? `${pitch.name} is now used.` : note}</p>
    </div>
  `;
}

// --- The first page of an empty room ---

// For each room ID true after Skip. Local storage keeps it for this browser.
const slice = createSlice("ui.room-feed-pitch", {});
const skipKey = roomId => `parlor-room:room-names-skipped:${roomId}`;

function storedSkip(roomId) {
  try {
    return localStorage.getItem(skipKey(roomId)) !== null;
  } catch {
    return false; // Storage can be turned off. Skip then holds as long as the page.
  }
}

function skip(roomId) {
  try {
    localStorage.setItem(skipKey(roomId), "1");
  } catch {
    // As above.
  }
  slice.update(skipped => ({ ...skipped, [roomId]: true }));
}

// True while no agent of the room has a chat name and the person did not skip the question. A server that keeps names says
// so with the key `face` (index.js): without it nothing here would work. The caller knows whether the room is empty.
export function useNameless(roomId, members) {
  const skipped = useStore(state => state["ui.room-feed-pitch"][roomId]) ?? storedSkip(roomId);
  return !skipped && members.length > 0
    && members.every(({ profile }) => profile?.face !== undefined && !text(profile.name));
}

export function FirstPage({ roomId, members, about, onAsk, onName }) {
  const root = useRef(null);
  useLayoutEffect(() => {
    // The dialog "Name and icon" is one press away.
    loadRenameStyle();
    const node = root.current;
    const feed = node.closest(".feed");
    // The page can go with the button that has the focus.
    return () => { if (node.contains(document.activeElement)) feed.focus({ preventScroll: true }); };
  }, []);
  return html`
    <div class="empty-room first-page" ref=${root}>
      <div class="faces" aria-hidden="true">${members.map(member => html`<${Face} key=${member.id} member=${member} />`)}</div>
      <h2>Give the agents names</h2>
      ${about && html`<p class="room-line">${about}</p>`}
      <div class="choices">
        <button type="button" class="secondary" onClick=${onAsk}>Ask them to pitch</button>
        <button type="button" class="secondary" aria-haspopup="dialog" onClick=${() => onName(members[0])}>Name them yourself</button>
      </div>
      <button type="button" class="quiet" onClick=${() => skip(roomId)}>Skip</button>
    </div>
  `;
}
