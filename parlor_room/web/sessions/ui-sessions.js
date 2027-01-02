// The session list (rail and drawer), the selected session and the shared per-session state.
// chat-list.js holds the components of the list; this file draws them. This is the top feature module: it imports the
// others, and none of them imports it. They read what it knows from the store, and reach its functions through the
// table in core/legacy-dom.js.
import { PHONE } from "../shell/phone.js";
import { clearRoomDrafts, forgetDraft, restoreDraft } from "../composer/box.js";
import { displayedRecovery, showDraftRecovery, syncComposer } from "../composer/ui-composer.js";
import { answered, request } from "../core/api.js";
import {
  activityStatus, answerUpcalls, upcalls, approvals, conversationHistory, drawer, element, events, lists, message, rail, sessionsButton,
  setNotice, textElement,
} from "../core/legacy-dom.js";
import { createSlice, getState } from "../core/store.js";
import { closeStream, connectSession, source } from "../core/stream.js";
import { closeView } from "../core/view.js";
import { clearDrafts, readChatDraft, saveChatDraft, savedRoomDrafts } from "../lib/device-prefs.js";
import { renderContextChips } from "../menu/session-details.js";
import { renderEvents, setSessionStatus } from "../messages/ui-messages.js";
import { restoreOutbox } from "../messages/ui-outbox.js";
import { atEnd } from "../room-feed/feed.js";
import { postsOf, restorePosts } from "../room-feed/outbox.js";
import { roomUi } from "../room-feed/state.js";
import { applySiteColor } from "../settings/colors.js";
import { applySitePerson } from "../settings/person.js";
import { applySiteDisplay } from "../settings/ui-settings.js";
import { html, render } from "../vendor/preact-htm.js";
import { afterDrag, orderNotice, orderRows, roomGroup } from "./arrange.js";
import { ChatList, QuickLinks } from "./chat-list.js";
import { applySiteLinks, clearLinks, ownLinks } from "./links.js";
import { askSeen, setSeenMark, takeSeen } from "./seen.js";

let sessions = [];
let active = null;
let site = null;
const states = new Map();
// The texts of the chats that left the list, by ID: an owner can hide a chat and show it again. They go with the sign-in.
const leftDrafts = new Map();
let refreshingSessions = false;
let namedAt = -Infinity; // A list that was asked for before the last new name is old.
let quickLinks = [];
let moves = [];
let savedOrder = [];
let orderVersion = 0;
let refreshAfterMove = false;
let signedOutShown = false; // from a refusal until a list is accepted again

// The slices of docs/architecture.md, section 5.3, that the v0.1 page has. This module creates them, so it holds
// their only writers. `chats[id]` is the v0.1 state of one session: the modules still change its fields in place
// and redraw by a direct call, so a field change wakes no subscriber until that module is converted.
const slices = {
  site: createSlice("site", site),
  sessions: createSlice("sessions", sessions),
  chats: createSlice("chats", {}),
  activeId: createSlice("activeId", null),
};

// Writes the variables above to the store. A function that changes one calls this before it calls into another
// module, because that module reads the store. The call sits behind a `typeof` check: the page tests run one
// function at a time, without this module's other declarations.
function publishSessions() {
  slices.site.update(() => site);
  slices.sessions.update(() => sessions);
  slices.chats.update(chats => states.size === Object.keys(chats).length
    && [...states].every(([id, state]) => chats[id] === state) ? chats : Object.fromEntries(states));
  slices.activeId.update(() => active?.id ?? null);
  markChoice(!active && sessions.length > 0);
}

// `data-fresh` says that the person has to choose a chat: the list is then the page on a phone (sessions.css).
function markChoice(choosing) {
  const workspace = document.querySelector(".workspace");
  if (workspace.hasAttribute("data-fresh") === choosing) return;
  workspace.toggleAttribute("data-fresh", choosing);
  // On a phone the list goes with the choice, and the row that was pressed would take the focus with it.
  if (!choosing && rail.contains(document.activeElement) && rail.offsetWidth === 0) sessionsButton.focus();
}

const { signInAgain } = upcalls("signInAgain");
answerUpcalls({ accessRequired, chatNamed, moveChat, refreshSessionSummaries, renderSessions, trophiesChanged });

// Every text of this page that did not go out: of each chat the recovered drafts, the messages that are held or wait, and
// the draft; of each room the posts and the text in its box.
function unsentTexts() {
  // The sign-in shows already, and the chats are gone. What it offers stays.
  if (signedOutShown) return displayedRecovery;
  const texts = [];
  for (const state of [...states.values(), ...leftDrafts.values()]) {
    // A chat that left the list, or was not opened since a reload, has its messages in the storage of the tab only.
    restoreOutbox(state);
    const copies = [...(state.heldMessages?.copies ?? []), ...(state.outbox ?? [])];
    texts.push(...state.recoveredDrafts, ...copies.filter(copy => copy.delivery !== "delivered").map(copy => copy.text), state.draft);
  }
  const listed = sessions.filter(session => session.kind === "room").map(session => session.id);
  if (typeof restoreDraft === "function") for (const id of listed) restoreDraft(id);
  const { drafts } = getState();
  for (const id of new Set([...listed, ...Object.keys(drafts), ...Object.keys(roomUi().posts)])) {
    restorePosts(id);
    texts.push(...postsOf(id).filter(post => post.state !== "stored").map(post => post.text), drafts[id]);
  }
  return texts.filter(text => text?.trim());
}

// The server refused this browser: the sign-in screen offers every unsent text. They are read before anything is dropped.
export function accessRequired(text) {
  closeView();
  showSignIn(unsentTexts(), text);
}

// A sign-out, or another person: nothing is offered, because the next person at this computer would read it.
export function endSession() {
  showSignIn([]);
}

// The page of the guide that holds the command of the terminal for a new sign-in link.
const GUIDE = "https://github.com/fatherdoctor/parlor-room/blob/main/docs/sign-in.md";

// A sign-in link is the one way to a browser that is not signed in. The command leaves the page, and one plain
// sentence stays, with a link to the page of the guide that has the command.
function askOwner(expired = false) {
  const words = expired ? "This link no longer works.\nAsk the owner for a new one."
    : "This browser is not signed in.\nAsk the owner for a sign-in link.";
  const box = textElement("p", words, "empty ask-owner");
  const link = textElement("a", "How to make a sign-in link");
  link.href = GUIDE;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  box.append(link);
  return box;
}

function showSignIn(recoveredDrafts, text) {
  if (typeof leftDrafts === "object") leftDrafts.clear();
  closeStream();
  active = null;
  sessions = [];
  moves = [];
  savedOrder = [];
  if (typeof orderVersion === "number") orderVersion += 1;
  refreshAfterMove = false;
  quickLinks = [];
  for (const state of states.values()) state.draft = "";
  states.clear();
  if (typeof clearRoomDrafts === "function") clearRoomDrafts();
  else if (typeof clearDrafts === "function") clearDrafts();
  if (typeof orderNotice === "object") orderNotice.update(() => ({ text: "", failed: false }));
  if (typeof publishSessions === "function") publishSessions();
  clearLinks();
  message.value = "";
  showDraftRecovery({ recoveredDrafts });
  if (recoveredDrafts?.length) element("draft-recovery").open = true;
  approvals.hidden = true;
  approvals.replaceChildren();
  // A refusal with words of its own keeps them; else the plain sentence with the link stands.
  events.replaceChildren(text && text !== "link-over" ? textElement("p", text, "empty") : askOwner(text === "link-over"));
  drawer.close();
  setNotice("");
  activityStatus.hidden = true;
  renderContextChips(element("composer-context"), null, null);
  element("session-title").textContent = "Parlor Room";
  setSessionStatus("plain", "Access required");
  renderSessions();
  syncComposer();
  // A dialog can hold names, and a device that was reported as lost keeps none in front: the sign-in is what shows. Only
  // at the change: each later list is refused too, and what the person opens while signed out stays open.
  if (!signedOutShown) for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  signedOutShown = true;
  signInAgain();
}

function renderQuickLinks() {
  const links = [...quickLinks, ...ownLinks()];
  for (const section of [element("quick-links"), element("mobile-quick-links")]) {
    section.hidden = !links.length;
    render(html`<${QuickLinks} links=${links} />`, section);
  }
}

// The open chat counts as shown when the newest line of its conversation is in view: not in a window of older messages,
// behind another view (a hidden history has no height) or behind a dialog. Only a connected stream says that what is
// drawn is current. The transcript of this window goes with the mark, the older messages and the live ones as the rest
// of the page reads it: two replies can share a second, and then only its order says which came later. True when the
// mark moved.
function markShown() {
  const state = active && active.kind !== "room" && states.get(active.id);
  if (!state || !state.lastReply || state.found || state.connection !== "connected") return false;
  if (document.hidden || !conversationHistory.clientHeight || !atEnd(conversationHistory)
      || document.querySelector("dialog:modal")) return false;
  return setSeenMark(active.id, state.lastReply, [...(state.older ?? []), ...(state.events ?? [])]);
}

// For what brings the newest line into view without a new snapshot: a scroll, and a dialog that closes.
function redrawIfShown() {
  if (markShown()) renderSessions();
}

// Draws at once, so a caller that changed a state's fields in place sees them on the page when this returns.
export function renderSessions() {
  // Before the list is drawn, so the row of the open chat is right. The page tests run this function without it.
  if (typeof markShown === "function") markShown();
  for (const list of lists) {
    const focused = document.activeElement;
    const keepFocus = list.contains(focused);
    render(html`<${ChatList} entries=${sessions} states=${states} activeId=${active?.id ?? null}
                             onSelect=${selectSession} onMove=${moveChat} />`, list);
    if (keepFocus && focused.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
  }
  renderQuickLinks();
}

export function selectSession(id) {
  drawer.close();
  if (active?.id === id) return;
  if (active && active.kind !== "room") {
    const previous = states.get(active.id);
    previous.draft = message.value;
  }
  source?.close();
  const choosing = !active && sessions.length > 1;
  active = sessions.find(session => session.id === id);
  if (typeof publishSessions === "function") publishSessions();
  if (!active) return;
  rememberSession(id, choosing);
  const state = states.get(id);
  message.value = active.kind === "room" ? "" : state.draft;
  approvals.replaceChildren();
  element("session-title").textContent = active.label;
  renderEvents(state, true);
  connectSession();
}

// No chat is open: the person chooses one. The draft of the chat that was open stays with it.
function showChoice() {
  if (active && active.kind !== "room") states.get(active.id).draft = message.value;
  closeStream();
  active = null;
  // The address of a chat that is gone becomes the plain one, so that Back from the next chat finds the choice.
  if (hashSessionId() !== null) window.history.replaceState(null, "", `${location.pathname}${location.search}`);
  publishSessions();
  drawer.close();
  // On a wide page the person can have put the list away. Without it there is nothing to choose from.
  if (rail.hidden) {
    rail.hidden = false;
    sessionsButton.setAttribute("aria-expanded", String(!window.matchMedia(PHONE).matches));
  }
  message.value = "";
  showDraftRecovery();
  approvals.hidden = true;
  approvals.replaceChildren();
  setNotice("");
  activityStatus.hidden = true;
  renderContextChips(element("composer-context"), null, null);
  element("session-title").textContent = "Parlor Room";
  events.replaceChildren(textElement("p", "Choose an agent or a room", "empty"));
  setSessionStatus("plain", "No chat is open");
  renderSessions();
  syncComposer();
}

// The selected session lives in the address as #s=<id>, so a reload, a bookmark and the back button keep it.
function hashSessionId() {
  return new URLSearchParams(location.hash.slice(1)).get("s");
}

// An address with no known session (the first visit, or a stale id) is replaced, so back never lands on it twice. Only the
// plain address where the person was `choosing` stays behind the chat, because Back goes to the choice again. The choice
// has always the plain address (showChoice).
function rememberSession(id, choosing = false) {
  const stored = hashSessionId();
  if (stored === id) return;
  const known = sessions.some(session => session.id === stored) || (choosing && stored === null);
  window.history[known ? "pushState" : "replaceState"](null, "", `#s=${encodeURIComponent(id)}`);
}

// Back or forward to an address with no known session does what a fresh visit does.
function onHistoryChange() {
  const id = startSessionId();
  if (id !== null) selectSession(id);
  else if (sessions.length) showChoice();
}

// The remembered session when the list still has it, or the only one there is. Null: the person chooses.
function startSessionId() {
  const stored = hashSessionId();
  if (sessions.some(session => session.id === stored)) return stored;
  return sessions.length === 1 ? sessions[0].id : null;
}

// Keep the result with the draft so switching sessions keeps its warning.
function newSessionState(id) {
  const restored = typeof readChatDraft === "function" && readChatDraft(id);
  let draft = restored?.text ?? "";
  let saved = restored?.saved ?? null;
  // Only a fresh draft may adopt the first snapshot. An unknown saved generation
  // stays undefined so the normal Send check asks for confirmation.
  let generation = draft ? restored.generation : null;
  return {
    id,
    events: [], pending: [], serialized: "[]", connection: "connecting",
    status: "", deciding: new Set(), resolved: new Set(), canSend: false, feedback: null,
    generation: null, lastGeneration: null, recoveredDrafts: [],
    outbox: [], matchedEventIds: new Set(),
    draftSaved: true,
    get draftGeneration() { return generation; },
    set draftGeneration(value) {
      if (value === generation) return;
      generation = value;
      if (draft && saved && states.get(id) === this) saved = saveChatDraft(id, draft, generation, saved);
    },
    get draft() { return draft; },
    set draft(text) {
      if (text === draft) return;
      draft = text;
      // A late answer can still write to a state that a sign-out dropped. That text must not come back into the storage.
      if (states.get(id) !== this || typeof saveChatDraft !== "function") return;
      saved = saveChatDraft(id, text, generation, text ? undefined : saved);
      // The warning belongs to the text: an empty box carries none, and a refused write carries it.
      this.draftSaved = !text || saved !== null;
    },
  };
}

function validSessions(rows) {
  return Array.isArray(rows) ? rows.filter(session =>
    session && typeof session.id === "string" && typeof session.label === "string").map(row => named(row, row.label, row.given)) : [];
}

// Every part of the page says the name that the person gave. `standard` keeps the label of the configuration.
function named(row, standard, given) {
  return Object.assign(row, { standard, given: given ?? null, label: given?.name ?? standard, trophies: row.trophies ?? null });
}

// The server has a new name or icon for a row of the list (names.js), which shows them at once. Only keys present in
// `patch` (`room_name`, `look`, `face`) replace fields on the agent's room memberships.
function chatNamed(id, patch, { given, agent }) {
  namedAt = performance.now();
  const entry = sessions.find(session => session.id === id);
  if (!entry) return;
  named(entry, entry.standard, given);
  for (const room of sessions) {
    room.members = room.members?.map(member => member.id === agent
      ? {
        ...member,
        ...("room_name" in patch ? { name: patch.room_name } : {}),
        ...("look" in patch ? { look: patch.look } : {}),
        ...("face" in patch ? { face: patch.face } : {}),
      } : member);
  }
  if (active === entry) element("session-title").textContent = entry.label;
  sessions = [...sessions];
  publishSessions();
  renderSessions();
}

// A trophy was given or taken away (trophies/window.js), or it is not sure. The list is read again and not taken from the
// answer of the change, because the answers of two changes can come in the other order.
function trophiesChanged() {
  namedAt = performance.now();
  refreshAfterMove = true;
  refreshMovedList();
}

function showOrder() {
  const order = [...savedOrder];
  for (const { chat, before } of moves) {
    const index = order.indexOf(chat);
    if (index !== -1) order.splice(index, 1);
    const target = order.indexOf(before);
    order.splice(target === -1 ? order.length : target, 0, chat);
  }
  sessions = orderRows(sessions, order);
  publishSessions();
  renderSessions();
}

function moveChat(chat, before) {
  const move = { chat, before };
  const start = !moves.length;
  if (start) savedOrder = sessions.map(row => row.id);
  moves.push(move);
  orderVersion += 1;
  showOrder();
  const entry = sessions.find(row => row.id === chat);
  const group = sessions.filter(row => roomGroup(row) === roomGroup(entry));
  showOrderNotice(`${entry.label}, ${group.indexOf(entry) + 1} of ${group.length}`, false);
  if (start) void saveMoves();
}

function refreshMovedList() {
  if (!refreshAfterMove || refreshingSessions || moves.length) return;
  refreshAfterMove = false;
  void refreshSessionSummaries();
}

async function saveMoves() {
  while (moves.length) {
    const move = moves[0];
    let order;
    try {
      ({ order } = await request("/api/settings/order", move));
      if (!Array.isArray(order)) throw new TypeError("Missing chat order");
    } catch (error) {
      if (error?.status === 401) {
        await afterDrag();
        if (moves[0] !== move) return;
        return accessRequired();
      }
      order = null;
    }
    await afterDrag();
    if (moves[0] !== move) return;
    moves.shift();
    if (order) {
      const known = new Set(order);
      savedOrder = [...order, ...savedOrder.filter(id => !known.has(id))];
    }
    showOrder();
    if (!order) showOrderNotice("Could not save the chat order.", true);
  }
  refreshMovedList();
}

// A room that left the list can be hidden, or away with a changed configuration. Its saved text goes only when its
// routes answer 410: the room was deleted.
function forgetDeletedDraft(id) {
  request(`/api/room/summary?${new URLSearchParams({ room: id })}`).catch(({ status }) => {
    if (status === 410) forgetDraft(id);
  });
}

// An owner can link or remove an agent while the page is open: the list follows the server, keeping the state
// (draft, events) of every session that stays. The first chat of an empty list opens by itself, and no other one does: when
// the open one goes the person chooses, also when only one is left.
function mergeSessionList(rows) {
  const known = new Map(sessions.map(session => [session.id, session]));
  sessions = validSessions(rows).map(row => {
    const session = known.get(row.id);
    if (session) return Object.assign(session, row);
    const state = newSessionState(row.id);
    states.set(row.id, state);
    Object.assign(state, leftDrafts.get(row.id)); // In the map first: only then does `draft` reach this browser's storage.
    leftDrafts.delete(row.id);
    return row;
  });
  const listed = new Set(sessions.map(session => session.id));
  const lost = !known.size || (active && !listed.has(active.id));
  const activeGone = active && !listed.has(active.id) ? active.id : null;
  if (active && !listed.has(active.id)) {
    if (active.kind !== "room") states.get(active.id).draft = message.value;
    closeStream();
    active = null;
  }
  for (const [id, state] of [...states]) {
    if (listed.has(id)) continue;
    if (known.get(id)?.kind === "room") {
      // The open room is forgotten by rooms/index.js once it checks whether the room was deleted.
      if (id !== activeGone && typeof forgetDeletedDraft === "function") forgetDeletedDraft(id);
      states.delete(id);
      continue;
    }
    const { draft, draftGeneration, recoveredDrafts } = state;
    // The copy that left keeps the generation it left with, so a chat that comes back does not ask again.
    leftDrafts.set(id, { id, draftGeneration, draft, recoveredDrafts });
    state.draft = ""; // This browser holds no text of a chat that left; the page keeps it until the chat is back.
    states.delete(id);
  }
  if (typeof publishSessions === "function") publishSessions();
  if (!sessions.length) showNoSessions();
  else if (!known.size && sessions.length === 1) selectSession(sessions[0].id);
  // Whoever is choosing already keeps the page as it is.
  else if (!active && lost) showChoice();
}

const STALE_LIST = "This list may be out of date. Trying again shortly.";

// The notice of the list, not the one of the composer: each snapshot of the open chat writes that one again.
// While the list is stale, `order` holds what the notice says about the chat order. Both texts show, because a move says
// nothing about the list, and a list that is back says nothing about a move that failed.
function withStaleList(order) {
  return { text: `${STALE_LIST} ${order.text}`.trim(), failed: true, order };
}

function showStaleList() {
  orderNotice.update(notice => notice.order ? notice : withStaleList(notice.failed ? notice : { text: "", failed: false }));
}

function clearStaleList() {
  orderNotice.update(notice => !notice.order ? notice : notice.order.failed ? notice.order : { text: "", failed: false });
}

function showOrderNotice(text, failed) {
  orderNotice.update(notice => notice.order ? withStaleList({ text, failed }) : { text, failed });
}

export async function refreshSessionSummaries() {
  if (refreshingSessions || moves.length || document.hidden) return;
  refreshingSessions = true;
  const current = sessions;
  const askedOrder = orderVersion;
  try {
    const askedAt = performance.now();
    const { query, asked } = askSeen(current);
    const response = await answered(request(`/api/sessions?${query}`), 4000);
    await afterDrag();
    if (askedOrder !== orderVersion) {
      // A list held through a drop can have both an older order and new rows. Ask again after saving.
      if (sessions.length) refreshAfterMove = true;
      return;
    }
    if (sessions !== current || !Array.isArray(response.sessions)) return;
    // Another device can have chosen a color or another face since.
    applySiteColor(response.site, askedAt);
    applySiteLinks(response.site, askedAt);
    applySitePerson(response.site, askedAt);
    if (askedAt < namedAt) return;
    signedOutShown = false;
    takeSeen(response.sessions, asked);
    mergeSessionList(response.sessions);
    clearStaleList();
    // Another device can have named the open chat.
    if (active) element("session-title").textContent = active.label;
    renderSessions();
  } catch (error) {
    await afterDrag();
    if (error.status === 401) {
      if (sessions === current || sessions.length) return accessRequired();
      return;
    }
    // No answer, or a late one, says nothing about the agents: their rows keep the last status and unread number.
    if (sessions === current || (sessions.length && !signedOutShown)) showStaleList();
  } finally {
    refreshingSessions = false;
    refreshMovedList();
  }
}

// The first-setup view shows whenever the list is empty: at start, or after the owner unlinks the last agent.
// Selecting a session linked later draws its events over it.
function showNoSessions() {
  import("../settings/first-setup.js").then(setup => setup.showFirstSetup(document, events, site, setSessionStatus));
}

// The first answer of /api/sessions: the site settings and the sessions the page starts with.
export function loadSessions(response) {
  applySiteDisplay(response.site);
  applySiteColor(response.site);
  applySitePerson(response.site);
  site = response.site;
  quickLinks = site?.links ?? [];
  applySiteLinks(site);
  renderQuickLinks();
  signedOutShown = false;
  sessions = validSessions(response.sessions);
  for (const session of sessions) states.set(session.id, newSessionState(session.id));
  if (typeof forgetDeletedDraft === "function") {
    for (const id of savedRoomDrafts()) if (!sessions.some(session => session.id === id)) forgetDeletedDraft(id);
  }
  if (typeof publishSessions === "function") publishSessions();
  if (sessions.length) {
    onHistoryChange();
    void refreshSessionSummaries();
  } else showNoSessions();
  window.removeEventListener("popstate", onHistoryChange);
  window.addEventListener("popstate", onHistoryChange);
  // The page tests run this function without these.
  if (typeof redrawIfShown === "function") {
    conversationHistory.addEventListener("scroll", redrawIfShown, { passive: true });
    document.addEventListener("close", redrawIfShown, true);
  }
  setInterval(refreshSessionSummaries, 10000);
}
