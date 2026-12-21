// The conversation: the transcript, the working row under it, approval cards, and the reply and code actions.
import { elapsedLabel, eventRows, hasPeerResultChanges, isToolStep } from "./transcript-view.js";
import {
  approvals, conversationHistory, element, events, followSessions, request, setNotice, textElement, upcalls,
} from "./ui-dom.js";

// The selected entry and the per-session states, read from the store. ui-sessions.js owns and writes them.
let active;
let states;
followSessions((entry, chats) => {
  active = entry;
  states = chats;
});
// Calls into the modules above this one (see ui-dom.js). The names are bound through a pattern because each
// function has one plain declaration, in the module that owns it.
const { accessRequired, renderFooter, renderSessions } = upcalls("accessRequired", "renderFooter", "renderSessions");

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

export function clearSentMessages(state) {
  if (!state) return;
  state.sentMessages = [];
  state.liveDuringSend = undefined;
  state.matchedEventIds?.clear();
  state.matchedUserIndices?.clear();
}

export function reconcileSentMessages(state) {
  const pending = state?.sentMessages;
  // Only rows observed live may follow the send into retained history.
  if (state?.sending) {
    state.liveDuringSend ??= new WeakSet();
    for (const row of state.events ?? []) {
      if (isUserTranscriptEntry(row) && row.id != null) state.liveDuringSend.add(row);
    }
  }
  if (!pending?.length) return false;
  const retained = state.older?.filter(row => state.liveDuringSend?.has(row)) ?? [];
  const normalize = text => text.replace(/\r\n?/g, "\n").replace(/[^\S\n]+/g, " ").trim();
  const matchedIds = state.matchedEventIds ?? (state.matchedEventIds = new Set());
  const matchedIndices = state.matchedUserIndices ?? (state.matchedUserIndices = new Set());
  let changed = false;
  let userIndex = 0;
  for (const item of [...retained, ...(state.events ?? [])]) {
    if (!isUserTranscriptEntry(item)) continue;
    const index = userIndex++;
    const target = normalize(item.text);
    const hasId = item.id !== undefined && item.id !== null;
    if (hasId ? matchedIds.has(item.id) : matchedIndices.has(index)) continue;
    let matchedRange = null;
    for (let start = 0; start < pending.length && !matchedRange; start++) {
      let combined = "";
      for (let end = start; end < pending.length; end++) {
        const copy = pending[end];
        const eligible = hasId ? !copy.baselineIds.has(item.id) : index >= copy.baselineUserCount;
        if (!eligible) break;
        combined = end === start ? copy.text : `${combined}\n${copy.text}`;
        if (normalize(combined) === target) {
          matchedRange = [start, end];
          break;
        }
      }
    }
    if (matchedRange) {
      pending.splice(matchedRange[0], matchedRange[1] - matchedRange[0] + 1);
      if (hasId) matchedIds.add(item.id);
      else matchedIndices.add(index);
      changed = true;
      if (!pending.length) break;
    }
  }
  return changed;
}

export function recordSentMessage(state, text, generation, baseline) {
  if (!state || state.generation !== generation) return false;
  const pending = state.sentMessages ?? (state.sentMessages = []);
  state.nextSentId = (state.nextSentId ?? 0) + 1;
  pending.push({
    id: `sent-${state.nextSentId}`,
    text,
    baselineIds: baseline?.ids ?? new Set(),
    baselineUserCount: baseline?.userCount ?? 0,
  });
  reconcileSentMessages(state);
  return true;
}

function saveMessageSelection(selection, next) {
  const endpoint = node => {
    if (node.nodeType !== Node.TEXT_NODE) return null;
    const copy = node.parentElement.closest(".message > .copy");
    if (!copy || node.parentElement.closest(".code-bar")) return null;
    const { messageId, rawText } = copy.parentElement.dataset;
    if (!messageId) return null;
    const row = next.find(item => item.dataset.messageId === messageId && item.dataset.rawText === rawText);
    if (!row) return null;
    const path = [];
    // Code buttons are inserted after the Markdown is rendered.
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
  const sentRows = (state.sentMessages ?? []).map(item => ({
    id: item.id, role: "user", text: item.text, sent: true,
  }));
  const rows = [...(state.older ?? []), ...state.events, ...sentRows];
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
    if (typeof playing !== "undefined") playing?.stop();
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
  for (const pre of events.querySelectorAll(".message.assistant pre")) {
    if (pre.querySelector(".code-bar")) continue;
    const bar = textElement("div", "", "code-bar");
    const button = textElement("button", "Copy", "code-copy");
    button.type = "button";
    button.setAttribute("aria-label", "Copy code");
    bar.append(button);
    pre.prepend(bar);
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

function makeApprovalCard(sessionId, item) {
  const card = document.createElement("article");
  card.className = "approval";
  card.dataset.id = String(item.id);
  const actions = document.createElement("div");
  actions.className = "approval-actions";
  for (const [label, decision] of [["Approve", "accept"], ["Deny", "decline"]]) {
    const button = textElement("button", label, decision === "decline" ? "secondary" : "");
    button.type = "button";
    button.dataset.decision = decision;
    button.addEventListener("click", () => decide(sessionId, card.dataset.id, decision));
    actions.append(button);
  }
  card.append(textElement("strong", "Permission required"), textElement("p", item.summary, "copy"), actions);
  return card;
}

export function renderApprovals(session, state) {
  const pending = session.approvals ? state.pending : [];
  const current = new Map(Array.from(approvals.children, card => [card.dataset.id, card]));
  for (const item of pending) {
    const id = String(item.id);
    let card = current.get(id);
    if (!card) {
      card = makeApprovalCard(session.id, item);
      approvals.append(card);
    }
    const summary = card.querySelector(".copy");
    if (summary.textContent !== item.summary) summary.textContent = item.summary;
    const choices = Array.isArray(item.decisions) ? item.decisions : ["accept", "decline"];
    for (const button of card.querySelectorAll("button")) {
      button.hidden = !choices.includes(button.dataset.decision);
      button.disabled = state.connection !== "connected" || state.deciding.has(id);
    }
    current.delete(id);
  }
  for (const card of current.values()) card.remove();
  approvals.hidden = pending.length === 0;
}

async function decide(sessionId, id, decision) {
  const state = states.get(sessionId);
  if (active?.id !== sessionId || state.connection !== "connected" || state.deciding.has(id)) return;
  state.deciding.add(id);
  renderFooter();
  try {
    await request("/api/decision", { session: sessionId, id, decision });
    state.feedback = { text: "Decision sent.", error: false };
  } catch (error) {
    if (error.status === 401) return accessRequired();
    if ([404, 409, 410].includes(error.status)) {
      state.feedback = { text: "This approval is no longer pending.", error: false };
    } else {
      state.feedback = { text: "Decision could not be confirmed. Check the terminal.", error: true };
    }
  } finally {
    state.deciding.delete(id);
    state.resolved.add(id);
    state.pending = state.pending.filter(item => String(item.id) !== id);
    renderSessions();
    if (active?.id === sessionId) renderFooter();
  }
}

function copyReply(button, text, target = button.closest(".message").querySelector(".copy")) {
  const done = () => {
    button.dataset.done = "true";
    setTimeout(() => delete button.dataset.done, 1500);
  };
  const selectInstead = () => {
    // Select only the requested text when clipboard access is unavailable or refused.
    const range = document.createRange();
    range.selectNodeContents(target);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
  };
  if (!navigator.clipboard) return selectInstead();
  navigator.clipboard.writeText(text).then(done, selectInstead);
}

let playing = null;

export function stopPlayback() {
  playing?.stop();
}

function playMessage(button, text) {
  const synth = window.speechSynthesis;
  const previous = playing;
  const canceled = Boolean(previous?.stop());
  if (previous?.button === button) return;
  if (!synth) return setNotice("No local playback voice is available.", true);
  let timer = null;
  let onVoices = null;
  let speech = null;
  const entry = { button, stop: null };
  const cleanup = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    if (onVoices) synth.removeEventListener?.("voiceschanged", onVoices);
    onVoices = null;
  };
  const finish = () => {
    cleanup();
    if (playing !== entry) return;
    playing = null;
    button.textContent = "Play";
  };
  entry.stop = () => {
    const hadSpeech = Boolean(speech);
    finish();
    if (hadSpeech) synth.cancel();
    return hadSpeech;
  };
  playing = entry;
  button.textContent = "Stop";

  const speakVoices = voices => {
    if (playing !== entry) return;
    const voice = voices.find(item => item.localService);
    if (!voice) {
      finish();
      return setNotice("No local playback voice is available.", true);
    }
    speech = new SpeechSynthesisUtterance(text);
    speech.voice = voice;
    speech.onend = speech.onerror = finish;
    const startSpeech = () => {
      timer = null;
      if (playing !== entry) return;
      synth.speak(speech);
    };
    // Defer speak() across a 0 ms turn after cancel() or while speech is tearing down so iOS does not drop it.
    if (canceled || synth.speaking || synth.pending) {
      timer = setTimeout(startSpeech, 0);
    } else {
      startSpeech();
    }
  };

  const voices = synth.getVoices();
  if (!voices.length && typeof synth.addEventListener === "function") {
    onVoices = () => {
      synth.removeEventListener?.("voiceschanged", onVoices);
      onVoices = null;
      if (playing !== entry) return;
      speakVoices(synth.getVoices());
    };
    synth.addEventListener("voiceschanged", onVoices, { once: true });
    return;
  }
  speakVoices(voices);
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
  events.addEventListener("mousedown", event => {
    if (event.target.closest(".message-actions, .code-copy")) event.preventDefault();
  });
  events.addEventListener("click", event => {
    if (suppressTap && event.detail) {
      event.preventDefault();
      return;
    }
    const row = event.target.closest(".message");
    const button = event.target.closest("button");
    if (button?.matches(".code-copy")) {
      const code = button.closest("pre")?.querySelector("code");
      if (code) copyReply(button, code.textContent, code);
    } else if (button?.matches(".message-copy")) {
      copyReply(button, row.dataset.rawText);
    } else if (button?.matches(".message-play")) {
      playMessage(button, row.querySelector(".copy").innerText);
    } else if (phone.matches && !event.target.closest("button, a, summary") && getSelection().isCollapsed) {
      toggleActions(row);
    }
  });
}
