// The conversation: the list of rows, the working row under it, and the touch gestures. The rows are Preact components
// (row.js, rows.js); what their buttons do is in ui-actions.js.
import { request } from "../core/api.js";
import { conversationHistory, element, events, followSessions, setNotice, textElement } from "../core/legacy-dom.js";
import { eventRows } from "./rows.js";
import { elapsedLabel, hasPeerResultChanges, isToolStep } from "./transcript-view.js";
import { stopPlayback } from "./ui-actions.js";

export { stopPlayback };

// The selected entry, read from the store. sessions/ui-sessions.js owns and writes it.
let active;
followSessions(entry => {
  active = entry;
});

let workingClock = null;
let workingSince = null;
let displayedActivity = null;

function showWorkingTime(startedAt) {
  if (workingSince === startedAt) return;
  workingSince = startedAt;
  clearInterval(workingClock);
  workingClock = null;
  const timer = element("working-time");
  timer.hidden = startedAt === null;
  if (timer.hidden) return;
  const tick = () => {
    const seconds = Math.max(0, Math.floor(Date.now() / 1000) - startedAt);
    const text = `· ${elapsedLabel(seconds)}`;
    if (timer.textContent !== text) timer.textContent = text;
  };
  tick();
  workingClock = setInterval(tick, 1000);
}

// Counts the tool steps since the last user message. Only the count is shown, so the
// working row never repeats command text or output.
function turnSteps(items) {
  let count = 0;
  for (let index = items.length - 1; index >= 0; index--) {
    if (items[index].role === "user" && items[index].kind !== "peer") break;
    if (isToolStep(items[index])) count++;
  }
  return count;
}

export function sessionStatus(state, label) {
  if (state.connection === "connecting") return ["connecting", "Connecting…"];
  if (state.connection === "disconnected") return ["offline", "Connection lost. Reconnecting…"];
  if (state.connection === "stalled") return ["offline", "No recent updates. Waiting for connection…"];
  if (state.status === "Terminal status is slow.") return ["connecting", state.status];
  if (state.status?.includes("unavailable") || state.status?.startsWith("Session moved")) {
    return ["offline", `${label} is unreachable`];
  }
  if ((state.pendingCount ?? state.pending?.length) > 0) return ["approval", "Waiting for approval"];
  if (state.controls?.active || state.status === "Working" || state.status?.startsWith("The session is busy.")) {
    return ["working", "Working"];
  }
  if (state.canSend && state.status === "Connected") return ["ready", "Ready for a message"];
  return ["ready", state.status || "Connected"];
}

export function renderSessionStatus(state, label) {
  const [kind, text] = sessionStatus(state, label);
  setSessionStatus(kind, text, state.turnStartedAt, kind === "working" ? turnSteps(state.events ?? []) : 0,
    kind === "working" ? `${label} is working` : text);
}

// The header dot carries the state at a glance. The row under the last message says it in
// words, and shows only while the agent works or the connection is not live.
export function setSessionStatus(kind, text, startedAt = null, steps = 0, title = text) {
  const row = element("session-status");
  const statusText = element("session-status-text");
  const dot = element("status-dot");
  if (statusText.textContent !== text) statusText.textContent = text;
  if (row.dataset.state !== kind) row.dataset.state = kind;
  row.hidden = !["working", "approval", "offline", "connecting"].includes(kind);
  if (dot.dataset.state !== kind) dot.dataset.state = kind;
  if (dot.title !== title) dot.title = title;
  element("working-dots").hidden = kind !== "working";
  const stepText = steps === 1 ? "· 1 step" : `· ${steps} steps`;
  const stepLabel = element("working-steps");
  stepLabel.hidden = steps === 0;
  if (steps && stepLabel.textContent !== stepText) stepLabel.textContent = stepText;
  showWorkingTime(kind === "working" && Number.isSafeInteger(startedAt) && startedAt > 0 ? startedAt : null);
}

// Locally-sent copies stay only in page memory until their exact text appears in a new user transcript entry.
function isUserTranscriptEntry(item) {
  return Boolean(item) && item.role === "user" && item.kind !== "peer" && item.kind !== "tool"
    && typeof item.text === "string";
}

export function sentBaseline(state) {
  const ids = new Set();
  let userCount = 0;
  for (const item of state?.older ?? []) {
    if (isUserTranscriptEntry(item) && item.id !== undefined && item.id !== null) ids.add(item.id);
  }
  for (const item of state?.events ?? []) {
    if (!isUserTranscriptEntry(item)) continue;
    if (item.id !== undefined && item.id !== null) ids.add(item.id);
    userCount++;
  }
  return { ids, userCount };
}

// The view got a new generation. A terminal that drops out for a moment causes that too, so the copies are held until
// the next events show whether this is still the same conversation. The matched entries keep their mark: their IDs
// belong to one conversation.
export function clearSentMessages(state) {
  if (!state) return;
  const ids = new Set((state.events ?? []).map(item => item.id).filter(id => id !== undefined && id !== null));
  const held = state.heldMessages;
  state.heldMessages = {
    ids: ids.size || !held ? ids : held.ids,
    sent: [...(held?.sent ?? []), ...(state.sentMessages ?? [])],
    failed: [...(held?.failed ?? []), ...(state.failedMessages ?? [])],
  };
  state.sentMessages = [];
  state.failedMessages = [];
  state.liveDuringSend = undefined;
  state.matchedUserIndices?.clear();
}

// Moves each message to its next delivery state: "sent", "unconfirmed" or "delivered". The gate reports only on the
// newest message it took (`state.receipt`). Returns true when a row changed.
export function reconcileSentMessages(state) {
  // Only rows observed live may follow the send into retained history.
  if (state?.sending) {
    state.liveDuringSend ??= new WeakSet();
    for (const row of state.events ?? []) {
      if (isUserTranscriptEntry(row) && row.id != null) state.liveDuringSend.add(row);
    }
  }
  const held = state?.heldMessages;
  if (held && state.events?.length) {
    state.heldMessages = undefined;
    if (state.events.some(item => held.ids.has(item.id))) {
      state.sentMessages = [...held.sent, ...(state.sentMessages ?? [])];
      state.failedMessages = [...held.failed, ...(state.failedMessages ?? [])];
    }
  }
  let changed = false;
  if (state?.delivery === "unconfirmed" && state.receipt?.delivery === "sent") {
    state.receipt.delivery = "unconfirmed";
    changed = true;
  }
  const waiting = [...(state?.sentMessages ?? []), ...(state?.failedMessages ?? [])];
  if (!waiting.length) return changed;
  const retained = state.older?.filter(row => state.liveDuringSend?.has(row)) ?? [];
  const normalize = text => text.replace(/\r\n?/g, "\n").replace(/[^\S\n]+/g, " ").trim();
  const matchedIds = state.matchedEventIds ?? (state.matchedEventIds = new Set());
  const matchedIndices = state.matchedUserIndices ?? (state.matchedUserIndices = new Set());
  let userIndex = 0;
  for (const item of [...retained, ...(state.events ?? [])]) {
    if (!isUserTranscriptEntry(item)) continue;
    const index = userIndex++;
    const target = normalize(item.text);
    const hasId = item.id !== undefined && item.id !== null;
    if (hasId ? matchedIds.has(item.id) : matchedIndices.has(index)) continue;
    const match = copies => {
      for (let start = 0; start < copies.length; start++) {
        let combined = "";
        for (let end = start; end < copies.length; end++) {
          const copy = copies[end];
          const eligible = hasId ? !copy.baselineIds.has(item.id) : index >= copy.baselineUserCount;
          if (!eligible) break;
          combined = end === start ? copy.text : `${combined}\n${copy.text}`;
          if (normalize(combined) === target) return copies.slice(start, end + 1);
        }
      }
      return null;
    };
    // Of two messages with the same text, the one that is still on its way comes before the unconfirmed one.
    const matched = match(waiting.filter(copy => copy.delivery === "sent")) ?? match(waiting);
    if (matched) {
      for (const copy of matched) {
        waiting.splice(waiting.indexOf(copy), 1);
        copy.delivery = "delivered";
        // The line about a failed send has nothing left to ask once its text is here.
        if (state.feedback?.sentText === copy.text) state.feedback = null;
      }
      if (hasId) matchedIds.add(item.id);
      else matchedIndices.add(index);
      changed = true;
      if (!waiting.length) break;
    }
  }
  const open = copy => copy.delivery !== "delivered";
  state.sentMessages = (state.sentMessages ?? []).filter(open);
  state.failedMessages = (state.failedMessages ?? []).filter(open);
  return changed;
}

// `delivery` is "sent" when the gate took the message, and "unconfirmed" when the send failed. The text of a failed
// send goes back into the draft, so sending it again replaces its row.
export function recordSentMessage(state, text, generation, baseline, delivery = "sent") {
  if (!state || state.generation !== generation) return false;
  state.nextSentId = (state.nextSentId ?? 0) + 1;
  const copy = {
    id: `sent-${state.nextSentId}`,
    order: state.nextSentId,
    text,
    delivery,
    baselineIds: baseline?.ids ?? new Set(),
    baselineUserCount: baseline?.userCount ?? 0,
  };
  state.failedMessages = (state.failedMessages ?? []).filter(item => item.text !== text);
  if (delivery === "sent") state.sentMessages = [...(state.sentMessages ?? []), copy];
  else state.failedMessages.push(copy);
  reconcileSentMessages(state);
  if (delivery === "sent") {
    // Until the next snapshot, `state.delivery` is still the word on the message before this one.
    if (state.delivery === "unconfirmed" && state.receipt?.delivery === "delivered") state.delivery = null;
    state.receipt = copy;
  }
  return true;
}

function saveMessageSelection(selection, next) {
  const endpoint = node => {
    if (node.nodeType !== Node.TEXT_NODE) return null;
    const copy = node.parentElement.closest(":is(.message, .marked) > .copy");
    if (!copy || node.parentElement.closest(".code-bar")) return null;
    const { messageId, rawText } = copy.closest(".message").dataset;
    if (!messageId) return null;
    const row = next.find(item => item.dataset.messageId === messageId && item.dataset.rawText === rawText);
    if (!row) return null;
    const path = [];
    // Code buttons are not part of the message text.
    const children = parent => [...parent.childNodes].filter(child => !child.classList?.contains("code-bar"));
    for (let child = node; child !== copy; child = child.parentNode) {
      path.push(children(child.parentNode).indexOf(child));
    }
    let target = row.querySelector(".copy");
    for (const index of path.reverse()) {
      if (!target) return null;
      target = children(target)[index];
    }
    return target?.data === node.data ? target : null;
  };
  const anchor = endpoint(selection.anchorNode);
  const focus = endpoint(selection.focusNode);
  const { anchorOffset, focusOffset } = selection;
  if (!anchor || !focus) return null;
  return () => selection.setBaseAndExtent(anchor, anchorOffset, focus, focusOffset);
}

export function renderEvents(state, resetScroll = false) {
  const sentRows = [...(state.sentMessages ?? []), ...(state.failedMessages ?? [])]
    .sort((first, second) => first.order - second.order)
    .map(item => ({
      id: item.id, role: "user", text: item.text, sent: item.delivery === "sent", delivery: item.delivery,
    }));
  // The entry that brought the text of a message sent in this page takes over its mark.
  const transcript = [...(state.older ?? []), ...state.events]
    .map(item => state.matchedEventIds?.has(item.id) ? { ...item, delivery: "delivered" } : item);
  const rows = [...transcript, ...sentRows];
  const sameView = displayedActivity?.state === state && displayedActivity.generation === state.generation;
  const previous = sameView ? displayedActivity.rows : [];
  const append = !resetScroll && previous.length > 0 && previous.length <= rows.length
    && previous.every((item, index) => sameTranscriptEvent(item, rows[index]))
    && !(rows.length > previous.length && isToolStep(previous.at(-1)) && isToolStep(rows[previous.length]))
    && !hasPeerResultChanges(previous, rows.slice(previous.length));
  const nearBottom = conversationHistory.scrollHeight - conversationHistory.scrollTop - conversationHistory.clientHeight < 100;
  const previousScroll = conversationHistory.scrollTop;
  const selection = globalThis.getSelection?.();
  const selecting = sameView && selection?.anchorNode && !selection.isCollapsed && events.contains(selection.anchorNode);
  const activityStates = new Map();
  let focusedActivityId;
  if (sameView && !append) {
    for (const disclosure of events.querySelectorAll("details.activity")) {
      const items = disclosure.querySelectorAll("[data-activity-id]");
      for (const item of items) activityStates.set(item.dataset.activityId, disclosure.open);
      if (document.activeElement === disclosure.firstElementChild) {
        focusedActivityId = items[0]?.dataset.activityId;
      }
    }
  }
  if (!append) {
    // The page tests run this function without the playback module.
    if (typeof stopPlayback === "function") stopPlayback();
    delete events.dataset.times;
  }
  displayedActivity = { state, generation: state.generation, rows };
  if (append) {
    const added = rows.slice(previous.length);
    if (added.some(item => item.role === "user" && item.kind !== "peer")) {
      for (const row of events.querySelectorAll('.message[data-current-turn="true"]')) {
        row.dataset.currentTurn = "false";
      }
    }
    events.append(...eventRows(added));
  } else if (rows.length) {
    const next = eventRows(rows, activityStates);
    // A regrouped tool or reconciled send can rebuild the list around a selected reply.
    // Keep the endpoints only when both messages and their markup are unchanged.
    const restore = selecting && saveMessageSelection(selection, next);
    events.replaceChildren(...next);
    if (restore) restore();
  } else {
    events.replaceChildren(textElement("p", "No conversation messages yet.", "empty"));
  }
  events.querySelector(".load-earlier")?.remove();
  if (state.earlier) {
    const button = textElement("button", "Load earlier", "load-earlier");
    button.type = "button";
    button.disabled = Boolean(state.loadingEarlier);
    button.addEventListener("click", () => loadEarlier(state));
    events.prepend(button);
  }
  conversationHistory.scrollTop = resetScroll || (nearBottom && !selecting) ? conversationHistory.scrollHeight : previousScroll;
  if (focusedActivityId !== undefined) {
    for (const item of events.querySelectorAll("[data-activity-id]")) {
      if (item.dataset.activityId === focusedActivityId) {
        item.closest("details").firstElementChild.focus({ preventScroll: true });
        break;
      }
    }
  }
}

function sameTranscriptEvent(previous, current) {
  // Stream objects are recreated for each snapshot; all displayed fields are primitives.
  const keys = Object.keys(previous);
  return keys.length === Object.keys(current).length
    && keys.every(key => Object.hasOwn(current, key) && previous[key] === current[key]);
}

async function loadEarlier(state) {
  if (!active || state.loadingEarlier || !state.earlier) return;
  const id = active.id;
  const generation = state.generation;
  const before = state.earlier;
  state.loadingEarlier = true;
  renderEvents(state);
  try {
    const params = new URLSearchParams({ session: id, generation, before });
    const page = await request(`/api/history?${params}`);
    if (state.generation !== generation || state.earlier !== before) return;
    const known = new Set([...(state.older ?? []), ...state.events].map(item => item.id));
    state.older = [...page.events.filter(item => !known.has(item.id)), ...(state.older ?? [])];
    state.earlier = page.earlier;
    if (active?.id === id) {
      const height = conversationHistory.scrollHeight;
      const top = conversationHistory.scrollTop;
      renderEvents(state);
      conversationHistory.scrollTop = top + conversationHistory.scrollHeight - height;
    }
  } catch {
    if (active?.id === id) setNotice("Could not load earlier messages. Try again.", true);
  } finally {
    state.loadingEarlier = false;
    if (active?.id === id) renderEvents(state);
  }
}

export function initReplyActions() {
  const phone = window.matchMedia?.("(max-width: 44rem)") ?? { matches: false };
  let drag;
  let suppressTap = false;
  const finish = event => {
    if (drag?.id !== event.pointerId) return;
    drag = null;
    delete events.dataset.times;
  };
  events.addEventListener("pointerdown", event => {
    suppressTap = false;
    if (!phone.matches || !event.isPrimary || event.button !== 0 ||
        event.target.closest("button, a, pre") || !getSelection().isCollapsed) return;
    drag = { id: event.pointerId, x: event.clientX, y: event.clientY };
  });
  events.addEventListener("pointermove", event => {
    if (drag?.id !== event.pointerId) return;
    const dx = drag.x - event.clientX;
    const dy = Math.abs(drag.y - event.clientY);
    if (!getSelection().isCollapsed || (dy > 10 && dy > Math.abs(dx))) return finish(event);
    if (dx > 18 && dx > dy) {
      if (!suppressTap) events.setPointerCapture(event.pointerId);
      events.dataset.times = "true";
      suppressTap = true;
    }
  });
  function toggleActions(row) {
    const open = row?.classList.contains("show-actions");
    events.querySelector(".show-actions")?.classList.remove("show-actions");
    if (!open) row?.classList.add("show-actions");
  }
  events.addEventListener("pointerup", event => {
    // Mobile browsers can omit the click immediately after a swipe.
    if (drag?.id === event.pointerId && event.pointerType === "touch" && !suppressTap &&
        event.target?.closest?.(".message") && !event.target?.closest?.("summary") &&
        Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 10 && getSelection().isCollapsed) {
      toggleActions(event.target.closest(".message"));
      suppressTap = true;
    }
    finish(event);
  });
  events.addEventListener("pointercancel", finish);
  events.addEventListener("lostpointercapture", event => {
    if (event.target === events) finish(event);
  });
  // Runs in the capture phase, before the buttons of a row (row.js): they leave a canceled click alone.
  events.addEventListener("click", event => {
    if (suppressTap && event.detail) {
      event.preventDefault();
      return;
    }
    if (phone.matches && !event.target.closest("button, a, summary") && getSelection().isCollapsed) {
      toggleActions(event.target.closest(".message"));
    }
  }, true);
}
