// The session list (rail and drawer), the selected session, the shared per-session state, and the header menu.
// This is the top feature module: it imports the others, and none of them imports it. They read what it knows
// from the store, and reach its functions through the table in ui-dom.js.
import { detailRows, renderContextChips } from "./session-details.js";
import { rowClock, rowDate } from "./transcript-view.js";
import { createSlice } from "./core/store.js";
import { applySiteDisplay } from "./ui-settings.js";
import { closeStream, connectSession, source } from "./ui-connection.js";
import { displayedRecovery, showDraftRecovery, syncComposer } from "./ui-composer.js";
import { renderEvents, sessionStatus, setSessionStatus, stopPlayback } from "./ui-messages.js";
import {
  activityStatus, answerUpcalls, approvals, drawer, element, events, lists, message, rail, request, sendButton,
  sessionsButton, setNotice, stopButton, textElement,
} from "./ui-dom.js";

let sessions = [];
let active = null;
let site = null;
const states = new Map();
let refreshingSessions = false;
let quickLinks = [];
let shownQuickLinks = null;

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

answerUpcalls({ accessRequired, refreshSessionSummaries, renderSessions });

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

const chatStatusLabels = {
  ready: "Connected", working: "Working", approval: "Waiting for approval",
  offline: "Unreachable", connecting: "Connecting…",
};

function updateSessionButtons(list) {
  const current = new Map(Array.from(list.children, button => [button.dataset.session, button]));
  for (const session of sessions) {
    let button = current.get(session.id);
    if (!button) {
      button = textElement("button", "", "session-button");
      button.type = "button";
      button.dataset.session = session.id;
      const name = document.createElement("span");
      name.append(textElement("strong", session.label), textElement("small", session.provider));
      const status = textElement("span", "", "session-list-status");
      const dot = textElement("span", "", "status-dot");
      dot.setAttribute("aria-hidden", "true");
      status.append(dot, document.createElement("span"));
      const time = textElement("time", "", "session-list-time");
      button.append(name, time, status);
      button.addEventListener("click", () => selectSession(session.id));
      list.append(button);
    }
    const state = states.get(session.id);
    const [, time, status] = button.children;
    const [dot, label] = status.children;
    const hasStream = active?.id === session.id;
    const summary = session.summary;
    const [kind] = hasStream ? sessionStatus(state, session.label) :
      summary ? sessionStatus({
        connection: "connected", status: summary.status, controls: { active: summary.working },
        pendingCount: summary.pending,
      }, session.label) : ["connecting"];
    const text = chatStatusLabels[kind];
    if (label.textContent !== text) label.textContent = text;
    if (dot.dataset.state !== kind) dot.dataset.state = kind;
    const stamp = hasStream ? state.lastActivity ?? summary?.lastActivity : summary?.lastActivity;
    const date = Number.isSafeInteger(stamp) && stamp > 0 ? new Date(stamp * 1000) : null;
    time.hidden = !date || !Number.isFinite(date.getTime());
    if (!time.hidden) {
      const dateTime = date.toISOString();
      if (time.dateTime !== dateTime) {
        time.dateTime = dateTime;
        time.textContent = rowClock.format(date);
        time.title = rowDate.format(date);
      }
    }
    button.setAttribute("aria-current", String(active?.id === session.id));
    current.delete(session.id);
  }
  for (const button of current.values()) button.remove();
}

// The server has checked each link. Sessions render often, so an unchanged list is left alone and keeps its focus.
function renderQuickLinks() {
  if (shownQuickLinks === quickLinks) return;
  shownQuickLinks = quickLinks;
  for (const section of [element("quick-links"), element("mobile-quick-links")]) {
    section.hidden = !quickLinks.length;
    section.replaceChildren(...(quickLinks.length ? [textElement("h2", "Links")] : []), ...quickLinks.map(({ label, url }) => {
      const link = textElement("a", label);
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      return link;
    }));
  }
}

export function renderSessions() {
  for (const list of lists) updateSessionButtons(list);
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
    session && typeof session.id === "string" && typeof session.label === "string") : [];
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
    const response = await request("/api/sessions?summary=1");
    if (sessions !== current || !Array.isArray(response.sessions)) return;
    mergeSessionList(response.sessions);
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
  import("./first-setup.js").then(setup => setup.showFirstSetup(document, events, site, setSessionStatus));
}

// The first answer of /api/sessions: the site settings and the sessions the page starts with.
export function loadSessions(response) {
  applySiteDisplay(response.site);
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

export function initSessionDrawer() {
  const mobile = window.matchMedia("(max-width: 44rem)");
  let pointerDownInside = false;

  const syncToggle = () => {
    const isMobile = mobile.matches;
    const expanded = isMobile ? Boolean(drawer.open) : !rail.hidden;
    sessionsButton.setAttribute("aria-expanded", String(expanded));
    sessionsButton.setAttribute("aria-controls", isMobile ? "session-drawer" : "session-rail");
    if (isMobile) sessionsButton.setAttribute("aria-haspopup", "dialog");
    else sessionsButton.removeAttribute("aria-haspopup");
  };

  const closeDesktopRail = () => {
    if (rail.hidden) return;
    rail.hidden = true;
    syncToggle();
    sessionsButton.focus();
  };

  sessionsButton.addEventListener("click", () => {
    if (mobile.matches) {
      if (drawer.open) {
        drawer.close();
      } else {
        drawer.showModal();
        syncToggle();
        void refreshSessionSummaries();
      }
      return;
    }
    if (rail.hidden) {
      rail.hidden = false;
      syncToggle();
      void refreshSessionSummaries();
    } else {
      closeDesktopRail();
    }
  });

  drawer.addEventListener("pointerdown", event => {
    pointerDownInside = event.target !== drawer;
  });

  drawer.addEventListener("click", event => {
    const startedInside = pointerDownInside;
    pointerDownInside = false;
    if (!startedInside && event.target === drawer && drawer.open) drawer.close();
  });

  drawer.addEventListener("close", () => {
    pointerDownInside = false;
    syncToggle();
    sessionsButton.focus();
  });

  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (mobile.matches || rail.hidden) return;
    if (document.querySelector?.("dialog[open]")) return;
    event.preventDefault();
    closeDesktopRail();
  });

  mobile.addEventListener("change", event => {
    if (!event.matches && drawer.open) drawer.close();
    syncToggle();
  });

  syncToggle();
}

export function initMenu() {
  const menu = element("app-menu");
  const toggle = element("open-menu");
  const setOpen = open => {
    menu.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
  };
  toggle.addEventListener("click", () => {
    setOpen(menu.hidden);
    if (!menu.hidden) menu.querySelector("button").focus();
  });
  menu.addEventListener("click", event => {
    if (event.target.closest("button")) setOpen(false);
  });
  document.addEventListener("click", event => {
    if (!menu.hidden && !event.target.closest(".menu-anchor")) setOpen(false);
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !menu.hidden) {
      event.preventDefault();
      setOpen(false);
      toggle.focus();
    }
  });
  element("open-details").addEventListener("click", () => {
    const state = active && states.get(active.id);
    const rows = active ? detailRows(active, state, sessionStatus(state, active.label)[1])
      : [["Status", element("session-status-text").textContent]];
    element("connection-details").replaceChildren(...rows.flatMap(([term, value]) =>
      [textElement("dt", term), textElement("dd", String(value))]));
    element("details-dialog").showModal();
  });
}
