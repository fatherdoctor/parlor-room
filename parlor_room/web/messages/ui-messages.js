// The conversation: the list of rows, the working row under it, and the touch gestures. The rows are Preact components
// (row.js, rows.js); what their buttons do is in ui-actions.js.
import { PHONE, keepPhonePlace } from "../shell/phone.js";
import { holdAnswered } from "../approvals/answered.js";
import { request } from "../core/api.js";
import { conversationHistory, element, events, followSessions, setNotice, textElement, upcalls } from "../core/legacy-dom.js";
import { DateLine, dayLabel, dayOf } from "../room-feed/feed.js";
import { html, render } from "../vendor/preact-htm.js";
import { eventRows } from "./rows.js";
import { didNotArrive, reconcileOutbox, rowsInOrder } from "./ui-outbox.js";
import { elapsedLabel, hasPeerResultChanges, helperCount, isStep, peerResults, shownChips } from "./transcript-view.js";


// The selected entry, read from the store. sessions/ui-sessions.js owns and writes it.
let active;
followSessions(entry => {
  active = entry;
});

// Calls into the module above this one (see core/legacy-dom.js): a press on the line of a message that did not arrive, and
// one on Edit or Remove of a message that waits in the queue.
const { changeWaiting, sendAgain } = upcalls("changeWaiting", "sendAgain");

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
  if (timer.hidden) {
    timer.textContent = "";
    return;
  }
  const tick = () => {
    const seconds = Math.max(0, Math.floor(Date.now() / 1000) - startedAt);
    const text = `· ${elapsedLabel(seconds)}`;
    if (timer.textContent !== text) timer.textContent = text;
    const line = events.querySelector(".activity[data-live] .activity-clock");
    if (line) line.textContent = text;
  };
  tick();
  workingClock = setInterval(tick, 1000);
}

// The seconds of the working line count from the last bubble, as those of the finished one do, or from the start of the turn.
function workSince(state) {
  const bubble = (state.events ?? []).findLast(item => item.kind === "picture" || !isStep(item));
  const start = state.turnStartedAt;
  if (!Number.isSafeInteger(start) || start <= 0) return null;
  return Number.isSafeInteger(bubble?.timestamp) ? Math.max(start, bubble.timestamp) : start;
}

// While the agent works there is one working line: the last line of steps, or the row under the last bubble when no step
// followed it yet. Both have the same place and height, so nothing moves when one takes over from the other.
function showWork() {
  const working = element("session-status").dataset.state === "working";
  const last = events.lastElementChild;
  // A window of older messages has no working line: the work is at the live end.
  const past = Boolean(events.dataset?.window);
  const line = working && !past && last?.classList.contains("activity") ? last : null;
  for (const old of events.querySelectorAll(".activity[data-live]")) if (old !== line) delete old.dataset.live;
  if (line) {
    line.dataset.live = "true";
    line.querySelector(".activity-clock").textContent = element("working-time").textContent;
  }
  element("session-status").classList.toggle("visually-hidden", line !== null || (working && past));
}

export function sessionStatus(state, label) {
  if (state.connection === "connecting") return ["connecting", "Connecting…"];
  if (state.connection === "disconnected") return ["offline", "Connection lost. Reconnecting…"];
  if (state.connection === "stalled") return ["offline", "No recent updates. Waiting for connection…"];
  // The words of parlor_room/sessions.py and of parlor_room/transcript.py for a read that did not come in time. The
  // conversation stays on the page, so the dot is not green.
  if (state.status === "Terminal status is slow." || state.status === "Provider is slow.") {
    return ["connecting", `Waiting for ${label}…`];
  }
  // The words of parlor_room/link_health.py for a session that is away. The longer one starts with the session's name, so
  // it is read first: a name can hold any word.
  if (state.status?.includes("did not come back")) return ["offline", state.status];
  if (state.status?.startsWith("Reconnecting")) return ["connecting", state.status];
  if (state.status?.includes("unavailable") || state.status?.startsWith("Session moved")) {
    return ["offline", `${label} is unreachable`];
  }
  // The words of parlor_room/remote/adapter.py for a chat whose computer is not connected. Without this line the last
  // line of the function would take it for a ready chat, and the dot in the top bar would stay green.
  if (state.status === "Remote host disconnected") return ["offline", state.status];
  // The words of the same file for a connected computer that gave no usable snapshot of the chat yet, or not any more.
  if (state.status === "Waiting for remote session") return ["connecting", state.status];
  if ((state.pendingCount ?? state.pending?.length) > 0) return ["approval", "Waiting for approval"];
  if (state.controls?.active || state.status === "Working" || state.status?.startsWith("The session is busy.")) {
    return ["working", "Working"];
  }
  if (state.canSend && state.status === "Connected") return ["ready", "Ready for a message"];
  return ["ready", state.status || "Connected"];
}

export function renderSessionStatus(state, label) {
  const [kind, text] = sessionStatus(state, label);
  // The same number of helper calls that the live line of steps shows, on the working fallback under the last bubble.
  // The count comes from the current snapshot, before the row's visibility and the scroll are set below.
  const helpers = kind === "working" ? helperCount(state) : 0;
  const words = helpers > 0 ? `${text} · ${helpers} helper ${helpers === 1 ? "call" : "calls"} running` : text;
  // The chip below a reply and the helper number follow the status and the connection. A change of one alone (a
  // heartbeat after a stall, a status without a new event) must re-run the rows, so the last fields are kept on the
  // function. The page tests run this function without the transcript.
  const visibility = [state.id, state.connection, state.status, state.pendingCount ?? state.pending?.length ?? 0,
    Boolean(state.controls?.active), Boolean(state.canSend)].join("|");
  if ((renderSessionStatus.seen !== undefined || (typeof displayedActivity !== "undefined" && displayedActivity?.state === state))
      && renderSessionStatus.seen !== visibility
      && typeof renderEvents === "function") renderEvents(state);
  renderSessionStatus.seen = visibility;
  setSessionStatus(kind, words, workSince(state), kind === "working" ? `${label} is working` : text);
}

// The header dot carries the state at a glance. The row under the last message says it in
// words, and shows only while the agent works or the connection is not live.
export function setSessionStatus(kind, text, startedAt = null, title = text) {
  const row = element("session-status");
  // Who reads the end stays there when the row comes or goes.
  const atEnd = conversationHistory.scrollHeight - conversationHistory.scrollTop - conversationHistory.clientHeight < 4;
  const statusText = element("session-status-text");
  const dot = element("status-dot");
  if (statusText.textContent !== text) statusText.textContent = text;
  if (row.dataset.state !== kind) row.dataset.state = kind;
  row.hidden = !["working", "approval", "offline", "connecting"].includes(kind);
  if (dot.dataset.state !== kind) dot.dataset.state = kind;
  if (dot.title !== title) dot.title = title;
  element("working-dots").hidden = kind !== "working";
  showWorkingTime(kind === "working" ? startedAt : null);
  showWork();
  if (atEnd) conversationHistory.scrollTop = conversationHistory.scrollHeight;
}

function saveMessageSelection(selection, next) {
  const endpoint = node => {
    if (node.nodeType !== Node.TEXT_NODE) return null;
    const copy = node.parentElement.closest(".body > .copy");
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

// The rows of `next` with a picture, a file or a waiting message that did not change are those of the page: a new one would
// load its picture again, would close the fold of its file, and would take the focus out of its editor.
function keepPictureRows(next, previous, rows) {
  const old = new Map([...events.querySelectorAll(":scope > .message[data-message-id]")].map(row => [row.dataset.messageId, row]));
  const before = new Map(previous.map(item => [item.id, item]));
  const same = new Set(rows.filter(item => (item.pictures?.length || item.file || item.change) && before.has(item.id)
    && sameTranscriptEvent(before.get(item.id), item)).map(item => String(item.id)));
  return next.map(row => {
    const kept = same.has(row.dataset.messageId) && old.get(row.dataset.messageId);
    if (!kept) return row;
    kept.dataset.currentTurn = row.dataset.currentTurn;
    return kept;
  });
}

// Call it before the list is built again. The result puts the first row in sight back to its height on the screen, because a
// message that did not arrive can come or go above it. When that row is gone, the next one that is still there counts.
function readingPlace() {
  const places = () => {
    const found = new Map();
    for (const node of events.querySelectorAll(".message, .activity:not([open]), .activity[open] .activity-item")) {
      // A closed line of steps stands for each of its steps: it can be cut in two, or become one again.
      const ids = node.classList.contains("activity")
        ? Array.from(node.querySelectorAll("[data-activity-id]"), step => step.dataset.activityId)
        : [node.dataset.messageId ?? node.dataset.activityId];
      for (const id of ids) if (id !== undefined) found.set(id, node);
    }
    return found;
  };
  const edge = conversationHistory.getBoundingClientRect().top;
  const seen = [...places()].map(([id, node]) => ({ id, box: node.getBoundingClientRect() })).filter(({ box }) => box.bottom > edge);
  return () => {
    const now = places();
    const kept = seen.find(({ id }) => now.has(id));
    if (!kept) return false;
    conversationHistory.scrollTop += now.get(kept.id).getBoundingClientRect().top - kept.box.top;
    return true;
  };
}

// The date lines between the days of the chat, as in a room (room-feed/feed.js shares dayOf, dayLabel and DateLine):
// the line before the first row of each day, whatever the row is — a message, a line of steps or a note. A row without
// a time belongs to the day of the row before it, and one day has one line. `nodes` are the drawn rows and `items` the
// rows they stand for; the walk is the one the rows make (rows.js eventRows): a message and its chip, or one line of
// steps. `from` is the item the first node stands for; the days above it stand under lines the list already shows.
function dayLineRows(nodes, items, from) {
  const paired = peerResults(items);
  const folded = new Set(paired.values());
  // The item each drawn row starts at.
  const starts = [];
  for (let index = 0; index < items.length;) {
    let start = index;
    if (!isStep(items[index])) index++;
    else {
      start = -1;
      for (; items[index] && isStep(items[index]); index++) {
        if (start === -1 && !folded.has(items[index])) start = index;
      }
      if (start === -1) continue;
    }
    starts.push(start);
  }
  // The days whose lines the list already shows above the rows it draws again.
  const seen = new Set();
  for (const start of starts) {
    if (start >= from) break;
    const day = dayOf(items[start].timestamp);
    if (day !== null) seen.add(day);
  }
  let next = starts.findIndex(start => start >= from);
  if (next === -1) return nodes;
  const lines = [];
  for (const node of nodes) {
    if (node.classList?.contains("message") || node.classList?.contains("activity")) {
      const item = items[starts[next]];
      const day = dayOf(item.timestamp);
      if (day !== null && !seen.has(day)) {
        seen.add(day);
        const host = document.createElement("div");
        render(html`<${DateLine} day=${day} label=${dayLabel(item.timestamp)} />`, host);
        lines.push(host.firstChild);
      }
      next++;
    }
    lines.push(node);
  }
  return lines;
}

export function renderEvents(state, resetScroll = false) {
  // The date lines between the days of the chat (dayLineRows below). The page tests run this function without the rest
  // of the module; the rows then stand without lines.
  const withLines = typeof dayLineRows === "function" ? dayLineRows : drawn => drawn;
  // `found` is a window of older messages around a search result (search/open.js). It is drawn in place of the live
  // list, and drawn again only when it changes itself: the live data goes on underneath and does not move it.
  const found = state.found;
  const drawnBefore = displayedActivity?.state === state ? displayedActivity : null;
  if (found && !resetScroll && drawnBefore?.found === found && drawnBefore.events === found.events
      && drawnBefore.earlier === found.earlier && drawnBefore.week === found.week
      && drawnBefore.loading === found.loadingEarlier) return;
  // Whatever ends a window leads to the live end.
  if (!found && drawnBefore?.found) resetScroll = true;
  // The one place that says which list is shown: the window, or the live one with what is on its way. Nothing works and
  // nothing waits in a window.
  const view = found ? { ...state, older: undefined, events: found.events, earlier: found.earlier, week: found.week, outbox: undefined,
    answered: undefined, controls: null, status: "", pending: [], openChips: state.openChips ??= new Set() } : state;
  // The entry that brought the text of a message sent in this page takes over its mark. A picture that the agent shows is a
  // bubble of the agent, though its entry comes from a tool. The address of a picture needs the session.
  const transcript = [...(view.older ?? []), ...view.events].map(item => {
    const shown = state.matchedEventIds?.has(item.id) ? { ...item, delivery: "delivered" } : item;
    if (item.kind === "picture") return { ...shown, session: state.id, role: "assistant" };
    return item.pictures?.length ? { ...shown, session: state.id } : shown;
  });
  // The page tests run this function without the change of a waiting message.
  const rows = found ? transcript
    : rowsInOrder(transcript, state, sendAgain, typeof changeWaiting === "function" ? changeWaiting : undefined);
  // eventRows finds a chip by its place among the confirmed rows, and a message that did not arrive can stand between them.
  // Without the outbox it counts every row. A row of the outbox starts and ends no turn (turnStarts), so the chips are the same.
  const drawing = rows.some(didNotArrive)
    ? { ...view, outbox: undefined, openChips: state.openChips ??= new Set() } : view;
  const sameView = drawnBefore !== null && drawnBefore.generation === state.generation && drawnBefore.found === found;
  const previous = sameView ? displayedActivity.rows : [];
  let append = !resetScroll && previous.length > 0 && previous.length <= rows.length
    && previous.every((item, index) => sameTranscriptEvent(item, rows[index]))
    && !hasPeerResultChanges(previous, rows.slice(previous.length));
  const nearBottom = conversationHistory.scrollHeight - conversationHistory.scrollTop - conversationHistory.clientHeight < 100;
  const previousScroll = conversationHistory.scrollTop;
  // The lines about answered requests. The page tests run this function without them.
  const placeAnswered = typeof holdAnswered === "function" ? holdAnswered(events) : null;
  const selection = globalThis.getSelection?.();
  const selecting = sameView && selection?.anchorNode && !selection.isCollapsed && events.contains(selection.anchorNode);
  const toEnd = resetScroll || (nearBottom && !selecting && !found);
  // New rows after a line of steps belong to that line, or end it. Only this line is built again.
  let from = previous.length;
  if (append && rows.length > from) while (from > 0 && isStep(previous[from - 1])) from--;
  // A chip of a row that stays can come, go or move with a new row, a late result or the status alone. The number of
  // helpers on the last line can change with the status alone. The whole list is then drawn again, as after a change
  // that is no append.
  const chips = shownChips(view, rows);
  const helpers = rows.length && isStep(rows.at(-1)) ? helperCount(view) : 0;
  const kept = all => JSON.stringify([...all].filter(([index]) => index < from));
  if (append && (kept(displayedActivity.chips) !== kept(chips)
      || (rows.length === previous.length && displayedActivity.helpers !== helpers))) append = false;
  const backToPlace = !append && sameView && !toEnd && [...previous, ...rows].some(didNotArrive) ? readingPlace() : null;
  const tail = append && from < previous.length && events.lastElementChild.classList.contains("activity") ? events.lastElementChild : null;
  // The message of a search result keeps its mark, and the focus, when its row is built again (search/open.js).
  const marked = sameView ? events.querySelector("[data-found]") : null;
  const markedFocus = Boolean(marked) && document.activeElement === marked;
  const activityStates = new Map();
  let focusedActivityId;
  let focusedChipId;
  let focusedFileId;
  let focusedWaiting;
  if (tail || (sameView && !append)) {
    for (const disclosure of tail ? [tail] : events.querySelectorAll("details.activity")) {
      const items = disclosure.querySelectorAll("[data-activity-id]");
      for (const item of items) activityStates.set(item.dataset.activityId, disclosure.open);
      if (document.activeElement === disclosure.firstElementChild) {
        focusedActivityId = items[0]?.dataset.activityId;
      }
    }
    if (!append && document.activeElement) {
      const waiting = document.activeElement.closest?.(".message[data-waiting]");
      if (waiting) {
        const { dataset: { action }, selectionStart, selectionEnd } = document.activeElement;
        focusedWaiting = { id: waiting.dataset.messageId, action, selectionStart, selectionEnd };
      }
      focusedFileId = document.activeElement.closest?.("details.file-box > summary")?.parentElement.dataset.file;
      for (const chip of events.querySelectorAll("details.turn-diff")) {
        if (document.activeElement === chip.firstElementChild) focusedChipId = chip.dataset.replyId;
      }
    }
  }
  if (!append) {
    // The page tests run this function without the playback module.
    delete events.dataset.times;
  }
  displayedActivity = { state, generation: state.generation, rows, chips, helpers,
    found, events: found?.events, earlier: found?.earlier, week: found?.week, loading: found?.loadingEarlier };
  if (append) {
    const added = rows.slice(previous.length);
    if (added.some(item => item.role === "user" && item.kind !== "peer")) {
      for (const row of events.querySelectorAll('.message[data-current-turn="true"]')) {
        row.dataset.currentTurn = "false";
      }
    }
    if (tail) {
      // The date line of the group of steps goes with the group when it is drawn again. An answered line can stand
      // between them; the line of a row before them is not the group's, and it stays.
      let above = tail.previousElementSibling;
      while (above?.classList?.contains("answered")) above = above.previousElementSibling;
      if (above?.classList?.contains("date-line")) above.remove();
      tail.remove();
    }
    events.append(...withLines(eventRows(rows, activityStates, from, drawing), rows, from));
  } else if (rows.length) {
    const drawn = withLines(eventRows(rows, activityStates, 0, drawing), rows, 0);
    const next = previous.some(item => item.pictures?.length || item.file || item.change)
      ? keepPictureRows(drawn, previous, rows) : drawn;
    // A regrouped tool or reconciled send can rebuild the list around a selected reply.
    // Keep the endpoints only when both messages and their markup are unchanged.
    const restore = selecting && saveMessageSelection(selection, next);
    // A row that stays and holds the focus never leaves the page: the others change around it. Else each part of a reply
    // would close the keyboard of a phone and break off a word of an input method in the editor.
    const held = next !== drawn && document.activeElement?.closest?.(".message");
    if (held && held.parentNode === events && next.includes(held)) {
      for (const row of [...events.children]) if (row !== held) row.remove();
      held.before(...next.slice(0, next.indexOf(held)));
      held.after(...next.slice(next.indexOf(held) + 1));
    } else events.replaceChildren(...next);
    if (restore) restore();
  } else {
    events.replaceChildren(textElement("p", "No conversation messages yet.", "empty"));
  }
  events.querySelector(".load-earlier")?.remove();
  events.querySelector(".newest")?.remove();
  events.querySelector(".week-end")?.remove();
  // The mark belongs to the pages that were loaded: a live list that started again (`older` is gone) has none.
  if (!view.earlier && view.week && (found || state.older)) {
    events.prepend(textElement("p", "Older messages are not shown.", "empty week-end"));
  }
  if (view.earlier) {
    const button = textElement("button", "Load earlier", "load-earlier");
    button.type = "button";
    button.disabled = Boolean((found ?? state).loadingEarlier);
    button.addEventListener("click", () => loadEarlier(state));
    events.prepend(button);
  }
  if (found) {
    const button = textElement("button", "Newest messages", "secondary newest");
    button.type = "button";
    button.addEventListener("click", () => {
      // Also a result that is still loading is not wanted any more.
      state.found = state.finding = undefined;
      renderEvents(state);
      renderSessionStatus(state, active.label);
      conversationHistory.focus({ preventScroll: true });
    });
    events.append(button);
    events.dataset.window = "true";
  } else if (events.dataset) delete events.dataset.window;
  placeAnswered?.(rows, view.answered, Boolean(view.earlier));
  // The page tests run this function without the working line.
  if (typeof showWork === "function") showWork();
  conversationHistory.scrollTop = toEnd ? conversationHistory.scrollHeight : previousScroll;
  backToPlace?.();
  if (focusedActivityId !== undefined) {
    for (const item of events.querySelectorAll("[data-activity-id]")) {
      if (item.dataset.activityId === focusedActivityId) {
        item.closest("details").firstElementChild.focus({ preventScroll: true });
        break;
      }
    }
  }
  if (marked) {
    const key = marked.dataset.messageId === undefined ? "activityId" : "messageId";
    for (const row of events.querySelectorAll("[data-message-id], [data-activity-id]")) {
      if (row.dataset[key] !== marked.dataset[key]) continue;
      row.setAttribute("data-found", "");
      row.tabIndex = -1;
      if (markedFocus) row.focus({ preventScroll: true });
      break;
    }
  }
  if (focusedWaiting) {
    const row = [...events.querySelectorAll(".message[data-waiting]")].find(item => item.dataset.messageId === focusedWaiting.id);
    if (!row?.contains(document.activeElement)) {
      // The same control, else the first one of the row. When the row or its actions are gone, the conversation has the focus.
      const { action, selectionStart, selectionEnd } = focusedWaiting;
      const control = row?.querySelector(`[data-action="${action}"]`) ?? row?.querySelector("[data-action]");
      (control ?? conversationHistory).focus({ preventScroll: true });
      if (control?.dataset.action === "text" && action === "text") control.setSelectionRange(selectionStart, selectionEnd);
    }
  }
  if (focusedFileId !== undefined) {
    for (const box of events.querySelectorAll("details.file-box")) {
      if (box.dataset.file === focusedFileId) {
        box.firstElementChild.focus({ preventScroll: true });
        break;
      }
    }
  }
  if (focusedChipId !== undefined) {
    for (const chip of events.querySelectorAll("details.turn-diff")) {
      if (chip.dataset.replyId === focusedChipId) {
        chip.firstElementChild.focus({ preventScroll: true });
        break;
      }
    }
  }
}

function sameTranscriptEvent(previous, current) {
  // Stream objects are recreated for each snapshot; all displayed fields but the file and the lists of pictures and changes are
  // primitives. The actions of a waiting message and its open editor stay the same objects while nothing about them changes,
  // and their keys come and go with them (outboxRows).
  const keys = Object.keys(previous);
  return keys.length === Object.keys(current).length
    && keys.every(key => Object.hasOwn(current, key) && (previous[key] === current[key]
      || ((key === "file" || key === "pictures" || key === "changes") && JSON.stringify(previous[key]) === JSON.stringify(current[key]))));
}

async function loadEarlier(state) {
  // The list that is shown, and that gets the page: the window, or the live one.
  const list = state.found ?? state;
  if (!active || list.loadingEarlier || !list.earlier) return;
  const id = active.id;
  const generation = state.generation;
  const before = list.earlier;
  const loading = {};
  list.loadingEarlier = loading;
  const current = () => list.loadingEarlier === loading && state.generation === generation
    && (state.found ?? state) === list && list.earlier === before;
  renderEvents(state);
  try {
    const params = new URLSearchParams({ session: id, generation, before });
    const page = await request(`/api/history?${params}`);
    if (!current()) return;
    const held = list === state ? [...(state.older ?? []), ...state.events] : list.events;
    const known = new Set(held.map(item => item.id));
    const added = page.events.filter(item => !known.has(item.id));
    if (list === state) state.older = [...added, ...(state.older ?? [])];
    else list.events = [...added, ...list.events];
    list.earlier = page.earlier;
    list.week = page.week === true;  // The history ends at the seven days and not at the start of the conversation.
    reconcileOutbox(state);
    list.loadingEarlier = undefined;
    if (active?.id === id) {
      const restore = typeof readingPlace === "function" ? readingPlace() : null;
      const height = conversationHistory.scrollHeight;
      const top = conversationHistory.scrollTop;
      renderEvents(state);
      renderSessionStatus(state, active.label);
      if (!restore?.()) conversationHistory.scrollTop = top + conversationHistory.scrollHeight - height;
    }
  } catch {
    if (current() && active?.id === id) setNotice("Could not load earlier messages. Try again.", true);
  } finally {
    if (list.loadingEarlier === loading) {
      list.loadingEarlier = undefined;
      if (active?.id === id) renderEvents(state);
    }
  }
}

export function initReplyActions() {
  const phone = window.matchMedia?.(PHONE) ?? { matches: false };
  keepPhonePlace(phone);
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
        event.target.closest("button, a, pre, textarea, .date-line") || !getSelection().isCollapsed) return;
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
    if (phone.matches && !event.target.closest("button, a, summary, textarea, .date-line") && getSelection().isCollapsed) {
      toggleActions(event.target.closest(".message"));
    }
  }, true);
}
