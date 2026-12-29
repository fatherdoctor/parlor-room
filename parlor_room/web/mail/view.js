// The menu entry and the view of the mail: the mailboxes, the list of one of them, and the open message. Mail is only
// read here. Nothing in this file writes to the server, and no text of a mail goes to another part of the page.
import { request } from "../core/api.js";
import { drawer, sessionsButton, upcalls } from "../core/legacy-dom.js";
import { can, me } from "../core/me.js";
import { getState, useStore } from "../core/store.js";
import { closeStream, connectSession, source } from "../core/stream.js";
import { closeView, currentView, openView } from "../core/view.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const { refreshSessionSummaries } = upcalls("refreshSessionSummaries");

const FILTERS = [["all", "All"], ["new", "New"], ["completed", "Completed"]];
const FILTER_WORDS = Object.fromEntries(FILTERS);
const SEARCH_WAIT_MS = 300;
const SEARCH_LENGTH = 128; // The limit of the server.

const TROUBLE = {
  refresh: "The mailbox has changed since this list was made.",
  pairs: "The mailboxes could not be read.",
  list: "This folder could not be read.",
  older: "The older mail could not be read.",
  item: "This message could not be read.",
};
const BUSY = { list: "Loading…", older: "Loading older mail…", item: "Opening…" };

const dateWords = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const when = seconds => Number.isFinite(seconds) ? dateWords.format(seconds * 1000) : "";

// Who reads, and what that person may read. Null is a person with no mailbox.
function personOf(state) {
  const { account, mail } = me(state);
  return can("read", state) && mail?.length ? JSON.stringify([account, mail]) : null;
}

// --- The answers of the three routes (docs/designs/card-172.md, section 7.3) ---

// An answer without its rows is a failure. Read as an empty list it would say "No mail", which nobody knows.
function rowsOf(value) {
  if (!Array.isArray(value)) throw new TypeError("The answer has no list.");
  return value;
}

const readPairs = ({ pairs }) => rowsOf(pairs).map(({ id, label, counts, refreshed_at }) =>
  ({ id, label: String(label ?? id), counts: counts ?? {}, refreshedAt: refreshed_at }));

const readList = ({ rows, cursor, incomplete, failed, left_out }) => ({
  rows: rowsOf(rows), cursor: cursor ?? null, incomplete: incomplete === true, failed: failed ?? [], leftOut: left_out ?? 0,
});

const readItem = ({ title, body, time, status }) => ({ title: String(title ?? ""), body: String(body ?? ""), time, status });

// --- The requests ---

const START = { pairs: null, pair: null, status: "all", search: "", list: null, busy: "list", trouble: null, open: null };

// The state of the view for one person, and what that person can do. `draw(view)` gets each new state.
function createReader(person, draw) {
  let view = START;
  let waiting;
  // Each request has a number, and only the answer to the newest one of its kind is used. Whatever changes the mailbox,
  // the filter, the search or the page takes a new number, so an answer for the earlier one finds its number gone.
  const numbers = { pairs: 0, list: 0, item: 0 };

  function set(change) {
    view = { ...view, ...change };
    draw(view);
  }

  function drop(...kinds) {
    for (const kind of kinds) numbers[kind] += 1;
  }

  async function ask(kind, path, read, take, trouble) {
    drop(kind);
    const number = numbers[kind];
    let answer;
    let error = null;
    try {
      answer = read(await request(path));
    } catch (caught) {
      error = caught;
    }
    // The person can have changed a moment before the page draws the view of the next one.
    if (numbers[kind] !== number || personOf(getState()) !== person) return;
    if (!error) return take(answer);
    // The session list knows what to do when the device is signed out, and keeps the drafts.
    if (error.status === 401) void refreshSessionSummaries();
    const said = error.status === 409 ? "refresh" : trouble;
    set({ busy: "", trouble: said });
    if (kind === "item" && error.status !== 401) loadTyped(said);
  }

  // A message can be opened before the list for the typed words was asked. That list is loaded when the view is back at
  // the rows, and `trouble` stays beside it.
  function loadTyped(trouble = null) {
    const { pair, status, search, list } = view;
    if (JSON.stringify(list?.query) === JSON.stringify({ pair, status, search })) return;
    load();
    set({ trouble });
  }

  // The first page for the present mailbox, filter and search, or the page after the last row.
  function load(older = false) {
    clearTimeout(waiting);
    if (view.pair === null) return;
    const { pair, status, search, list } = view;
    const query = older ? list.query : { pair, status, search };
    const same = JSON.stringify(list?.query) === JSON.stringify(query);
    drop("item");
    // The rows of another query must not stand under the new words.
    set({ busy: older ? "older" : "list", trouble: null, list: same ? list : null });
    const params = new URLSearchParams({ pair: query.pair, status: query.status });
    if (query.search) params.set("search", query.search);
    if (older) params.set("cursor", list.cursor);
    void ask("list", `/api/mail/list?${params}`, readList, page => {
      if (!older) return set({ busy: "", list: { ...page, query } });
      const known = new Set(list.rows.map(({ id }) => id));
      const added = page.rows.filter(({ id }) => !known.has(id));
      set({ busy: "", list: {
        query, cursor: page.cursor, rows: [...list.rows, ...added], added: added[0]?.id ?? null,
        incomplete: list.incomplete || page.incomplete, failed: [...new Set([...list.failed, ...page.failed])],
        leftOut: Math.max(list.leftOut, page.leftOut),
      } });
    }, older ? "older" : "list");
  }

  return {
    // The list comes after the mailboxes and not beside them: the server scans a mailbox for one request at a time.
    refresh() {
      clearTimeout(waiting);
      drop("list", "item");
      set({ busy: "list", trouble: null });
      void ask("pairs", "/api/mail", readPairs, pairs => {
        const pair = (pairs.find(({ id }) => id === view.pair) ?? pairs[0])?.id ?? null;
        set({ pairs, pair });
        if (pair === null) set({ busy: "", list: null });
        else load();
      }, "pairs");
    },
    older() {
      if (!view.busy && view.list?.cursor) load(true);
    },
    choose(change) {
      set(change);
      load();
    },
    type(search) {
      clearTimeout(waiting);
      drop("list", "item");
      set({ search, busy: "list" });
      waiting = setTimeout(load, SEARCH_WAIT_MS);
    },
    open(id) {
      clearTimeout(waiting);
      drop("pairs", "list");
      set({ busy: "item", trouble: null });
      const params = new URLSearchParams({ pair: view.pair, item: id });
      void ask("item", `/api/mail/item?${params}`, readItem, item => set({ busy: "", open: { ...item, id } }), "item");
    },
    back() {
      set({ open: null });
      loadTyped();
    },
    stop() {
      clearTimeout(waiting);
      drop("pairs", "list", "item");
    },
  };
}

// --- The stream of the chat ---

function connectAgain() {
  const state = getState();
  // Another chat that was chosen from the list has connected by itself.
  if (currentView(state) !== "mail" && !source && state.chats?.[state.activeId]) connectSession();
}

// The stream of the chat is closed while the mail is open. core/stream.js opens it again when the page comes back into
// view or online. These listeners were added after its own, so they run after them and close that one too.
function useClosedStream() {
  useLayoutEffect(() => {
    const wakes = [[window, "pageshow"], [window, "online"], [document, "visibilitychange"]];
    closeStream();
    for (const [target, name] of wakes) target.addEventListener(name, closeStream);
    return () => {
      for (const [target, name] of wakes) target.removeEventListener(name, closeStream);
      // Connecting draws the chat list, so it waits until this draw is done.
      queueMicrotask(connectAgain);
    };
  }, []);
}

// --- The parts of the view ---

const countWord = count => Number.isSafeInteger(count) ? count : "–";

// What there is to say about the list. "No mail" stands only when every folder was read to its end.
function listWords({ list, busy, trouble }) {
  const words = [];
  if (busy) words.push(BUSY[busy]);
  if (trouble) words.push(TROUBLE[trouble]);
  if (!list) return words;
  const { rows, cursor, incomplete, failed, leftOut, query } = list;
  if (failed.length) words.push(`This folder could not be read: ${failed.map(name => FILTER_WORDS[name] ?? name).join(", ")}.`);
  if (incomplete) words.push("This list is not complete.");
  if (leftOut) words.push(`Files that cannot be shown: ${leftOut}.`);
  // A message that could not be read says nothing about the list. Any other trouble does.
  const listStands = !busy && (!trouble || trouble === "item");
  if (listStands && !failed.length && !incomplete && !leftOut && !rows.length && !cursor) {
    words.push(query.search ? "No mail with this text." : "No mail.");
  }
  return words;
}

function Choices({ label, choices, chosen, onChoose }) {
  return html`
    <div class="mail-choices" role="group" aria-label=${label}>
      ${choices.map(([id, words, detail]) => html`
        <button type="button" key=${id} class="secondary" aria-pressed=${String(id === chosen)} onClick=${() => onChoose(id)}>
          <span dir="auto">${words}</span>${detail && html` <small>${detail}</small>`}
        </button>`)}
    </div>
  `;
}

// The title and the text are text nodes. Nothing in them is read as markup, and no address becomes a link.
const titleWords = title => String(title ?? "") || "(No title)";

function Row({ row, onOpen }) {
  return html`
    <li>
      <button type="button" class="mail-row" data-item=${row.id} onClick=${() => onOpen(row.id)}>
        <span class="mail-title" dir="auto">${titleWords(row.title)}</span>
        <small>${when(row.time)} · ${FILTER_WORDS[row.status] ?? ""}</small>
      </button>
    </li>
  `;
}

function Message({ item, onBack }) {
  const title = useRef();
  useLayoutEffect(() => title.current.focus(), []);
  return html`
    <article class="mail-page mail-message">
      <button type="button" class="secondary" onClick=${onBack}>Back</button>
      <h2 class="mail-title" dir="auto" tabindex="-1" ref=${title}>${titleWords(item.title)}</h2>
      <p class="mail-detail">${when(item.time)} · ${FILTER_WORDS[item.status] ?? ""}</p>
      <div class="mail-text" dir="auto">${item.body}</div>
    </article>
  `;
}

function leave() {
  closeView();
  const entry = document.querySelector("#session-rail .mail-entry button");
  if (entry?.offsetWidth) entry.focus();
  else {
    sessionsButton.click();
    (drawer.open ? drawer.querySelector(".mail-entry button") : entry)?.focus();
  }
}

function Mail({ person }) {
  const [view, draw] = useState(START);
  const [reader] = useState(() => createReader(person, draw));
  const heading = useRef();
  const refreshButton = useRef();
  const page = useRef();
  const place = useRef(null);
  const { pairs, pair, status, search, list, busy, trouble, open } = view;
  // Read while the list still stands: a hidden list has no place.
  if (open && !place.current) place.current = { id: open.id, top: page.current.scrollTop };

  useEffect(() => {
    reader.refresh();
    return reader.stop;
  }, []);

  const rowOf = id => [...page.current.querySelectorAll("[data-item]")].find(node => node.dataset.item === id);
  useLayoutEffect(() => {
    if (open) return;
    const back = place.current;
    place.current = null;
    ((back && rowOf(back.id)) ?? heading.current).focus({ preventScroll: true });
    if (back) page.current.scrollTop = back.top;
  }, [open]);
  // "Older" goes away with the last page, and the focus goes on to the first row that came.
  useLayoutEffect(() => {
    if (list?.added === undefined || open || document.activeElement !== document.body) return;
    (rowOf(list.added) ?? heading.current).focus({ preventScroll: true });
  }, [list]);

  const refreshFromNote = () => {
    refreshButton.current.focus();
    reader.refresh();
  };
  const chosen = pairs?.find(({ id }) => id === pair);
  return html`
    <section class="mail" aria-labelledby="mail-heading">
      <header class="mail-head">
        <h1 id="mail-heading" tabindex="-1" ref=${heading}>Mail</h1>
        <button type="button" class="secondary" ref=${refreshButton} hidden=${Boolean(open)} onClick=${reader.refresh}>Refresh</button>
        <button type="button" class="secondary" onClick=${leave}>Close</button>
      </header>
      <div class="mail-page mail-list" ref=${page} hidden=${Boolean(open)}>
        ${chosen && html`
          <${Choices} label="Mailboxes" chosen=${pair} onChoose=${id => reader.choose({ pair: id })}
                      choices=${pairs.map(({ id, label, counts }) =>
                        [id, label, `New ${countWord(counts.new)} · Completed ${countWord(counts.completed)}`])} />
          <p class="mail-detail">Last refresh: ${when(chosen.refreshedAt) || "none yet"}</p>
          <${Choices} label="Status" chosen=${status} onChoose=${id => reader.choose({ status: id })} choices=${FILTERS} />
          <input type="search" class="mail-search" aria-label="Search mail" placeholder="Search" maxlength=${SEARCH_LENGTH}
                 autocomplete="off" value=${search} onInput=${event => reader.type(event.target.value)} />
        `}
        <div class="mail-note">
          <div role="status">${listWords(view).map(words => html`<p>${words}</p>`)}</div>
          ${trouble === "refresh" && html`<button type="button" class="secondary" onClick=${refreshFromNote}>Refresh</button>`}
        </div>
        <ul class="mail-rows" aria-label="Messages" aria-busy=${String(Boolean(busy))}>
          ${list?.rows.map(row => html`<${Row} key=${row.id} row=${row} onOpen=${reader.open} />`)}
        </ul>
        ${list?.cursor && html`<button type="button" class="secondary" onClick=${reader.older}>Older</button>`}
      </div>
      ${open && html`<${Message} item=${open} onBack=${reader.back} />`}
    </section>
  `;
}

// The key makes a new view for another person, so nothing of the one before is left in it.
function OpenMail({ person }) {
  useClosedStream();
  return html`<${Mail} key=${person} person=${person} />`;
}

export function MailEntry() {
  const granted = useStore(personOf) !== null;
  const open = () => {
    // Let the drawer finish restoring focus before the mail heading takes it.
    if (drawer.open) {
      drawer.addEventListener("close", () => openView("mail"), { once: true });
      drawer.close();
    } else openView("mail");
  };
  return granted ? html`<button type="button" class="secondary" onClick=${open}>Mail</button>` : null;
}

export function MailView() {
  const person = useStore(personOf);
  // A person who lost the last mailbox is back in the chat.
  useLayoutEffect(() => {
    if (person === null) closeView();
  }, [person]);
  return person === null ? null : html`<${OpenMail} person=${person} />`;
}
