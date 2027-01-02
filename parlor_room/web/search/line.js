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

// A preview without the marks of its text. Backticks go, and so does the name that a fence gives to its block when the
// name stands against them, as in ```python: that name says what the code is, and is no word of the message, so it
// goes whole, also when it begins with a digit or a sign. Two pipes are the edge of two cells of one row of a table,
// whether the row wears its outer pipes or not, so the pipes go and so do the dashes of a divider row. A window with a
// single pipe keeps it, as a command has; a window of several pipes is read as a table row, so a command that pipes
// one run into another keeps its words there and loses its pipes. Two pipes with nothing between them stay as an operator outside a table, and mark an empty cell inside one. A word that backticks close at once is code between its marks and no name of a fence, so it stays too.
// The match is shown as it is, because it is what was searched.
function plain({ before = "", match = "", after = "" }) {
  const table = /\|[^|]*\|/.test(`${before}${match}${after}`.replace(/\|\|/g, ""));
  const clean = part => {
    const words = part.replace(/(`{3,})[\w+#.-]+(?![\w+#.`-])/g, "$1").replace(/`+/g, "");
    return (table ? words.replace(/\|/g, " ").replace(/(^|\s):?-{2,}:?(?=[\s…]|$)/g, "$1") : words).replace(/\s+/g, " ");
  };
  return { before: clean(before), after: clean(after) };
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
