// The session list (rail and drawer), the selected session and the shared per-session state.
// chat-list.js holds the components of the list; this file draws them. This is the top feature module: it imports the
// others, and none of them imports it. They read what it knows from the store, and reach its functions through the
// table in core/legacy-dom.js.
import { displayedRecovery, showDraftRecovery, syncComposer } from "../composer/ui-composer.js";
import { request } from "../core/api.js";
import {
  activityStatus, answerUpcalls, approvals, drawer, element, events, lists, message, sendButton, setNotice,
  stopButton, textElement,
} from "../core/legacy-dom.js";
import { createSlice } from "../core/store.js";
import { closeStream, connectSession, source } from "../core/stream.js";
import { renderContextChips } from "../menu/session-details.js";
import { renderEvents, setSessionStatus, stopPlayback } from "../messages/ui-messages.js";
import { applySiteColor } from "../settings/colors.js";
import { applySitePerson } from "../settings/person.js";
import { applySiteDisplay } from "../settings/ui-settings.js";
import { html, render } from "../vendor/preact-htm.js";
import { ChatList, QuickLinks } from "./chat-list.js";

let sessions = [];
let active = null;
let site = null;
const states = new Map();
let refreshingSessions = false;
let namedAt = -Infinity; // A list that was asked for before the last new name is old.
let quickLinks = [];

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
}

answerUpcalls({ accessRequired, chatNamed, refreshSessionSummaries, renderSessions });

export function accessRequired(text = "Ask the console administrator for a new access link.", recoveredDrafts = displayedRecovery) {
  stopPlayback();
  closeStream();
  active = null;
  sessions = [];
  quickLinks = [];
  for (const state of states.values()) state.recognition?.abort();
  states.clear();
  if (typeof publishSessions === "function") publishSessions();
  message.value = "";
  showDraftRecovery({ recoveredDrafts });
  if (recoveredDrafts?.length) element("draft-recovery").open = true;
  approvals.hidden = true;
  approvals.replaceChildren();
  events.replaceChildren(textElement("p", text, "empty"));
  drawer.close();
  setNotice("");
  stopButton.hidden = true;
  activityStatus.hidden = true;
  renderContextChips(element("composer-context"), null, null);
  sendButton.title = "Send";
  sendButton.hidden = false;
  element("session-title").textContent = "Parlor Room";
  setSessionStatus("plain", "Access required");
  renderSessions();
  syncComposer();
}

function renderQuickLinks() {
  for (const section of [element("quick-links"), element("mobile-quick-links")]) {
    section.hidden = !quickLinks.length;
    render(html`<${QuickLinks} links=${quickLinks} />`, section);
  }
}

// Draws at once, so a caller that changed a state's fields in place sees them on the page when this returns.
export function renderSessions() {
  for (const list of lists) {
    render(html`<${ChatList} entries=${sessions} states=${states} activeId=${active?.id ?? null}
                             onSelect=${selectSession} />`, list);
  }
  renderQuickLinks();
}

export function selectSession(id) {
  drawer.close();
  if (active?.id === id) return;
  if (active) {
    stopPlayback();
    const previous = states.get(active.id);
    previous.draft = message.value;
    previous.recognition?.abort();
    previous.recognition = null;
  }
  source?.close();
  active = sessions.find(session => session.id === id);
  if (typeof publishSessions === "function") publishSessions();
  if (!active) return;
  rememberSession(id);
  const state = states.get(id);
  message.value = state.draft;
  approvals.replaceChildren();
  element("session-title").textContent = active.label;
  renderEvents(state, true);
  connectSession();
}

// The selected session lives in the address as #s=<id>, so a reload, a bookmark and the back button keep it.
function hashSessionId() {
  return new URLSearchParams(location.hash.slice(1)).get("s");
}

// An address with no known session (the first visit, or a stale id) is replaced, so back never lands on it twice.
function rememberSession(id) {
  if (hashSessionId() === id) return;
  const known = sessions.some(session => session.id === hashSessionId());
  window.history[known ? "pushState" : "replaceState"](null, "", `#s=${encodeURIComponent(id)}`);
}

// Back or forward to an address with no known session shows the first session, as a fresh visit does.
function onHistoryChange() {
  selectSession(startSessionId());
}

// The remembered session when the list still has it; otherwise the first one.
function startSessionId() {
  const stored = hashSessionId();
  return sessions.some(session => session.id === stored) ? stored : sessions[0].id;
}

function newSessionState() {
  return {
    events: [], pending: [], serialized: "[]", draft: "", connection: "connecting",
    status: "", deciding: new Set(), resolved: new Set(), sending: false, canSend: false, feedback: null,
    generation: null, lastGeneration: null, draftGeneration: null, recoveredDrafts: [],
    sentMessages: [], matchedEventIds: new Set(), matchedUserIndices: new Set(),
  };
}

function validSessions(rows) {
  return Array.isArray(rows) ? rows.filter(session =>
    session && typeof session.id === "string" && typeof session.label === "string").map(row => named(row, row.label, row.given)) : [];
}

// Every part of the page says the name that the person gave. `standard` keeps the label of the configuration.
function named(row, standard, given) {
  return Object.assign(row, { standard, given: given ?? null, label: given?.name ?? standard });
}

// The server has a new name and icon for a row of the list (names.js), which shows them at once.
function chatNamed(id, { look, face }, { given, agent }) {
  namedAt = performance.now();
  const entry = sessions.find(session => session.id === id);
  if (!entry) return;
  named(entry, entry.standard, given);
  for (const room of sessions) {
    room.members = room.members?.map(member => member.id === agent ? { ...member, look, face } : member);
  }
  if (active === entry) element("session-title").textContent = entry.label;
  sessions = [...sessions];
  publishSessions();
  renderSessions();
}

// An owner can link or remove an agent while the page is open: the list follows the server, keeping the state
// (draft, events) of every session that stays.
function mergeSessionList(rows) {
  const known = new Map(sessions.map(session => [session.id, session]));
  sessions = validSessions(rows).map(row => {
    const session = known.get(row.id);
    if (session) return Object.assign(session, row);
    states.set(row.id, newSessionState());
    return row;
  });
  const listed = new Set(sessions.map(session => session.id));
  if (active && !listed.has(active.id)) {
    closeStream();
    active = null;
  }
  for (const id of [...states.keys()]) {
    if (listed.has(id)) continue;
    states.get(id).recognition?.abort();
    states.delete(id);
  }
  if (typeof publishSessions === "function") publishSessions();
  if (!active && sessions.length) selectSession(sessions[0].id);
  else if (!sessions.length) showNoSessions();
}

export async function refreshSessionSummaries() {
  if (refreshingSessions || document.hidden) return;
  refreshingSessions = true;
  const current = sessions;
  try {
    const askedAt = performance.now();
    const response = await request("/api/sessions?summary=1");
    if (sessions !== current || !Array.isArray(response.sessions)) return;
    // Another device can have chosen a color or another face since.
    applySiteColor(response.site, askedAt);
    applySitePerson(response.site, askedAt);
    if (askedAt < namedAt) return;
    mergeSessionList(response.sessions);
    // Another device can have named the open chat.
    if (active) element("session-title").textContent = active.label;
    renderSessions();
  } catch (error) {
    if (sessions !== current) return;
    if (error.status === 401) {
      const state = active && states.get(active.id);
      return accessRequired(undefined, state && [...state.recoveredDrafts, state.draft].filter(Boolean));
    }
    for (const session of sessions) {
      session.summary = { status: "Provider unavailable", lastActivity: session.summary?.lastActivity };
    }
    renderSessions();
  } finally {
    refreshingSessions = false;
  }
}

// The first-setup view shows whenever the list is empty: at start, or after the owner unlinks the last agent.
// Selecting a session linked later draws its events over it.
function showNoSessions() {
  stopPlayback();
  import("../settings/first-setup.js").then(setup => setup.showFirstSetup(document, events, site, setSessionStatus));
}

// The first answer of /api/sessions: the site settings and the sessions the page starts with.
export function loadSessions(response) {
  applySiteDisplay(response.site);
  applySiteColor(response.site);
  applySitePerson(response.site);
  site = response.site;
  quickLinks = site?.links ?? [];
  renderQuickLinks();
  sessions = validSessions(response.sessions);
  for (const session of sessions) states.set(session.id, newSessionState());
  if (typeof publishSessions === "function") publishSessions();
  if (sessions.length) {
    selectSession(startSessionId());
    void refreshSessionSummaries();
  } else showNoSessions();
  window.removeEventListener("popstate", onHistoryChange);
  window.addEventListener("popstate", onHistoryChange);
  setInterval(refreshSessionSummaries, 10000);
}
