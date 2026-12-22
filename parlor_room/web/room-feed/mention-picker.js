// The mention picker and the line that says what a message will do (room design, section 9.3). Both only help the person
// who writes: the server reads the final text again and decides whom it asks.
//
// The reading of the draft follows parlor_room/room/mentions.py, whose mention pattern is adapted from Zulip,
// zerver/lib/mention.py. Source: https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/mention.py
// License: Apache-2.0. Copyright lines and the list of changes: notices/room-feed-picker.txt.
import { writeDraft } from "../composer/box.js";
import { useStore } from "../core/store.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Face, StateWords, memberColor, memberName, memberStates, providerWords, roomUi, roster, workingMembers } from "./feed.js";

// --- Whom a text asks: the rules of room/mentions.py ---

// The text as the room gets it: the same table as `cleanText` of index.js. That file imports this one, and page modules
// import one way only, so the table is here too. tests/test_room_mentions.js holds the two together.
export function cleanDraft(text) {
  return text.replace(/[\p{Zs}\p{Zl}\p{Zp}]/gu, " ").replace(/[^\P{C}\n\t]/gu, "");
}

const WHOLE_ROOM = ["everyone", "all"];
const MAX_MENTIONS = 8;
const HANDLE = /^[a-z0-9-]{2,24}$/i;
// What may stand before the "@". It is checked by hand: older iOS versions refuse a page with a lookbehind.
const BEFORE = /[\s'"({[<,:;*]/;
const MENTION = /@([A-Za-z0-9-]{2,24})(?![\p{L}\p{N}_@\\-]|[./][\p{L}\p{N}_])/uy;
const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)/;
const QUOTE = /^[ \t]*(?:(?:[-+*]|[0-9]+[.)])[ \t]+)*>/;
const ONE_LINE = /^(?: {0,3}#{1,6}\s| *(?:[-+*]|[0-9]+[.)])\s+\S)/;

const startsMention = (text, at) => at === 0 || BEFORE.test(text[at - 1]);

// The paragraphs, headings and list items without fenced code and quoted lines. A code span ends with its block.
function blocksOf(text) {
  const blocks = [];
  let paragraph = [];
  let fence = null;
  const close = () => {
    if (paragraph.length) blocks.push(paragraph.join("\n"));
    paragraph = [];
  };
  for (const line of text.split("\n")) {
    const mark = FENCE.exec(line);
    if (fence) {
      if (mark && mark[1][0] === fence[0] && mark[1].length >= fence.length && !mark[2].trim()) fence = null;
      continue;
    }
    const quoted = QUOTE.test(line);
    const alone = ONE_LINE.test(line);
    if (!mark && !quoted && !alone && line.trim()) {
      paragraph.push(line);
      continue;
    }
    close();
    if (mark) fence = mark[1];
    else if (alone && !quoted) blocks.push(line);
  }
  close();
  return blocks;
}

// Every handle of a block that is not in a code span and not escaped.
function handlesOf(block) {
  const handles = [];
  const ticks = Array.from(block.matchAll(/`+/g), run => ({ at: run.index, size: run[0].length }));
  // The closing run is as long as the opening one, or else the next shorter length that closes.
  const afterCode = start => {
    const end = start + /^`+/.exec(block.slice(start))[0].length;
    for (let size = end - start; size > 0; size--) {
      const closing = ticks.find(run => run.size === size && run.at >= end);
      if (closing) return closing.at + size;
    }
    return end;
  };
  const token = /[\\`@]/g;
  for (let found = token.exec(block); found; found = token.exec(block)) {
    const at = found.index;
    if (found[0] === "\\") {
      token.lastIndex = at + 2;
    } else if (found[0] === "`") {
      token.lastIndex = afterCode(at);
    } else if (startsMention(block, at)) {
      MENTION.lastIndex = at;
      const mention = MENTION.exec(block);
      if (mention) {
        handles.push(mention[1].toLowerCase());
        token.lastIndex = at + mention[0].length;
      }
    }
  }
  return handles;
}

// { everyone, members }: whether the text asks the whole room, and the members it names, each once, in its order.
export function readMentions(draft, members) {
  const handles = blocksOf(cleanDraft(draft)).flatMap(handlesOf);
  const known = new Map(members.filter(member => HANDLE.test(member.handle ?? ""))
    .map(member => [member.handle.toLowerCase(), member]));
  const named = new Set(handles.filter(handle => !WHOLE_ROOM.includes(handle) && known.has(handle))
    .map(handle => known.get(handle)));
  return { everyone: handles.some(handle => WHOLE_ROOM.includes(handle)), members: [...named].slice(0, MAX_MENTIONS) };
}

// --- The line below the text ---

const isDirect = snapshot => snapshot?.room?.form === "direct";
const activeMutes = snapshot => Array.isArray(snapshot?.mute?.active) ? snapshot.mute.active : [];
// A mute that names no member holds for the whole room.
const roomMuted = snapshot => activeMutes(snapshot).some(mute => (mute?.member ?? null) === null);
// The mute can be on the member's record, in the key `mute`, or in both.
const isMuted = (snapshot, member) => member.muted === true || activeMutes(snapshot).some(mute => mute?.member === member.id);

// Why a member that the message asks gives no reply, or null.
function silence(snapshot, member, everyone) {
  if (isMuted(snapshot, member)) return "is muted";
  if (member.paused === true) return "is paused";
  if (member.state === "offline") return "is offline";
  // A turn waits for nobody it cannot wake. A single ask stays open until the member reads.
  return everyone && member.wake === false ? "cannot be woken" : null;
}

function turnLine(turn) {
  const steps = Array.isArray(turn.steps) ? turn.steps : [];
  const at = steps.findIndex(step => ["asking", "working"].includes(step?.state));
  return `A whole-room turn is running${at < 0 ? "" : ` (${at + 1} of ${steps.length})`}`;
}

export function previewText(draft, snapshot) {
  if (!snapshot || !cleanDraft(draft).trim()) return "";
  if (snapshot.policy?.paused === true) return "Room paused: nobody is asked";
  if (roomMuted(snapshot)) return "Room muted: nobody is asked";
  const members = roster(snapshot);
  // Every message of a direct room asks its one member (design, section 9.3).
  const { everyone, members: named } = isDirect(snapshot) ? { everyone: false, members } : readMentions(draft, members);
  if (everyone && snapshot.turn?.state === "running") return turnLine(snapshot.turn);

  const asked = everyone ? members : named;
  const handle = member => `@${member.handle ?? member.id}`;
  const answering = asked.filter(member => !silence(snapshot, member, everyone)).map(handle);
  const silent = asked.filter(member => silence(snapshot, member, everyone))
    .map(member => `${handle(member)} ${silence(snapshot, member, everyone)}: no reply`);
  if (!asked.length) return "Nobody is asked for a reply";
  if (!answering.length) return silent.join(". ");
  const names = answering.length === 1 ? answering[0] : `${answering.slice(0, -1).join(", ")} and ${answering.at(-1)}`;
  const first = everyone ? `Will ask everyone in order: ${answering.join(", ")}`
    : `Will ask ${names} for one reply${answering.length > 1 ? " each" : ""}`;
  return [first, ...silent].join(". ");
}

// SendPreview({ text, snapshot }), inside `.send-line` while Send has nothing else to say. It draws text only.
export function SendPreview({ text, snapshot }) {
  return previewText(text, snapshot) || null;
}

// --- The picker ---

// The mention at the caret: { start, end, query, token }, or null. `query` is the part before the caret and `token` the
// whole word. A letter that no handle has is still part of it, because a person can also type a member's name.
export function mentionAt(text, caret) {
  const before = /@([\p{L}\p{N}_-]*)$/u.exec(text.slice(0, caret));
  if (!before || !startsMention(text, before.index)) return null;
  const rest = /^[\p{L}\p{N}_-]*/u.exec(text.slice(caret))[0];
  const query = before[1].toLowerCase();
  return { start: before.index, end: caret + rest.length, query, token: query + rest.toLowerCase() };
}

const starts = (value, query) => typeof value === "string"
  && [value, ...value.split(/[^\p{L}\p{N}]+/u)].some(part => part.toLowerCase().startsWith(query));

// The rows for a mention: Everyone first, then the active members in roster order. A row is { handle, member }, and
// Everyone has no member.
export function choicesFor(mention, snapshot) {
  if (!mention || isDirect(snapshot)) return [];
  const members = roster(snapshot).filter(member => member.state !== "offline" && HANDLE.test(member.handle ?? "")
    && !WHOLE_ROOM.includes(member.handle.toLowerCase()));
  if (!members.length) return [];
  const { query, token } = mention;
  const rows = [
    ...WHOLE_ROOM.some(word => word.startsWith(query)) ? [{ handle: "everyone", member: null }] : [],
    ...members.filter(member => [member.handle, member.label, member.profile?.name].some(value => starts(value, query)))
      .map(member => ({ handle: member.handle, member })),
  ];
  // Nothing is left to choose in a complete handle, so Enter sends the message.
  const complete = rows.some(row => isRow(row, token));
  return complete && (rows.length === 1 || query !== token) ? [] : rows;
}

const isRow = ({ handle, member }, word) => member ? handle.toLowerCase() === word : WHOLE_ROOM.includes(word);
const rowId = row => `mention-${row.handle}`;

function Choice({ row, selected, snapshot, working, onChoose }) {
  const { member, handle } = row;
  const muted = member !== null && isMuted(snapshot, member);
  const works = member !== null && working.has(member.id);
  // The press must not take the focus from the text, or the phone keyboard would close.
  return html`
    <li class="member" role="option" id=${rowId(row)} aria-selected=${String(selected)}
      data-role=${member ? "agent" : undefined} data-color=${memberColor(member)}
      data-working=${works ? "true" : undefined} data-paused=${member?.paused === true ? "true" : undefined}
      data-muted=${muted ? "true" : undefined}
      onMouseDown=${event => event.preventDefault()} onClick=${() => onChoose(row)}>
      ${member && html`<${Face} member=${member} />`}
      <span class="name">${member ? memberName(member) : "Everyone"}</span>
      ${" "}<span class="handle">@${handle}</span>
      ${" "}<span class="provider">${member ? providerWords(member) : "asks each member in order"}</span>
      ${" "}${member && html`<span class="states"><${StateWords} states=${memberStates({ ...member, muted }, works)} /></span>`}
    </li>
  `;
}

// MentionPicker({ viewId, text, field }), in the slot `composer-extra:room`. ComposerBox gives the props: the ID of the
// room, the draft, and a ref to the text field. It draws `ul.picker`. The focus stays in the text field.
// With no text field there is nothing to follow, so this holds no hook.
export function MentionPicker({ viewId, text, field }) {
  return field ? html`<${FieldPicker} viewId=${viewId} text=${text} field=${field} />` : null;
}

function FieldPicker({ viewId, text, field }) {
  const snapshot = useStore(state => state.rooms?.[viewId]);
  const feed = useStore(state => roomUi(state).feeds[viewId]);
  const [mention, setMention] = useState(null);
  // The row that the arrow keys marked, for one query only: other letters start again at the first row.
  const [marked, setMarked] = useState(null);
  // Where the mention starts that Escape or a choice closed. It stays closed until the caret leaves it.
  const closed = useRef(null);
  const keys = useRef(null);

  const rows = choicesFor(mention, snapshot);
  const place = mention && `${mention.start} ${mention.query}`;
  const active = rows.find(row => marked?.place === place && marked.handle === row.handle)
    ?? rows.find(row => isRow(row, mention.query)) ?? rows[0] ?? null;
  const activeId = active && rowId(active);

  function look() {
    const node = field.current;
    const inText = node && document.activeElement === node && node.selectionStart === node.selectionEnd;
    const found = inText ? mentionAt(node.value, node.selectionStart) : null;
    if (found?.start !== closed.current) closed.current = null;
    setMention(closed.current === null ? found : null);
  }

  function choose(row) {
    const node = field.current;
    const next = node.value[mention.end];
    // A space ends the handle, so the next word cannot become a part of it. Before a comma or a bracket none is needed.
    const spaced = next === undefined || !/[\s,;:!?)\]}'"*]/.test(next);
    closed.current = mention.start;
    node.focus();
    node.setRangeText(`@${row.handle}${spaced ? " " : ""}`, mention.start, mention.end, "end");
    if (next === " ") node.setSelectionRange(node.selectionEnd + 1, node.selectionEnd + 1);
    writeDraft(viewId, node.value);
    look();
  }

  keys.current = event => {
    if (!active || event.isComposing || event.keyCode === 229) return;
    if (event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (step) {
      const row = rows[(rows.indexOf(active) + step + rows.length) % rows.length];
      setMarked({ place, handle: row.handle });
    } else if (event.key === "Enter" || event.key === "Tab") {
      choose(active);
    } else if (event.key === "Escape") {
      closed.current = mention.start;
      setMention(null);
    } else {
      return;
    }
    // ComposerBox and the chat list leave a handled key alone.
    event.preventDefault();
  };

  useLayoutEffect(() => {
    const node = field.current;
    const { form } = node;
    // On the way down, so that the picker gets the key before ComposerBox does.
    const press = event => {
      if (event.target === node) keys.current(event);
    };
    form.addEventListener("keydown", press, true);
    node.addEventListener("input", look);
    node.addEventListener("blur", look);
    document.addEventListener("selectionchange", look);
    return () => {
      form.removeEventListener("keydown", press, true);
      node.removeEventListener("input", look);
      node.removeEventListener("blur", look);
      document.removeEventListener("selectionchange", look);
    };
  }, []);

  // Another part of the page can change the draft.
  useLayoutEffect(() => { look(); }, [text]);

  // A screen reader follows the marked row while the focus stays in the text.
  useLayoutEffect(() => {
    if (!activeId) return undefined;
    const node = field.current;
    const state = { "aria-autocomplete": "list", "aria-controls": "mention-picker", "aria-activedescendant": activeId };
    for (const [name, value] of Object.entries(state)) node.setAttribute(name, value);
    document.getElementById(activeId)?.scrollIntoView({ block: "nearest" });
    return () => { for (const name of Object.keys(state)) node.removeAttribute(name); };
  }, [activeId]);

  if (!active) return null;
  const working = workingMembers(snapshot, feed);
  return html`
    <ul class="picker" id="mention-picker" role="listbox" aria-label="Members to mention">
      ${rows.map(row => html`<${Choice} key=${row.handle} row=${row} selected=${row === active} snapshot=${snapshot}
        working=${working} onChoose=${choose} />`)}
    </ul>
  `;
}
