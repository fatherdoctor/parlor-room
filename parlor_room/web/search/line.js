// The search field, its two choices, the status line and the results, for the side menu and for the drawer. Every text
// of a result comes from the server and is only ever text.
import { me } from "../core/me.js";
import { useStore } from "../core/store.js";
import { rowClock, rowDate } from "../messages/transcript-view.js";
import { memberName, roster, text as said } from "../room-feed/members.js";
import { html } from "../vendor/preact-htm.js";
import { LONGEST } from "./find.js";

const NAMED = 3;  // the most chats that the line about unread messages names
const SCOPES = [["all", "All chats"], ["this", "This chat"]];

// Who wrote a result, or "" when the name of the chat says it or nobody has a name for the sender.
function writer({ role, sender }, entries, entry, room, account) {
  // Without an account there is one owner, who wrote every post, as the feed of a room has it.
  if (role === "user" && (!sender || account === null || sender === account)) return "You";
  if (!sender) return "";
  if (role === "user") return said(room?.people?.[sender]) ?? "";
  const member = roster(room).find(({ id }) => id === sender);
  if (member) {
    // `memberName` falls back to the ID, which is no name.
    const name = memberName(member);
    return name === sender ? "" : name;
  }
  // The list names no member of a room that this page did not open: it says whose chat the member is.
  return said(entries.get(roster(entry).find(({ id }) => id === sender)?.session)?.label) ?? "";
}

function When({ timestamp }) {
  const date = Number.isSafeInteger(timestamp) && timestamp > 0 ? new Date(timestamp * 1000) : null;
  if (!date || !Number.isFinite(date.getTime())) return null;
  const today = date.toDateString() === new Date().toDateString();
  return html`<time dateTime=${date.toISOString()} title=${rowDate.format(date)}>${(today ? rowClock : rowDate).format(date)}</time>`;
}

// The marks of the text that a preview drops: a run of backticks or tildes, which is an inline code span or a fence,
// a pipe, which is the border of a table row, and a divider row. The server clips the three parts of a preview and
// folds its line breaks into spaces, so the walk below reads them as one text and a mark that the match splits is
// still one mark. What is no mark stays: a pipe that is no table border, the words of a cell, and every character
// of the match itself, so a delimiter that was searched is still shown when taking it away would erase the hit.
const FENCE = 3;          // a run of this many marks or more opens a fence; a shorter backtick run is an inline code span
const ROW = /[|:\-\s]/;   // the characters of a table row: a pipe, the dashes and colons of a divider, and a space
const GLUED = /^\S*?(?=\s|…$|$)/; // the fence language ends before a space or the clipping marker
const ESCAPED_PIPE = /(?:^|[^\\])(?:\\\\)*\\$/;
// What a clipped end leaves of a mark: a word before a backtick and no word after it is the end of a code span, and one
// or two dashes beside the border between two rows are the rest of a divider.
const SPAN_WORD = /[^\s(\[{"']/;
const SPAN_OVER = /^(?:$|[\s,;:!?)\]|]|\.(?:\s|$))/;
const DIVIDER_END = /^[:-]+ \| +\|/;
const DIVIDER_START = /\| +\|[ :]*-+$/;

// The run of the characters of a table row that starts at `index`, and whether it holds a pipe and a divider of at
// least three dashes, as the table of lib/markdown.js reads one.
function rowAt(whole, index) {
  let stop = index;
  let pipe = false;
  let hyphens = 0;
  let dash = false;
  while (stop < whole.length && ROW.test(whole[stop])) {
    if (whole[stop] === "|") pipe = true;
    hyphens = whole[stop] === "-" ? hyphens + 1 : 0;
    if (hyphens >= 3) dash = true;
    stop += 1;
  }
  return { stop, pipe, dash };
}

// The pieces of one preview, in the order of the text: `text`, and `hit` for the words of the match, which the line
// draws inside a <mark>. None is empty. The hit is one piece, because every character of it is kept.
function preview({ before, match, after }) {
  const head = before ?? "";
  const whole = `${head}${match ?? ""}${after ?? ""}`;
  const start = head.length;
  const end = start + (match?.length ?? 0);
  const pieces = [];
  const keep = (text, hit, border = false) => {
    const last = pieces.at(-1);
    if (last && last.hit === hit && last.border === border) last.text += text;
    else pieces.push({ text, hit, border });
  };
  // The words of the match are never taken away, also when they stand inside a mark: they are what was searched.
  const keepAt = (from, to) => {
    if (start === end || to <= start || from >= end) return keep(whole.slice(from, to), false);
    if (from < start) keep(whole.slice(from, start), false);
    keep(whole.slice(Math.max(from, start), Math.min(to, end)), true);
    if (to > end) keep(whole.slice(end, to), false);
  };
  // A mark that goes leaves one space, so the words of a command and the words of a cell do not run together.
  const drop = (from, to) => {
    if (to <= start || from >= end) return keep(" ", false);
    if (from < start) keep(" ", false);
    keepAt(Math.max(from, start), Math.min(to, end));
    if (to > end) keep(" ", false);
  };
  let table = false;
  let code = 0;      // the length of the run of backticks that opened an inline code span, and 0 when none is open
  let fence = null;
  const left = whole.startsWith("…");
  const right = whole.endsWith("…");
  let torn = left;   // true until the first code mark after a clipped start, which can close what the clip took away
  for (let index = 0; index < whole.length;) {
    const mark = whole[index];
    if (mark === "`" || mark === "~") {
      let stop = index;
      while (stop < whole.length && whole[stop] === mark) stop += 1;
      const run = stop - index;
      if (code > 0) {
        // Inside a code span a backtick run at least as long as the one that opened it closes it; shorter runs and tildes stay.
        if (mark === "`" && run >= code) { code = 0; drop(index, stop); } else keepAt(index, stop);
      } else if (fence !== null) {
        if (mark === fence.mark && run >= fence.run) { fence = null; drop(index, stop); } else keepAt(index, stop);
      } else if (run >= FENCE) {
        const rest = whole.slice(stop);
        const close = rest.indexOf(mark.repeat(run));
        // It closes a clipped fence when no word is glued to it and the next run is none or opens a fence of its own.
        const over = torn && /^(?:\s|$)/.test(rest) && (close < 0 || /^[`~]+[^\s`~…]/.test(rest.slice(close)));
        torn = false;
        if (!over) fence = { mark, run };
        drop(index, stop);
        // A closing run that is glued to a word is inline code, which has no language: its first word is code.
        const word = close > 0 && /\S/.test(rest[close - 1]) ? "" : GLUED.exec(rest)[0];
        if (word) drop(stop, stop + word.length);
        index = stop + word.length;
        continue;
      } else if (mark === "`") {
        if (!(torn && SPAN_WORD.test(whole[index - 1]) && SPAN_OVER.test(whole.slice(stop)))) code = run;
        torn = false;
        drop(index, stop);
      } else {
        // A run of one or two tildes outside code is literal text, never an inline code delimiter.
        keepAt(index, stop);
      }
      index = stop;
      continue;
    }
    // Inside a code span or a fence every character is the text of the code, so a pipe of a command stays.
    if (code > 0 || fence !== null) { keepAt(index, index + 1); index += 1; continue; }
    if (ROW.test(mark)) {
      const { stop, pipe, dash } = rowAt(whole, index);
      const row = whole.slice(index, stop);
      const cut = (left && index === 1 && DIVIDER_END.test(row)) || (right && stop === whole.length - 1 && DIVIDER_START.test(row));
      if (pipe && (dash || cut)) { table = true; drop(index, stop); index = stop; continue; }
      if (mark === "|") {
        const escaped = ESCAPED_PIPE.test(whole.slice(0, index));
        // A left-clipped table can retain consecutive row borders, or only the last border of its last row.
        if (!escaped && left && /^\|(?: +\||$)/.test(whole.slice(index))) table = true;
        if (escaped || (index >= start && index < end)) keepAt(index, index + 1);
        else keep("|", false, true);
        index += 1;
        continue;
      }
    }
    keepAt(index, index + 1);
    index += 1;
  }
  // One space where a run of spaces stands and none at the ends: the marks left the spaces of the text between them.
  const out = [];
  for (const { text, hit, border } of pieces) {
    const shown = table && border ? " ".repeat(text.length) : text;
    for (const char of shown) {
      if (char === " " && (!out.length || out.at(-1).char === " ")) continue;
      out.push({ char, hit });
    }
  }
  while (out.length && out.at(-1).char === " ") out.pop();
  const words = [];
  for (const { char, hit } of out) {
    const last = words.at(-1);
    if (last && last.hit === hit) last.text += char;
    else words.push({ text: char, hit });
  }
  return words;
}

function Result({ result, entries, choose }) {
  const entry = entries.get(result.chat);
  const room = useStore(state => state.rooms?.[result.chat]);
  const account = useStore(state => me(state).account);
  const who = writer(result, entries, entry, room, account);
  return html`<li><button type="button" class="search-result" onClick=${() => choose(result)}>
    <span class="search-head"><strong>${entry.label}</strong> <${When} timestamp=${result.timestamp} /></span>
    ${who && html`<span class="search-who">${who}</span>`}
    <span class="search-preview">${preview(result).map(({ text, hit }) => (hit ? html`<mark>${text}</mark>` : text))}</span>
  </button></li>`;
}

// The sentences of the status line.
function statusLines({ state, more, unread, words }, count, entries) {
  if (state === "busy") return ["Searching…"];
  if (state === "failed") return [words];
  if (state !== "done") return [];
  const lines = [count === 0 ? "No messages found" : more ? `The newest ${count} are shown. Write more words to find others.`
    : `${count} ${count === 1 ? "message" : "messages"} found`];
  const names = unread.map(id => entries.get(id)?.label).filter(Boolean);
  if (names.length) {
    const rest = names.length > NAMED ? ` and ${names.length - NAMED} more` : "";
    lines.push(`Not all messages were searched in: ${names.slice(0, NAMED).join(", ")}${rest}.`);
  }
  return lines;
}

export function SearchLine({ place, type, enter, clear, scope, choose }) {
  const search = useStore(state => state["ui.search"]);
  const sessions = useStore(state => state.sessions);
  const open = useStore(state => state.activeId ?? null);
  // With no chat there is nothing to search: a page that is signed out has no field.
  if (!sessions?.length) return null;
  const entries = new Map(sessions.map(entry => [entry.id, entry]));
  const found = search.results.filter(result => entries.has(result.chat));
  const field = `${place}-search-field`;
  const keys = event => {
    if (event.isComposing) return;
    if (event.key === "Enter" && search.text) enter();
    else if (event.key === "Escape" && search.text) {
      // Only the text goes: the shell, the menu and the drawer must not hear this press.
      event.preventDefault();
      event.stopPropagation();
      clear();
    }
  };
  return html`
    <label class="visually-hidden" for=${field}>Search messages</label>
    <input id=${field} class="search-field" type="search" placeholder="Search messages" maxlength=${LONGEST} autocomplete="off"
      enterkeyhint="search" value=${search.text} onInput=${event => type(event.currentTarget.value)} onKeyDown=${keys} />
    ${search.text !== "" && html`<div class="search-scopes" role="group" aria-label="Search in">
      ${SCOPES.filter(([value]) => value === "all" || open !== null).map(([value, label]) => html`
        <button type="button" key=${value} aria-pressed=${String(search.scope === value)}
          onClick=${() => scope(value)}>${label}</button>`)}
    </div>`}
    <p class="search-status" role="status" data-state=${search.state}>${statusLines(search, found.length, entries)
      .map(line => html`<span>${line} </span>`)}</p>
    ${found.length > 0 && html`<ul class="search-results" aria-label="Search results">
      ${found.map(result => html`<${Result} key=${`${result.chat} ${result.id}`} result=${result}
        entries=${entries} choose=${choose} />`)}
    </ul>`}
  `;
}
