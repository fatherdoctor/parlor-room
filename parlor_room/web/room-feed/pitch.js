// An agent may propose its own name. A reply that ends with the form below gets a card with "Use NAME", in a room and in the
// agent's own chat, and a new agent's own chat offers once to ask for one (onboard/join-card.js). The pitch is plain text of
// an agent: only the person's press changes anything, and only for the agent that sent the message.
import { request } from "../core/api.js";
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

// What "Ask for a pitch" puts into the message box. The person can change it, and sends it.
const REQUEST = `Please pitch a chat name for yourself. End your reply with lines in this form, and nothing after them:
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

// room-feed.css does not import it, so what can show a card asks for it before: a room when it opens, and the page of a chat.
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
  invalid_room_name: "The room cannot use this name.",
  name_taken: "Another member has this name.",
};

function refusal(error) {
  return REFUSED[error.error] ?? (error.status === 404 ? "Not available yet." : "This did not work. Try again.");
}

// `member` is the sender of the message, from the roster. Its label and its handle stay on the card whatever the pitch
// says, so that an agent cannot pass for another one. Outside a room `save(pitch)` keeps the name.
export function PitchCard({ roomId, member, pitch, save }) {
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
      if (save) await save(pitch);
      // The route takes all three values. A pitch has no face, so the agent keeps its own.
      else await request("/api/room/profile", {
        room: roomId, member: member.id, name: pitch.name, look: pitch.look, face: member.profile?.face ?? null,
      });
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
      </div>
      <button type="button" class="secondary" aria-disabled=${used ? "true" : undefined} onClick=${use}>Use ${pitch.name}</button>
      <p class="pitch-note" role="status">${used ? `${pitch.name} is now used.` : note}</p>
    </div>
  `;
}

// --- The question for a name ---

// The card of a new agent in its own chat. `onAsk` is null for an agent that the page may not write to. `onSkip` tells the
// server; the card goes when the list says that the question is answered. `leave` takes the focus when the card goes.
export function NameQuestion({ name, onAsk, onName, onSkip, leave }) {
  const [note, setNote] = useState("");
  const sending = useRef(false);
  const root = useRef(null);
  useLayoutEffect(() => {
    // The dialog "Name and icon" is one press away.
    loadRenameStyle();
    const node = root.current;
    return () => { if (node.contains(document.activeElement)) leave(); };
  }, []);

  async function skip() {
    if (sending.current) return;
    sending.current = true;
    setNote("");
    try {
      await onSkip();
    } catch (error) {
      setNote(refusal(error));
    } finally {
      sending.current = false;
    }
  }

  const title = `Give ${name} a chat name?`;
  return html`
    <div class="name-question" role="group" aria-label=${title} ref=${root}>
      <p><strong>${title}</strong></p>
      <div class="choices">
        ${onAsk && html`<button type="button" class="secondary" onClick=${onAsk}>Ask for a pitch</button>`}
        <button type="button" class="secondary" aria-haspopup="dialog" onClick=${onName}>Name it yourself</button>
        <button type="button" class="quiet" onClick=${skip}>Skip</button>
      </div>
      <p class="pitch-note" role="status">${note}</p>
    </div>
  `;
}
