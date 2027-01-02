// The event stream of the active entry: connect, heartbeat and stall, rotation, reconnect, and page suspend. The
// entry's `kind` picks the stream: a session's (`/api/events`) or a room's (`/api/room/events`).
import { STALE_DRAFT, renderFooter } from "../composer/ui-composer.js";
import { renderEvents } from "../messages/ui-messages.js";
import { holdOutbox, reconcileOutbox, restoreOutbox } from "../messages/ui-outbox.js";
import { request } from "./api.js";
import { followSessions, message, upcalls } from "./legacy-dom.js";
import { identityEnded } from "./me.js";
import { createSlice } from "./store.js";

// `rooms[id]` is the last snapshot of a room, with the keys the server gave it, and `connection`: the same five words
// a session's state uses. Only this module writes it.
const roomsSlice = createSlice("rooms", {});

function writeRoom(id, change) {
  roomsSlice.update(rooms => ({ ...rooms, [id]: change(rooms[id]) }));
}

// The selected entry and the per-session states, read from the store. sessions/ui-sessions.js owns and writes them.
let active;
let states;
followSessions((entry, chats) => {
  active = entry;
  states = chats;
  // A room that left the list, or a refused cookie, takes its messages out of the page's memory.
  roomsSlice.update(rooms => Object.keys(rooms).every(id => chats.has(id)) ? rooms
    : Object.fromEntries(Object.entries(rooms).filter(([id]) => chats.has(id))));
});
// Calls into the module above this one (see legacy-dom.js). The names are bound through a pattern because each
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
  state.permissionSnapshot = null;
  if (active.kind === "room") writeRoom(active.id, current => ({ ...current, connection: "disconnected" }));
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
  // The end of the identity closed the stream, and each listener below drops an event of a stream that is not `source`.
  // So it is enough that no new one opens until the page has loaded again. The page tests run this function without the
  // imports, hence the `typeof`.
  if (typeof identityEnded === "function" && identityEnded()) return closeStream();
  // A session list can finish loading after the tab has gone into the background.
  if (document.hidden) return suspendConnection();
  source?.close();
  const { id } = active;
  const room = active.kind === "room";
  const state = states.get(id);
  function setConnection(connection) {
    state.connection = connection;
    if (connection !== "connected") state.permissionSnapshot = null;
    if (room) writeRoom(id, current => ({ ...current, connection }));
  }
  setConnection("connecting");
  state.pending = [];
  renderSessions();
  renderFooter();

  const stream = new EventSource(room ? `/api/room/events?room=${encodeURIComponent(id)}`
    : `/api/events?session=${encodeURIComponent(id)}`);
  source = stream;
  let rotationTimer = null;
  let heartbeatTimer = null;
  let checkingAccess = false;
  let limited = false;
  function heard() {
    clearTimeout(heartbeatTimer);
    heartbeatTimer = setTimeout(silent, STALL_MS);
  }
  // A stream can stay open and say nothing, for example a half-open link after a phone sleeps or changes network.
  // It never fires an error, so the page opens a new one instead of waiting for a reload.
  function silent() {
    if (source !== stream || document.hidden) return;
    if (state.connection === "connected") {
      setConnection("stalled");
      renderSessions();
      renderFooter();
      heartbeatTimer = setTimeout(silent, STALL_MS);
    } else if (["stalled", "connecting", "disconnected", "limited"].includes(state.connection)) {
      console.info(`Parlor Room: no updates for ${id}; opening a new event stream`);
      connectSession();
    }
  }
  heard();
  async function disconnect() {
    if (source !== stream) return;
    // Keep the watchdog armed. The browser's automatic retry can also go silent.
    setConnection("disconnected");
    state.pending = [];
    renderSessions();
    renderFooter();
    if (checkingAccess) return;
    checkingAccess = true;
    const refused = () => request("/api/sessions").then(() => false, error => error.status === 401 && source === stream);
    try {
      // A touch in another tab ends this cookie a moment before the browser has the new one: ask once more.
      if (await refused() && (await new Promise(resolve => setTimeout(resolve, 1000)), await refused())) {
        accessRequired();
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
  stream.addEventListener("too_many_streams", () => {
    if (source !== stream) return;
    limited = true;
    heard();
    clearTimeout(rotationTimer);
    rotationTimer = null;
    setConnection("limited");
    state.pending = [];
    renderSessions();
    renderFooter();
  });
  stream.addEventListener("heartbeat", () => {
    if (source !== stream) return;
    limited = false;
    heard();
    const waited = state.answerPending;
    state.answerPending = false;
    if (state.connection === "stalled") {
      setConnection("connected");
      renderSessions();
      renderFooter();
    } else if (waited) renderFooter();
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
    limited = false;
    heard();
    clearTimeout(rotationTimer);
    rotationTimer = null;
    state.connection = "connected";
    if (room) {
      // The room view reads its snapshot from the store. Nothing below this block knows a room's keys.
      writeRoom(id, () => ({ ...snapshot, connection: "connected" }));
      renderSessions();
      renderFooter();
      return;
    }
    state.status = typeof snapshot.status === "string" ? snapshot.status : "";
    const previousGeneration = state.generation;
    state.generation = typeof snapshot.generation === "string" ? snapshot.generation : null;
    state.phase = snapshot.phase;
    state.canSend = snapshot.send === true && state.generation !== null;
    if (state.canSend) state.lastGeneration = state.generation;
    state.delivery = snapshot.delivery;
    state.deliveryId = snapshot.delivery_id;
    // Both name messages of this page by their ID: the ones that left the agent's queue unread, and the ones in the events.
    state.takenBack = Array.isArray(snapshot.taken_back) ? snapshot.taken_back : [];
    state.sentAs = snapshot.sent_as && typeof snapshot.sent_as === "object" ? snapshot.sent_as : {};
    state.answerPending = false;
    state.controls = snapshot.controls && typeof snapshot.controls === "object" ? snapshot.controls : null;
    state.turnStartedAt = snapshot.turn_started_at;
    state.lastActivity = snapshot.last_activity;
    // The newest message of the agent; absent when this read shows no conversation.
    state.lastReply = snapshot.last_reply;
    state.context = snapshot.context;
    const offers = snapshot.setting_offers;
    state.settingOffers = offers && typeof offers === "object" && !Array.isArray(offers) ? offers : null;
    // The composer's own idea of a draft: some text, a picture that waits, or a file.
    const hasDraft = state.draft || state.draftPictures?.length || state.draftFile;
    // A draft started before the page knows a conversation belongs to the first one it learns.
    if (hasDraft && state.draftGeneration === null) state.draftGeneration = state.generation;
    const readEvents = Array.isArray(snapshot.events) ? snapshot.events.filter(item => item && typeof item === "object") : [];
    // A read with no row and with more to read above it found nothing yet: the same conversation keeps its rows, and
    // the place of "Load earlier" stays with them.
    const foundNothing = readEvents.length === 0 && Boolean(snapshot.earlier) && previousGeneration === state.generation
      && state.events?.length > 0;
    const nextEvents = foundNothing ? state.events : readEvents;
    // The answered requests are drawn with the events, so a change of them alone draws the list again.
    state.answered = snapshot.answered;
    const serialized = JSON.stringify(snapshot.answered ? [nextEvents, snapshot.answered] : nextEvents);
    const previousCursor = state.earlier;
    if (previousGeneration !== state.generation) {
      state.older = state.found = state.finding = undefined;
      state.loadingEarlier = undefined;
      if (typeof holdOutbox === "function") holdOutbox(state, previousGeneration);
    }
    if (typeof restoreOutbox === "function") restoreOutbox(state, snapshot);
    // A disjoint snapshot starts a new history window. An earlier page for the discarded window no longer fits.
    if (previousGeneration === state.generation && readEvents.length > 0) {
      const held = new Set([...(state.older ?? []), ...(state.events ?? [])].map(item => item.id));
      if (!readEvents.some(item => held.has(item.id))) {
        state.older = undefined;
        state.loadingEarlier = undefined;
      }
    }
    if (state.older === undefined && !foundNothing) state.earlier = snapshot.earlier ?? null;
    if (state.serialized !== serialized || previousCursor !== state.earlier || previousGeneration !== state.generation) {
      if (state.older && previousGeneration === state.generation) {
        // A row with no timestamp stays: Codex sends such rows when it does not know the turn's start, and the
        // comparison `timestamp >= cutoff` is false for them. Only a row older than a week goes.
        const live = new Set(nextEvents.map(item => item.id));
        // Only the rows above the first one that stays are older. A step that gave way below it (`with_messages` in
        // parlor_room/transcript.py) would stand in the wrong place.
        const first = state.events.findIndex(item => live.has(item.id));
        const above = first < 0 ? state.events : state.events.slice(0, first);
        state.older = [...state.older, ...above].filter(item => !live.has(item.id)
          && !(item.timestamp < Date.now() / 1000 - 7 * 86400));
      }
      state.events = nextEvents;
      state.serialized = serialized;
      if (typeof reconcileOutbox === "function") reconcileOutbox(state);
      renderEvents(state);
    } else if ((state.outbox?.length || state.heldMessages) && reconcileOutbox(state)) {
      renderEvents(state);
    }
    if (state.generation) {
      if (hasDraft && state.draftGeneration !== state.generation) {
        state.feedback = { text: STALE_DRAFT, error: true };
      } else if (state.feedback?.text === STALE_DRAFT) {
        state.feedback = undefined;
      }
    }
    const pending = Array.isArray(snapshot.pending) ? snapshot.pending.filter(item =>
      item && (typeof item.id === "string" || Number.isSafeInteger(item.id)) && typeof item.summary === "string") : [];
    // Keep the last live prompt's identity independently of local decisions that hide its card.
    state.previousPermission = state.permissionSnapshot;
    state.permissionSnapshot = pending.length === 1
      ? { id: pending[0].id, turn: state.controls?.stop, generation: state.generation } : null;
    const pendingIds = new Set(pending.map(item => String(item.id)));
    for (const id of state.resolved) {
      if (!pendingIds.has(id)) state.resolved.delete(id);
    }
    state.pending = pending.filter(item => !state.resolved.has(String(item.id)));
    renderSessions();
    renderFooter();
  });
  stream.addEventListener("error", () => {
    if (source !== stream) return;
    if (limited) {
      // The server ended this attempt right after `too_many_streams`; EventSource retries on its own.
      limited = false;
      if (typeof EventSource.CLOSED === "number" && stream.readyState === EventSource.CLOSED) {
        setTimeout(() => {
          if (source === stream && !document.hidden) connectSession();
        }, 2000);
      }
      return;
    }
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
