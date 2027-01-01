// The search line of the side menu and of the drawer: what a person types, when it is asked and what a chosen result
// does. The requests are find.js, the drawing is line.js. Text and results live only in the slice `ui.search`.
import { createSlice, getState, subscribe } from "../core/store.js";
import { closeView } from "../core/view.js";
import { html, render } from "../vendor/preact-htm.js";
import { searcher } from "./find.js";
import { SearchLine } from "./line.js";
import { followChats, openFound } from "./open.js";

const PAUSE_MS = 300;
const NOTHING = Object.freeze({ state: "idle", results: [], more: false, unread: [], week: [], words: "" });
const EMPTY = Object.freeze({ text: "", scope: "all", ...NOTHING });

export function init() {
  const slice = createSlice("ui.search", EMPTY);
  const change = values => slice.update(current => ({ ...current, ...values }));
  const now = () => getState()["ui.search"];

  let quiet = false;  // true while an ask is only there to drop the one before it
  let shown = false;  // whether the last ask said its state at once
  const finder = searcher(({ state, results, more, unread, week, words }) => {
    if (quiet) return;
    shown = true;
    change({ ...NOTHING, state, ...(results && { results, more, unread, week: week ?? [] }), ...(words && { words }) });
  });

  let timer = null;

  function ask() {
    clearTimeout(timer);
    const { text, scope } = now();
    shown = false;
    void finder.ask(text, scope === "this" ? getState().activeId : null);
    // An ask that waits for the request before it says nothing yet.
    if (!shown) change({ ...NOTHING, state: "busy" });
  }

  // The answer on its way belongs to a text that is gone, so it must not be shown.
  function drop() {
    clearTimeout(timer);
    quiet = true;
    void finder.ask("");
    quiet = false;
  }

  function type(text) {
    if (text === now().text) return;
    drop();
    // An emptied field has nothing to wait for.
    change(text ? { text } : { text, ...NOTHING });
    if (text) timer = setTimeout(ask, PAUSE_MS);
  }

  function choose(result) {
    // The mail has the place of the chat, also of one that is open already.
    closeView();
    // As a room opens the chat of a member. A wide page keeps the line and the results for the next one.
    location.hash = `s=${encodeURIComponent(result.chat)}`;
    document.getElementById("session-drawer").close();
    void openFound(result);
  }

  const actions = {
    type, choose, enter: ask,
    clear: () => type(""),
    scope(scope) {
      if (scope === now().scope) return;
      change({ scope });
      ask();
    },
  };

  const hosts = ["rail", "drawer"].map(place => [place, document.getElementById(`${place}-search`)])
    .filter(([, host]) => host);
  for (const [place, host] of hosts) render(html`<${SearchLine} place=${place} ...${actions} />`, host);

  followChats();

  let listed = false;
  let open = null;
  let searching = false;
  subscribe(({ sessions, activeId = null, "ui.search": { text, scope } }) => {
    if ((text !== "") !== searching) {
      searching = text !== "";
      // search.css hides the chat list and the quick links behind the results.
      for (const [, host] of hosts) host.toggleAttribute("data-searching", searching);
    }
    // An empty list after a full one: the person is signed out, access is refused, or no chat is left.
    const lost = listed && !sessions?.length;
    listed = Boolean(sessions?.length);
    const moved = activeId !== open;
    open = activeId;
    if (lost) {
      drop();
      slice.update(() => EMPTY);
    } else if (moved && scope === "this") {
      if (activeId === null) change({ scope: "all" });
      if (text) ask();
    }
  });
}
