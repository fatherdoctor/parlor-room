// The event stream of the selected session: connect, heartbeat and stall, rotation, reconnect, and page suspend.
import { STALE_DRAFT, renderFooter } from "./ui-composer.js";
import { clearSentMessages, reconcileSentMessages, renderEvents } from "./ui-messages.js";
import { followSessions, message, request, upcalls } from "./ui-dom.js";

// The selected entry and the per-session states, read from the store. ui-sessions.js owns and writes them.
let active;
let states;
followSessions((entry, chats) => {
  active = entry;
  states = chats;
});
// Calls into the module above this one (see ui-dom.js). The names are bound through a pattern because each
// function has one plain declaration, in the module that owns it.
const { accessRequired, refreshSessionSummaries, renderSessions } =
  upcalls("accessRequired", "refreshSessionSummaries", "renderSessions");

export let source = null;
// The server sends a heartbeat every second; this long without one marks the stream stalled, and twice this long
// replaces it.
const STALL_MS = 8000;

// The one place that drops the stream: other modules read `source` but cannot assign it.
export function closeStream() {
  source?.close();
  source = null;
}

function suspendConnection() {
  if (!active || !source) return;
  source.close();
  source = null;
  const state = states.get(active.id);
  state.connection = "disconnected";
  state.pending = [];
  renderSessions();
  renderFooter();
}

function suspendPage() {
  const focused = document.activeElement;
  if (window.matchMedia("(pointer: coarse)").matches && focused === message) {
    focused.blur();
  }
  suspendConnection();
}

function resumeConnection() {
  if (active && !source && !document.hidden) connectSession();
}

export function connectSession() {
  // A session list can finish loading after the tab has gone into the background.
  if (document.hidden) return suspendConnection();
  source?.close();
  const { id } = active;
  const state = states.get(id);
  state.connection = "connecting";
  state.pending = [];
  renderSessions();
  renderFooter();

  const stream = new EventSource(`/api/events?session=${encodeURIComponent(id)}`);
  source = stream;
  let rotationTimer = null;
  let heartbeatTimer = null;
  let checkingAccess = false;
  function heard() {
    clearTimeout(heartbeatTimer);
    heartbeatTimer = setTimeout(silent, STALL_MS);
  }
  // A stream can stay open and say nothing, for example a half-open link after a phone sleeps or changes network.
  // It never fires an error, so the page opens a new one instead of waiting for a reload.
  function silent() {
    if (source !== stream || document.hidden) return;
    if (state.connection === "connected") {
      state.connection = "stalled";
      renderSessions();
      renderFooter();
      heartbeatTimer = setTimeout(silent, STALL_MS);
    } else if (["stalled", "connecting", "disconnected"].includes(state.connection)) {
      console.info(`Parlor Room: no updates for ${id}; opening a new event stream`);
      connectSession();
    }
  }
  heard();
  async function disconnect() {
    if (source !== stream) return;
    // Keep the watchdog armed. The browser's automatic retry can also go silent.
    state.connection = "disconnected";
    state.pending = [];
    renderSessions();
    renderFooter();
    if (checkingAccess) return;
    checkingAccess = true;
    try {
      await request("/api/sessions");
    } catch (error) {
      if (error.status === 401 && source === stream) {
        accessRequired(undefined, [...state.recoveredDrafts, state.draft].filter(Boolean));
      }
    } finally {
      checkingAccess = false;
    }
    if (source === stream && stream.readyState === EventSource.CLOSED) {
      setTimeout(() => {
        if (source === stream && !document.hidden) connectSession();
      }, 2000);
    }
  }
  stream.addEventListener("rotate", () => {
    if (source !== stream || state.connection !== "connected") return;
    clearTimeout(rotationTimer);
    rotationTimer = setTimeout(() => {
      rotationTimer = null;
      void disconnect();
    }, 3000);
  });
  stream.addEventListener("heartbeat", () => {
    if (source !== stream) return;
    heard();
    if (state.connection === "stalled") {
      state.connection = "connected";
      renderSessions();
      renderFooter();
    }
  });
  stream.addEventListener("snapshot", event => {
    if (source !== stream) return;
    let snapshot;
    try {
      snapshot = JSON.parse(event.data);
    } catch {
      return;
    }
    if (!snapshot || typeof snapshot !== "object") return;
    heard();
    clearTimeout(rotationTimer);
    rotationTimer = null;
    state.connection = "connected";
    state.status = typeof snapshot.status === "string" ? snapshot.status : "";
    const previousGeneration = state.generation;
    state.generation = typeof snapshot.generation === "string" ? snapshot.generation : null;
    state.canSend = snapshot.send === true && state.generation !== null;
    if (state.canSend) state.lastGeneration = state.generation;
    state.delivery = snapshot.delivery;
    state.controls = snapshot.controls && typeof snapshot.controls === "object" ? snapshot.controls : null;
    state.turnStartedAt = snapshot.turn_started_at;
    state.lastActivity = snapshot.last_activity;
    state.context = snapshot.context;
    // Text typed before the page ever knew a conversation belongs to the first one it learns.
    if (state.draft && state.draftGeneration === null) state.draftGeneration = state.generation;
    if (state.draft && state.generation && state.draftGeneration !== state.generation) {
      state.feedback = { text: STALE_DRAFT, error: true };
    }
    const nextEvents = Array.isArray(snapshot.events) ? snapshot.events.filter(item => item && typeof item === "object") : [];
    const serialized = JSON.stringify(nextEvents);
    const previousCursor = state.earlier;
    if (previousGeneration !== state.generation) {
      state.older = undefined;
      if (typeof clearSentMessages === "function") clearSentMessages(state);
    }
    if (state.older === undefined) state.earlier = snapshot.earlier ?? null;
    if (state.serialized !== serialized || previousCursor !== state.earlier || previousGeneration !== state.generation) {
      if (state.older && previousGeneration === state.generation) {
        const live = new Set(nextEvents.map(item => item.id));
        state.older = [...state.older, ...state.events].filter(item => !live.has(item.id)
          && item.timestamp >= Date.now() / 1000 - 7 * 86400);
      }
      state.events = nextEvents;
      state.serialized = serialized;
      if (typeof reconcileSentMessages === "function") reconcileSentMessages(state);
      renderEvents(state);
    } else if (state.sentMessages?.length && reconcileSentMessages(state)) {
      renderEvents(state);
    }
    const pending = Array.isArray(snapshot.pending) ? snapshot.pending.filter(item =>
      item && (typeof item.id === "string" || Number.isSafeInteger(item.id)) && typeof item.summary === "string") : [];
    const pendingIds = new Set(pending.map(item => String(item.id)));
    for (const id of state.resolved) {
      if (!pendingIds.has(id)) state.resolved.delete(id);
    }
    state.pending = pending.filter(item => !state.resolved.has(String(item.id)));
    renderSessions();
    renderFooter();
  });
  stream.addEventListener("error", () => {
    if (rotationTimer === null) void disconnect();
  });
}

export function initConnection() {
  window.addEventListener("pagehide", suspendPage);
  window.addEventListener("pageshow", resumeConnection);
  window.addEventListener("offline", suspendConnection);
  window.addEventListener("online", resumeConnection);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) suspendPage();
    else {
      resumeConnection();
      void refreshSessionSummaries();
    }
  });
}
