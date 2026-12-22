// A whole-room turn in the page (room design, section 6.6): the strip under its message, its title, Skip and Stop turn,
// and the menu entry "Ask everyone". All of it is drawn from the last snapshot, so every window shows the same.
import { request } from "../core/api.js";
import { useStore } from "../core/store.js";
import { html, useState } from "../vendor/preact-htm.js";

// --- A member ---

// feed.js imports this file, and page imports run one way. So the messages it holds are read from its slice of the
// store, and the few words about a member are read here by the same rules as there; tests/test_room_turn.js compares
// the two.
const feedOf = (state, roomId) => state["ui.room-feed"]?.feeds[roomId];
const text = value => typeof value === "string" && value.trim() ? value : null;
const lookWord = value => typeof value === "string" && /^[a-z]{2,16}$/.test(value) ? value : undefined;
const memberName = member => text(member.profile?.name) ?? text(member.label) ?? text(member.handle) ?? member.id;

// An empty slot: the look draws the face.
function Face({ member }) {
  return html`<span class="face" data-face=${lookWord(member.profile?.face) ?? "blank"} aria-hidden="true"></span>`;
}

// --- Ask everyone ---

const ASKS_FIRST = /^\s*@(everyone|all)(?![\w@\\-]|[./]\w)/i;
// A quote, a fence, a heading or a list item is one only at the start of its line.
const BLOCK_START = /^\s*(>|`{3}|~{3}|#{1,6}\s|([-+*]|\d+[.)])\s)/;

export function askEveryone(text) {
  if (ASKS_FIRST.test(text)) return text;
  return `@everyone${BLOCK_START.test(text) ? "\n" : " "}${text}`;
}

// The entries for the menu button below the text. menu.js says what an entry holds.
export const entries = [{
  id: "ask-everyone", label: "Ask everyone", order: 20,
  available: ({ snapshot }) => snapshot.room?.form !== "direct",
  run: context => context.writeDraft(askEveryone),
}];

// --- The words of a step ---

const WORDS = {
  next: ["·", "Next"], asking: ["?", "Asking now"], waiting: ["…", "Waiting"], working: ["…", "Working"],
  replied: ["✓", "Replied"], replied_late: ["✓", "Replied late"], no_answer: ["–", "No answer yet"],
  declined: ["✕", "Declined"], failed: ["!", "Failed"], timeout: ["!", "Timed out"], stopped: ["■", "Stopped"],
  skipped: ["»", "Skipped"],
};
const ACTIVE = ["asking", "waiting", "working"];
// The reasons that do not read well as they are. `turn_skipped` covers two causes, so it adds nothing to "Skipped".
const REASONS = new Map([["member_paused", "paused"], ["operator", "by you"], ["turn_skipped", ""]]);

const plain = value => typeof value === "string" && /^[a-z][a-z_]{1,31}$/.test(value) ? value : "";
const reasonWords = reason => REASONS.get(reason) ?? plain(reason).replaceAll("_", " ");

// What a step shows: { state, sign, word }. `receipt` is the member's delivery record of the message that started the
// turn: it says that the wake of the asking step still waits, and why, or that the member acknowledged.
export function stepWords(turn, step, receipt) {
  let state = plain(step.state) || "unknown";
  let { reason } = step;
  if (state === "asking" && ["waiting", "working"].includes(receipt?.word)) {
    state = receipt.word;
    reason = receipt.reason;
  }
  // After a stop no step is open any more and no later one opens.
  if (turn.state === "stopped" && (state === "next" || ACTIVE.includes(state))) state = "stopped";
  const [sign, word] = Object.hasOwn(WORDS, state) ? WORDS[state] : ["·", state.replaceAll("_", " ")];
  const why = ["waiting", "skipped"].includes(state) ? reasonWords(reason) : "";
  return { state, sign, word: why ? `${word}: ${why}` : word };
}

const stepsOf = turn => Array.isArray(turn?.steps) ? turn.steps.filter(step => typeof step?.member === "string") : [];
const activeIndex = turn => turn?.state === "running" ? stepsOf(turn).findIndex(step => ACTIVE.includes(step.state)) : -1;

// --- Skip and Stop turn ---

// One press sends one request. `target` names what the press is about. The button stays taken until the snapshot shows
// another target: a second press on Skip before that would skip the next member.
function useTurnAction({ turn, roomId, action, target, failed }) {
  const [last, setLast] = useState(null);
  const connected = useStore(state => state.rooms?.[roomId]?.connection === "connected");
  const current = last?.target === target ? last : null;
  async function run() {
    if (current?.sent) return;
    // The step on the page can be over by now, and the request would hit another one.
    if (!connected) return setLast({ target, note: "Not connected. Try again when the connection is back." });
    setLast({ target, sent: true });
    try {
      await request("/api/room/turn", { room: roomId, turn: turn.turn_id, action });
    } catch {
      setLast(now => now?.target === target ? { target, note: failed } : now);
    }
  }
  return { run, sent: current?.sent === true, note: current?.note ?? "" };
}

// aria-disabled and not disabled: a disabled button would lose the focus.
function ActionButton({ action, name, label, busy }) {
  return html`<button type="button" class=${name} aria-disabled=${action.sent ? "true" : undefined}
    onClick=${action.run}>${action.sent ? busy : label}</button>
    ${" "}<span class="turn-note" role="status">${action.note}</span>`;
}

function SkipStep({ turn, step, member, roomId }) {
  const action = useTurnAction({
    turn, roomId, action: "skip", target: `${turn.turn_id} ${step.member}`, failed: "Could not skip. Try again.",
  });
  return html`<${ActionButton} action=${action} name="secondary skip" label=${`Skip ${memberName(member)}`} busy="Skipping…" />`;
}

// StopTurn({ turn, roomId }), in `.activity-bar` and in the strip: the button `.stop`. The bar is hidden while nobody
// works, for example while a step waits for a busy member; the strip's button is there then too.
export function StopTurn({ turn, roomId }) {
  const action = useTurnAction({
    turn, roomId, action: "stop", target: turn?.turn_id, failed: "Could not stop the turn. Try again.",
  });
  if (turn?.state !== "running") return null;
  return html`<${ActionButton} action=${action} name="secondary stop" label="Stop turn" busy="Stopping…" />`;
}

// --- The strip and the title ---

// TurnStrip({ turn, members, roomId }), under the message that started the turn. It draws `ol.turn` with one
// `li[data-state]` for each step.
export function TurnStrip({ turn, members, roomId }) {
  const feed = useStore(state => feedOf(state, roomId));
  const steps = stepsOf(turn);
  if (!steps.length) return null;
  const asked = feed?.messages.find(item => item.seq === turn.seq);
  const receipts = feed?.receipts[asked?.id];
  const memberOf = id => members.find(member => member.id === id) ?? { id };
  const active = steps[activeIndex(turn)];
  const why = turn.reason === "paused" ? "room paused" : reasonWords(turn.reason);
  // role=list: a list without markers is no list for some screen readers.
  return html`
    <ol class="turn" role="list" aria-label="Whole-room turn">${steps.map(step => {
      const member = memberOf(step.member);
      const { state, sign, word } = stepWords(turn, step, receipts?.[step.member]);
      return html`
        <li key=${step.member} data-state=${state} data-color=${lookWord(member.profile?.look)}
          data-working=${turn.state === "running" && ["asking", "working"].includes(state) ? "true" : undefined}
          aria-current=${step === active ? "step" : undefined}>
          <${Face} member=${member} />
          <span class="name">${memberName(member)}</span>
          ${" "}${member.handle && html`<span class="handle">@${member.handle}</span>`}
          ${" "}<span class="sign" aria-hidden="true">${sign}</span>
          ${" "}<span class="word">${word}</span>
        </li>
      `;
    })}</ol>
    ${turn.state === "stopped" && html`<p class="turn-end"><span class="sign" aria-hidden="true">■</span>${" "}
      <span class="word">${why ? `Turn stopped: ${why}` : "Turn stopped"}</span></p>`}
    ${turn.state === "running" && html`<div class="actions turn-actions">
      ${active && html`<${SkipStep} turn=${turn} step=${active} member=${memberOf(active.member)} roomId=${roomId} />`}
      <${StopTurn} turn=${turn} roomId=${roomId} />
    </div>`}
  `;
}

// TurnTitle({ turn, members, roomId }), in `.room-strip`: the title of a running turn.
export function TurnTitle({ turn }) {
  if (turn?.state !== "running") return null;
  const at = activeIndex(turn);
  return html`<h2 class="turn-title">Whole-room turn${at < 0 ? "" : ` (${at + 1} of ${stepsOf(turn).length})`}</h2>`;
}
