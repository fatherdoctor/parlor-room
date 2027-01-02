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

// The divider of a table, with its outer pipes when it has them.
const DIVIDER = /(?:^|\| ?|[\s…]):?-{2,}:?(?: ?\| ?:?-{2,}:?)*(?=[\s|…]|$)(?: ?\|)?/g;
// The end of one row and, right behind the match, the start of the next.
const BOUNDARY = /\| +(?=\|)/g;
// What shows that a preview with no divider and no boundary is one row: its outer pipe is the first or the last character
// of the message.
const ROW = [/^\|\s[^|]+\|/, /\|[^|]+\s\|$/, /^\|[^|]+\|[^|]+\|$/];
// A pipe with a usual command behind it.
const COMMAND = /\|\s?(?:awk|bash|cat|cut|grep|head|jq|less|perl|python3?|rg|sed|sh|sort|tail|tee|tr|uniq|wc|xargs)\b/;
// What else shows that spaced pipes belong to code: its punctuation, an option or a variable.
const CODE = /[`{};=\\]|\s--?[A-Za-z]|\$[A-Za-z_(]/;
// The opening of a code block with its language. The server folds the line break after it into a space.
const FENCE = /(^|[\s…])(`{3,})[A-Za-z][\w+#.-]*(?=\s)/g;

// True when the whole preview is a part of one table row.
function oneRow(text) {
  if (ROW.some(sign => sign.test(text))) return true;
  // A wide row can fill a preview that is cut at both ends. Backticks around one cell do not make the row code.
  const pipes = text.match(/[\s…]\|(?=[\s…])/g) ?? [];
  const words = text.replace(/`[^`|]*`/g, "");
  return text.startsWith("…") && text.endsWith("…") && pipes.length > 1 && !CODE.test(words) && !COMMAND.test(words);
}

// The parts of a preview that are table rows, as [start, end] pairs in order. The server folds line breaks into spaces,
// so the end of a row is known by the count of its pipes. Where a cut hides that count, a table ends at a pipe with a
// usual command behind it.
function tables(text) {
  // A pipe behind a backslash is a character of its cell.
  const pipes = [...text.matchAll(/\|/g)].map(({ index }) => index).filter(index => text[index - 1] !== "\\");
  const within = (from, to) => pipes.filter(pipe => pipe >= from && pipe < to);
  const command = pipe => text.slice(pipe).search(COMMAND) === 0;
  // The end of the rows that start at `at` and have `size` pipes each.
  const rowsEnd = (at, size) => {
    let end = at;
    while (/^\s*\|/.test(text.slice(end))) {
      const own = within(end, text.length);
      end = own.length < size ? text.length : own[size - 1] + 1;
    }
    return end;
  };
  // The end and the start of a table with rows of an unknown size. `least` pipes belong to it in any case.
  const guessEnd = (from, to, least) => {
    const own = within(from, to);
    const stop = own.findIndex((pipe, index) => index >= least && command(pipe));
    return stop < 0 ? to : stop === 0 ? from : own[stop - 1] + 1;
  };
  const guessStart = (from, to, least) => {
    const own = within(from, to).reverse();
    const stop = own.findIndex((pipe, index) => index >= least && command(pipe));
    return stop < 0 ? from : stop === 0 ? to : own[stop - 1];
  };
  // The rows between two places that hold no whole divider: the divider was cut off, so only boundaries show them.
  const loose = (from, to) => {
    const starts = [...text.slice(from, to).matchAll(BOUNDARY)].map(({ 0: all, index }) => from + index + all.length);
    if (!starts.length) return [];
    const counts = [from, ...starts].slice(0, -1).map((start, index) => within(start, starts[index]).length);
    // Text can stand in front of a header only, and then the divider is what the cut left behind the boundary.
    const begin = /^\|[\s:|-]*…$/.test(text.slice(starts[0])) ? guessStart(from, starts[0], 0) : from;
    if (text.slice(from, to).trimEnd().endsWith("|")) return [[begin, to]];
    if (starts.length === 1) {
      const complete = /^\s*\|/.test(text.slice(from, starts[0]));
      return [[begin, complete ? Math.min(rowsEnd(starts[0], counts[0]), to) : guessEnd(starts[0], to, counts[0])]];
    }
    // A row between two boundaries is whole. An empty cell looks like a boundary too, so the longest row counts.
    const size = Math.max(...counts);
    let end = starts[0];
    for (const start of starts) if (start >= end) end = rowsEnd(start, size);
    return [[begin, Math.min(end, to)]];
  };

  const found = [];
  let at = 0;
  for (const { 0: all, index } of text.matchAll(DIVIDER)) {
    if (index < at) continue;
    const stop = index + all.length;
    const past = text.slice(0, index);
    const rest = text.slice(stop);
    const cells = all.match(/-+/g).length;
    const opened = all.startsWith("|");
    const closed = all.endsWith("|");
    const framed = opened && closed && /\|\s*$/.test(past);  // the header ends with a pipe of its own
    const follows = /^\s*\|/.test(rest);
    // Dashes alone are a divider of one column only between two rows.
    if (cells === 1 && !(framed && follows)) continue;
    const cutStart = /^…?\s?:?-?$/.test(past);
    // With its start cut off, the divider does not tell the size of a row, and the boundary behind it is enough.
    if (cutStart && closed && follows) continue;
    const cutEnd = /^\s?:?-*…$/.test(rest);
    const size = /\|\s*$/.test(past) ? cells + 1 : opened ? cells : cells - 1;  // the pipes of the header
    const begin = cutEnd ? guessStart(at, index, size) : within(at, index).at(-size) ?? at;
    const end = cutEnd ? text.length : framed ? rowsEnd(stop, size) : guessEnd(stop, text.length, closed ? 0 : cells - 1);
    found.push(...loose(at, begin), [begin, end]);
    at = end;
  }
  found.push(...loose(at, text.length));
  return !found.length && oneRow(text) ? [[0, text.length]] : found;
}

// A text with spaces in the place of the pipes and the divider dashes of its tables. Its length stays the same.
function unruled(text) {
  return tables(text).reduce((whole, [start, end]) => whole.slice(0, start)
    + whole.slice(start, end).replace(/\|/g, " ")
      .replace(/(^|[\s…])(:?-{2,}:?)(?=[\s…]|$)/g, (all, gap, line) => gap + " ".repeat(line.length))
    + whole.slice(end), text);
}

// A part without the languages of its code blocks. `past` is the text in front of the part and `rest` the text behind it.
function untagged(part, past, rest) {
  return part.replace(FENCE, (all, gap, ticks, offset) => {
    // Code inside a sentence has its closing backticks right after a word, and its first word is no language.
    const close = /(\s?)`{3,}/.exec(part.slice(offset + all.length) + rest);
    return (!gap && past) || (close && !close[1]) ? all : gap + ticks;
  });
}

// A preview without the marks of its text. Backticks and the language of a code block go. In the rows of a table, pipes
// and divider dashes go too. Any other pipe stays, as in a command that stands next to a table.
// The match is shown as it is, because it is what was searched.
function plain({ before = "", match = "", after = "" }) {
  const text = unruled(`${before}${match}${after}`);
  const past = text.slice(0, before.length);
  const rest = text.slice(before.length + match.length);
  const clean = part => part.replace(/`+/g, "").replace(/\s+/g, " ");
  return { before: clean(untagged(past, "", match + rest)), after: clean(untagged(rest, past + match, "")) };
}

function Result({ result, entries, choose }) {
  const shown = plain(result);
  const entry = entries.get(result.chat);
  const room = useStore(state => state.rooms?.[result.chat]);
  const account = useStore(state => me(state).account);
  const who = writer(result, entries, entry, room, account);
  return html`<li><button type="button" class="search-result" onClick=${() => choose(result)}>
    <span class="search-head"><strong>${entry.label}</strong> <${When} timestamp=${result.timestamp} /></span>
    ${who && html`<span class="search-who">${who}</span>`}
    <span class="search-preview">${shown.before}<mark>${result.match}</mark>${shown.after}</span>
  </button></li>`;
}

// The sentences of the status line. `scope` is the search that was asked: every chat of the list, or the open one.
function statusLines({ state, more, unread, week = [], words, scope }, count, entries) {
  if (state === "busy") return ["Searching…"];
  if (state === "failed") return [words];
  if (state !== "done") return [];
  const lines = [count === 0 ? "No messages found" : more ? `The newest ${count} are shown. Write more words to find others.`
    : `${count} ${count === 1 ? "message" : "messages"} found`];
  const names = unread.map(id => entries.get(id)?.label).filter(Boolean);
  if (names.length) {
    const rest = names.length > NAMED ? ` and ${names.length - NAMED} more` : "";
    // The step fits the scope. With every chat searched there is a narrower search to go to: open one of the named
    // chats, which makes it the open chat, and choose This chat. With This chat chosen already, that choice is the
    // search that was asked, so the line says to try again.
    const step = scope === "this" ? "Try again." : "Open one of them and choose This chat.";
    lines.push(`Not all messages were searched in: ${names.slice(0, NAMED).join(", ")}${rest}. ${step}`);
  }
  // `week` names the chats with older messages that the search did not read.
  if (week.some(id => entries.has(id))) lines.push("An agent's chat is searched for the last 7 days.");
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
