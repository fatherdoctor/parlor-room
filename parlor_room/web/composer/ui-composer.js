// The composer of a session and the footer around it: the draft, Send and Stop, delivery notices and recovered
// drafts. ComposerBox (box.js) draws the box; this file decides what it shows.
import { cardsCover, renderApprovals } from "../approvals/ui-approvals.js";
import { answered, request } from "../core/api.js";
import {
  activityStatus, answerUpcalls, composer, conversationHistory, element, events, followSessions, message, notice, setNotice,
  textElement, upcalls,
} from "../core/legacy-dom.js";
import { statusWords, waitWords } from "../core/status-words.js";
import { followPictures } from "../lib/pictures.js";
import { renderContextChips } from "../menu/session-details.js";
import { renderEvents, renderSessionStatus } from "../messages/ui-messages.js";
import {
  CHANGE_DOUBT, NOT_SEEN, NOT_SEEN_BACK, PICTURE_ASIDE, QUEUED, UNREAD_BACK, UNREAD_FILE, UNREAD_FILES_GONE, UNREAD_PICTURES,
  addToOutbox, askFor, attached, canChange, doubtChange, draftAttachments, drawAgentBox, editReference, lostLine,
  NOT_REPEATED, WRITE_OFF, namedRefusal, picturesLost, reconcileOutbox, refusedSend, saveOutbox, sendOnceMore, settle,
} from "../messages/ui-outbox.js";
import { html, render } from "../vendor/preact-htm.js";
import { ComposerBox } from "./box.js";
import {
  SEND_ANSWER_MS, addChosen, offersAdd, putAttached, signInEnded, waitingPictures,
} from "./ui-composer-parts.js";

// The selected entry and the per-session states, read from the store. sessions/ui-sessions.js owns and writes them.
let active;
let states;
let chatSelection = 0;
followSessions((entry, chats) => {
  if (active?.id !== entry?.id) chatSelection++;
  active = entry;
  states = chats;
  // With no agent there is no box: the empty view stands alone. A page test can run without the element.
  if (composer) composer.hidden = !active;
});
// A call into the module above this one (see core/legacy-dom.js). The name is bound through a pattern because the
// function has one plain declaration, in the module that owns it.
const { accessRequired } = upcalls("accessRequired");
// approvals/ui-approvals.js is below this module and redraws the footer after a decision.
// messages/ui-messages.js draws the line of a message that did not arrive, and the actions of one that waits in the queue.
answerUpcalls({ changeWaiting, renderFooter, sendAgain });

// What the Stop button shows. renderTurnControls writes it and drawBox hands it to the box; it is not the element.
const stopButton = { hidden: true, disabled: false };

export let displayedRecovery;

// When a generation changes, a shared entry lets the draft follow the same conversation.
// If the draft is still stale, the first press of Send keeps it and the next press sends it.
export const STALE_DRAFT = "The session changed after you typed this. Check the conversation, then press Send to keep the draft.";
export const STALE_DRAFT_KEPT = "Draft kept for the conversation shown now. Press Send again to send it.";

export function sendBlockReason(session, state, draft = "") {
  if (!session || !state) return "Choose an agent.";
  // Before `send`: an agent that is away has none either, and only a snapshot says which of the two it is.
  if (state.connection !== "connected") {
    if (state.connection === "connecting") return "Connecting…";
    if (state.connection === "stalled") return "No recent updates. Waiting for connection…";
    if (state.connection === "limited") return "Too many windows are open. Close one to reconnect.";
    return "Connection lost. Reconnecting…";
  }
  if (session.provider === "gemini" && state.status?.startsWith("Gemini waits")) return state.status;
  if (!session.send) {
    return state.status && state.status !== "Connected" ? statusWords(state.status, session) : "View-only agent.";
  }
  const hasDraft = Boolean(draft.trim() || state.draftPictures?.length || state.draftFile);
  if (hasDraft && state.generation && state.draftGeneration !== state.generation) return STALE_DRAFT;
  // While a session takes one message at a time, the next one waits in the conversation (emptyOutbox).
  // A draft of another conversation does not wait while none is shown.
  if (!state.canSend && (state.delivery !== "pending"
    || (hasDraft && !state.generation && state.draftGeneration !== state.generation))) {
    if (state.status && state.status !== "Connected") return statusWords(state.status, session);
    return !state.lastGeneration ? "Send from the terminal." : "Cannot send right now.";
  }
  // The question never goes alone after a file that was refused, unless the person says so.
  if (state.fileRefusal) return "The file was not added.";
  if (!hasDraft) {
    return "Type a message to send.";
  }
  if (state.draftFile) {
    if (!state.files) return "This session takes no files now.";
    if (state.draftFile.reading) return "Reading the file…";
    if (!draft.trim()) return "Type a question about the file.";
    // The server counts characters, not UTF-16 units, and a tab as four spaces (parlor_room/files.py, messages.py).
    if ([...draft.replaceAll("\t", "    ")].length > 4800) return "With a file the question can have 4,800 characters.";
  }
  if (state.draftPictures?.length && !state.pictures) return "This session takes no pictures now.";
  if (state.draftPictures?.some(picture => !picture.file)) return "Preparing the picture…";
  return "";
}

export function hasPermissionPrompt(state) {
  return (state.pendingCount ?? state.pending?.length ?? 0) > 0
    || /^Claude has a (?:question|plan) open\./.test(state.status ?? "")
    || ["A question is open in the terminal.", "Respond to the dialog in the terminal."].includes(state.status);
}

// One console line each time the reason changes, so a report of a stuck Send names its cause.
function logBlockReason(session, state, reason) {
  if (!state || state.loggedReason === reason) return;
  state.loggedReason = reason;
  console.info(reason ? `Parlor Room: Send blocked for ${session.id}: ${reason}` :
    `Parlor Room: Send ready for ${session.id}`);
}

// The phone never shows a button's title: a reason that stops a draft is written under the conversation.
function visibleBlockReason(session, state, reason) {
  if (!reason || !session?.send || !(message.value.trim() || state?.draftPictures?.length || state?.draftFile)) return "";
  // The box of the picture or the file shows these itself.
  return ["Preparing the picture…", "Reading the file…", "The file was not added."].includes(reason) ? "" : reason;
}

export function syncComposer() {
  const state = active && states.get(active.id);
  const canSubmit = active?.send && (state.canSend || state.delivery === "pending") && state.connection === "connected";
  const reason = sendBlockReason(active, state, message.value);
  if (active) logBlockReason(active, state, reason);
  // The words of parlor_room/link_health.py for an agent that is away. Its row has no `send` until it is back, also when
  // it takes messages, so it is not called view-only.
  const away = !active?.send && /^Reconnecting|did not come back/.test(state?.status ?? "");
  drawBox({
    text: message.value,
    draftSaved: state?.draftSaved,
    // Only a missing, view-only or away agent locks the field. A field locked while connecting drops
    // focus, closes the phone keyboard and resets spell check; Send carries the block instead.
    disabled: !active?.send,
    reason,
    multiline: active?.multiline !== false,
    placeholder: !active ? "Choose an agent" :
      state.connection !== "connected" || away ? "Waiting for connection…" :
      !active.send ? "View-only agent" :
      canSubmit ? `Message ${active.label}` :
      !state.lastGeneration ? "Send from the terminal" : "Draft a message…",
  });
}

// The first draw takes over the form of index.html, so the elements that core/legacy-dom.js looked up stay the ones in
// the page. For Preact the form is the one child of this stand-in for its parent. So only the first draw reads the page,
// and each later one compares with the draw before. Preact's `replaceNode` would read the page at each draw: a new element
// then takes the first one of its tag that is there, and a canvas loses its size. The draw is done when this returns, so
// a caller can focus the field next. An unchanged attribute of the field is never written: a phone keyboard can restart
// its input session on such a write.
const boxRoot = {
  nodeType: 1, firstChild: composer, childNodes: [composer],
  insertBefore: (node, before) => composer.parentNode.insertBefore(node, before),
  appendChild: node => composer.parentNode.appendChild(node),
  removeChild: node => composer.parentNode.removeChild(node),
};

function drawBox(controls) {
  const stop = active && !stopButton.hidden ? { disabled: stopButton.disabled } : null;
  render(html`<${ComposerBox} viewId=${active?.id ?? ""} kind="session" onSubmit=${sendMessage} controls=${{
    ...controls, stop, onStop: stopTurn, onInput: editDraft, onRefusedLine: refuseLine, pictures: waitingPictures(),
  }} />`, boxRoot);
  // The first draw takes over the form and drops an attribute that the box does not know, so it is set again here.
  composer.hidden = !active;
}

function renderActivity(state) {
  const reason = visibleBlockReason(active, state, sendBlockReason(active, state, message.value));
  const text = reason && (notice.hidden || notice.textContent !== reason) ? reason : "";
  if (activityStatus.textContent !== text) activityStatus.textContent = text;
  activityStatus.hidden = !text;
}

function renderTurnControls(state) {
  judgeStop(state);
  const token = state.controls?.stop;
  const last = Array.isArray(state.answered) && state.answered.at(-1);
  const waiting = state.connection === "connected" && !state.pending?.length && !state.pendingCount && !state.resolved?.size
    && (state.status === "A question is open in the terminal." || /^Claude has a (?:question|plan) open\./.test(state.status));
  // A closed row can outlive its turn. Require a live observation of the same request under the same Stop.
  if (state.connection === "connected" && last?.word === "expired" && last.id && state.expiry?.id !== last.id) {
    const previous = state.previousPermission;
    const same = previous?.id === last.id
      && previous.generation === state.generation && previous.turn === token;
    state.expiry = { id: last.id, turn: token, generation: state.generation, closed: !waiting || !same };
  }
  const expiry = state.expiry;
  if (expiry && (!waiting || expiry.id !== last?.id || last.word !== "expired"
    || expiry.turn !== token || expiry.generation !== state.generation)) expiry.closed = true;
  state.retry = waiting && active.provider === "claude" && active.send && active.approvals && state.generation
    && typeof token === "string" && token && expiry && !expiry.closed && !state.controlPending && state.stopPress?.token !== token
    && !state.deciding?.size && !message.value.trim() && !state.draftPictures?.length && !state.draftFile ? expiry : null;
  stopButton.hidden = typeof token !== "string";
  // One press for each token.
  stopButton.disabled = state.connection !== "connected" || Boolean(state.controlPending)
    || state.stopPress?.token === token;
}

// A turn that still has its token this long after the server took the stop did not stop.
const STOP_WAIT_MS = 8000;

// Whether the last snapshot shows that the turn of `token` is over. A snapshot of a slow or lost provider has no
// controls and cannot send: that says nothing about the turn.
function turnIsOver({ controls, canSend, status }, token) {
  if (typeof controls?.stop === "string") return controls.stop !== token;
  return controls ? !controls.active : Boolean(canSend) && status !== "Working";
}

// The word on a stop that the server took comes from the stream alone, so a stream that is not connected gives none.
// `state.stopPress` is the last press: its token, `given` once the server took it, and the line of a failed one.
function judgeStop(state) {
  const press = state.stopPress;
  if (press?.refusal && state.feedback === press.refusal && state.connection === "connected"
    && turnIsOver(state, press.token)) {
    state.feedback = { text: "The turn ended.", error: true };
  }
  if (!press || (!press.given && !(press.retry && state.controlPending))) return;
  if (press.given) press.timer ??= setTimeout(() => {
    press.late = true;
    if (active && states.get(active.id) === state) renderFooter();
  }, STOP_WAIT_MS);
  if (press.retry) {
    const receipt = Array.isArray(state.answered) && state.answered.at(-1);
    press.changed ||= chatSelection !== press.selection || state.generation !== press.retry.generation
      || !active.send || !active.approvals || active.provider !== "claude" || state.connection !== "connected"
      || receipt?.id !== press.retry.id || receipt.word !== "expired"
      || (state.controls?.stop && state.controls.stop !== press.token)
      || state.pending?.length || state.pendingCount || state.resolved?.size;
    if (!press.given) return;
    const ready = state.phase === "idle" && !state.controls?.stop && state.canSend && !state.controls?.active
      && !hasPermissionPrompt(state) && state.status === "Connected";
    if (!press.changed && !press.late && !ready) return;
    clearTimeout(press.timer);
    press.given = false;
    if (press.changed || press.late || state.answerPending || state.emptying || state.outbox?.some(copy => copy.stage === "queued")) {
      state.feedback = { text: "Could not confirm the stop. Nothing was sent.", error: true };
      return;
    }
    state.feedback = null;
    const text = "Nobody answered your last question in time. Please ask it again.";
    addToOutbox(state, text, state.generation).retry = true;
    renderEvents(state);
    return;
  }
  if (state.connection !== "connected") return;
  if (turnIsOver(state, press.token)) {
    clearTimeout(press.timer);
    press.given = false;
    // After "It still works." the end of the turn is not the work of the stop: the line only goes.
    if (!press.failed) state.feedback = { text: "Stopped.", error: false };
    else if (state.feedback === press.failed) state.feedback = null;
  } else if (press.late && !press.failed && state.controls?.stop === press.token) {
    state.feedback = press.failed = { text: "Could not stop. It still works.", error: true };
  }
}

async function stopTurn(retry = null, confirmed = null) {
  const session = active;
  if (!session) return;
  const state = states.get(session.id);
  const token = state.controls?.stop;
  if (typeof token !== "string" || state.connection !== "connected" || state.controlPending
    || state.stopPress?.token === token) return;
  const ending = session.provider === "gemini" && token.startsWith("?");
  if (confirmed && (confirmed !== token || !ending)) return;
  if (ending && !confirmed) {
    state.confirmEnd ??= { turn: token };
    return renderFooter();
  }
  if (retry && (state.retry !== retry || retry.closed || retry.turn !== token)) return;
  if (retry) retry.closed = true;
  const press = state.stopPress = { token, retry, selection: retry ? chatSelection : null };
  state.controlPending = true;
  state.feedback = { text: "Stopping…", error: false };
  renderFooter();
  try {
    const field = "token";
    const result = request("/api/control", { session: session.id, action: "stop", generation: state.generation,
      [field]: ending ? "!" + token.slice(1) : token });
    const answer = await (retry ? answered(result, STOP_WAIT_MS) : result);
    if ((retry || ending) && answer?.ok !== true) throw new Error("Stop was not confirmed");
    if (ending) state.feedback = { text: "Stopped.", error: false };
    else press.given = true;
  } catch (error) {
    if (error.status === 401) return accessRequired();
    const refused = error.status >= 400 && error.status < 500;
    const text = retry ? "Could not stop. Nothing was sent."
      : error.status === 409 && error.error === "write_off" ? WRITE_OFF
      : error.status === 422 && typeof error.error === "string" ? error.error
      : refused ? "The stop was not taken." : "Could not stop: no answer. Look at the session.";
    state.feedback = { text, error: true };
    if (text === "The stop was not taken.") press.refusal = state.feedback;
  } finally {
    state.controlPending = false;
    if (active?.id === session.id) renderFooter();
  }
}

export function renderFooter() {
  if (!active) return;
  const state = states.get(active.id);
  takeUnreadBack(state);
  showDraftRecovery(state);
  // The strip over the message box for a draft that stands in the terminal of the agent (messages/ui-outbox.js).
  drawAgentBox(active, state, renderFooter);
  renderSessionStatus(state, active.label);
  renderApprovals(active, state);
  renderTurnControls(state);
  renderContextChips(element("composer-context"), active, state);
  // Hides the actions of a reply that is still being written.
  events.dataset.working = String(Boolean(state.controls?.active || state.status === "Working"));
  if (state.feedback?.blocked && !sendBlockReason(active, state, message.value)) {
    state.feedback = null;
  }
  // A snapshot from just before a confirmed decision still says that the question is open. The person answered that one.
  // `resolved` holds only such questions: a snapshot without the question takes its ID out (core/stream.js).
  const answeredHere = !state.pending?.length && state.resolved?.size > 0;
  // The terminal can report a dialog independently of the permission cards.
  const menuOpen = /^Claude has a (?:question|plan) open\./.test(state.status ?? "");
  // From a menu on, also one that only an answer named, until a snapshot without one can send (mayTakeNext).
  state.menuWait = menuOpen || Boolean(state.menuWait && (!state.canSend || state.answerPending));
  const menuKind = state.status?.startsWith("Claude has a plan open.") ? "plan" : "question";
  const unknown = active.provider === "gemini" && state.status?.startsWith("Gemini waits");
  const separateWait = unknown || state.status === "Respond to the dialog in the terminal." || menuOpen
    || state.pendingCount > (state.pending?.length ?? 0) + (state.resolved?.size ?? 0);
  const inTerminal = state.connection === "connected" && (separateWait
    || (hasPermissionPrompt(state) && !answeredHere && !cardsCover(active, state)));
  // The line of such a wait. Without one of the two statuses it is an entry of `pending` that has no card.
  const waitLine = stop => unknown ? state.status : menuOpen
    ? `Claude has a ${menuKind} open. Your message goes when it is answered.${stop ? " Stop says no and ends the turn." : ""}`
    : ["A question is open in the terminal.", "Respond to the dialog in the terminal."].includes(state.status)
      ? statusWords(state.status, active, stop) : waitWords(active, stop);
  const decision = state.feedback?.decision;
  // The line about one question must not stand beside the card of another one.
  if (decision && state.pending?.some(item => !decision.known.includes(String(item.id)))) state.feedback = null;
  if (!inTerminal) {
    if (state.feedback) state.feedback.beforeQuestion = true;
  } else if (state.feedback) {
    // No older line hides such a question. The reason of a stale draft then stands in the line of renderActivity.
    // The words after a press of Stop stay while its turn does.
    const { beforeQuestion, text } = state.feedback;
    const stopPressed = typeof state.controls?.stop === "string" && state.stopPress?.token === state.controls.stop;
    if ((beforeQuestion && !stopPressed) || text === STALE_DRAFT || (decision && decision.list !== state.pending)) {
      state.feedback = null;
    }
  }
  const receipts = [];
  for (const [id, check] of state.receiptChecks ?? []) {
    const line = Array.isArray(state.answered) && state.answered.find(item => item?.id === id);
    if (state.connection === "connected" && line && line.word !== "unsure") state.receiptChecks.delete(id);
    else if (!receipts.includes(check.text)) receipts.push(check.text);
  }
  if (!unknown || state.confirmEnd?.turn !== state.controls?.stop || !inTerminal) state.confirmEnd = null;
  const retry = state.retry;
  const offer = state.confirmEnd || retry;
  if (offer) {
    if (!offer.button?.isConnected || offer.receipts !== receipts.join(" ")) {
      offer.receipts = receipts.join(" ");
      setNotice(retry ? "Claude still waits. " : "Stop ends this Gemini session. Unsaved work may be lost.");
      for (const label of retry ? ["Ask again"] : ["End session", "Cancel"]) {
        const button = offer.button = textElement("button", label);
        button.type = "button";
        button.onclick = () => {
          if (!button.isConnected || states.get(active?.id) !== state) return;
          state.confirmEnd = null;
          if (label === "Cancel") renderFooter();
          else void stopTurn(retry, retry ? null : offer.turn);
        };
        notice.append(button);
      }
      if (receipts.length) notice.append(" ", offer.receipts);
    }
  } else if (state.feedback) {
    const { text, error } = state.feedback;
    // The word on one question must not hide another one that has no card. The error lines name the terminal themselves.
    const others = state.pending?.filter(item => String(item.id) !== decision?.id) ?? [];
    // Nor does any other line that stays, such as the word on a stop. Only "Stopping…" stands alone: its verdict comes.
    // The line about a saved draft names the terminal too, but not the question. The reason of a blocked Send can be
    // the line of the wait itself.
    const anotherWaits = inTerminal && (decision
      ? !error && (separateWait || decision.passed || (others.length > 0 && !cardsCover(active, { pending: others })))
      : text !== "Stopping…" && text !== waitLine() && (text === PICTURE_ASIDE || !text.includes("in the terminal")));
    setNotice([anotherWaits ? `${text} ${waitLine()}` : text, ...receipts].join(" "), error || receipts.length > 0);
  } else if (inTerminal) {
    // A question of a terminal session with a Stop to offer: one Escape says no to it (docs/designs/stop-a-turn.md,
    // section 4). Stop never says yes. One press uses up its token.
    const token = state.controls?.stop;
    const canStop = typeof token === "string" && state.stopPress?.token !== token;
    const blank = !message.value.trim() && !state.draftPictures?.length && !state.draftFile;
    setNotice([waitLine(canStop && (menuOpen || blank)), ...receipts].join(" "), receipts.length > 0);
  } else {
    setNotice(receipts.join(" "), receipts.length > 0);
  }
  renderActivity(state);
  syncComposer();
  // Messages that waited for a snapshot.
  if (state.outbox?.some(copy => copy.stage === "queued")) void emptyOutbox(active, state);
  if (state.outbox?.some(copy => copy.leftAt)) recoverDeparted(active, state);
}

export function showDraftRecovery(state) {
  const drafts = state?.recoveredDrafts;
  if (drafts === displayedRecovery) return;
  displayedRecovery = drafts;
  const recovery = element("draft-recovery");
  element("recovered-drafts").replaceChildren(...(drafts ?? []).map(text => textElement("li", text)));
  recovery.hidden = !drafts?.length;
  recovery.open = false;
}

// The operator saw the conversation the page shows now and pressed Send: the draft belongs to it. The server
// still checks the generation, so a draft can never reach a conversation the page has not shown.
function keepStaleDraft(state) {
  state.draftGeneration = state.generation;
  state.feedback = { text: STALE_DRAFT_KEPT, error: false };
  renderFooter();
}

function sendMessage() {
  const session = active;
  const state = session && states.get(session.id);
  const reason = sendBlockReason(session, state, message.value);
  if (reason === STALE_DRAFT && state.generation) return keepStaleDraft(state);
  if (reason) {
    if (state) {
      state.feedback = {
        text: reason,
        error: !state.canSend || state.connection !== "connected",
        blocked: true,
      };
      renderFooter();
      if (!message.disabled && !message.value.trim()) message.focus({ preventScroll: true });
    } else if (typeof setNotice === "function") {
      setNotice(reason, false);
    }
    return;
  }
  addToOutbox(state, message.value, state.draftGeneration, state.draftPictures, null, state.draftFile);
  state.draftPictures = [];
  state.draftFile = null;
  state.pictureNote = "";
  state.feedback = null;
  state.draft = message.value = "";
  state.draftGeneration = null;
  message.focus({ preventScroll: true });
  showOwnMessage(state);
  void emptyOutbox(session, state);
}

// The person's own message is always in sight at the moment it is sent.
function showOwnMessage(state) {
  // A window of older messages goes, and so does one that is still loading.
  state.found = state.finding = undefined;
  renderEvents(state);
  conversationHistory.scrollTop = conversationHistory.scrollHeight;
  renderFooter();
}

// Some sessions take no message before the last one is confirmed. What the stream brings after
// an open answer says so: a snapshot, or a heartbeat when nothing changed.
function mayTakeNext(state) {
  if (state.answerPending || /^(?:Gemini waits|Claude has a (?:question|plan) open\.)/.test(state.status ?? "")) return false;
  // After a menu a snapshot that cannot send says nothing of its end: the terminal is scrolled, slow or away.
  return state.canSend || (!state.menuWait && state.delivery !== "pending");
}

// Sends the waiting messages one after the other, so that they keep their order. Nothing is ever sent again by itself.
async function emptyOutbox(session, state) {
  if (state.emptying) return;
  state.emptying = true;
  try {
    for (let copy; mayTakeNext(state) && (copy = state.outbox?.find(item => item.stage === "queued"));) {
      await put(session, state, copy);
      if (states.get(session.id) !== state) return;
      saveOutbox(state);
      if (active?.id === session.id) {
        renderEvents(state);
        renderFooter();
      }
    }
  } finally {
    state.emptying = false;
  }
}

async function put(session, state, copy) {
  if (copy.pictures?.length || copy.file) {
    await putAttached(session, state, copy);
    // The row is drawn and saved after this (emptyOutbox).
    copy.line = namedRefusal(copy.line, session.label);
    return;
  }
  if (globalThis.navigator?.onLine === false) return settle(copy, "unsent");
  askFor(state, copy);
  try {
    const answer = await answered(request("/api/send", { session: session.id, text: copy.text, generation: copy.generation, id: copy.mark }), SEND_ANSWER_MS);
    // A sign-out can have dropped this state. Its texts must not come back into the tab's storage (reconcileOutbox saves).
    if (states.get(session.id) !== state) return;
    settle(copy, answer?.delivery === "confirmed" ? "delivered" : "sent", answer?.queued === true ? QUEUED : "");
    copy.edit = answer?.delivery === "confirmed" && answer.queued === true ? editReference(answer.edit) : null;
    state.answerPending = answer?.delivery === "pending" && state.deliveryId !== copy.mark;
    // A snapshot can have brought the message while the request ran, so the row goes now, as in putAttached: an entry
    // that arrived during the request is matched after the answer, and not at the next snapshot.
    reconcileOutbox(state);
  } catch (error) {
    // The server refuses a message before anything is typed. After every other failure nobody knows.
    const refused = error.status >= 400 && error.status < 500;
    const reason = error.status === 422 ? namedRefusal(error.message, session.label) : refusedSend(error);
    if (!copy.retry && error.status === 422 && /^Claude has a (?:question|plan) open\./.test(reason)) {
      if (states.get(session.id) !== state) return;
      settle(copy, "sent", "", "queued");
      // Only a snapshot changes the status. A menu that closed before the next one leaves no word of its end, so a
      // status written here could hold the message for good. The next heartbeat lets it try again.
      state.answerPending = state.menuWait = true;
      return;
    }
    if (error.status === 422 && /[\n\t]/.test(copy.text) && backToBox(session, state, copy, reason)) return;
    settle(copy, refused ? "unsent" : "unsure", reason, refused ? "answered" : "asked");
    if (error.status === 401 && states.get(session.id) === state) signInEnded(state);
  }
}

// A text with a line break or a tab that the server refused with a sentence: nothing of it was typed, and the person
// may want it as one line. It goes back into the box with that sentence, and its row goes.
// A box that already holds a new draft, a waiting file or pictures keeps them, and the message then stays a row that
// was not sent. The text keeps the generation it was sent with: a session that changed since asks the person again.
function backToBox(session, state, copy, sentence, attachments) {
  const shown = active?.id === session.id;
  if ((shown ? message.value : state.draft ?? "").trim()) return false;
  if (state.draftFile || state.draftPictures?.length) return false;
  if (attachments) Object.assign(state, attachments, { pictureNote: "" });
  // The generation goes first: the text then saves with the conversation it was sent to, not the one before.
  state.draftGeneration = copy.generation ?? state.generation ?? state.lastGeneration;
  state.draft = copy.text;
  if (shown) message.value = copy.text;
  state.feedback = sentence ? { text: sentence, error: true } : null;
  // A snapshot can still confirm the first submission while its attachments are being edited.
  if (!(copy.delivery === "unsure" && attachments)) state.outbox = state.outbox.filter(item => item !== copy);
  return true;
}

// A message that left the agent's queue unread: nobody has read it, so unreadReturns put its text back into the
// draft, before the draft that was there. The box shows it, ready to change, and the line says that the files of a
// message with pictures are gone. A message of pictures alone has no text to bring back, and its line says so.
function takeUnreadBack(state) {
  const back = state?.unreadBack;
  if (!back?.length) return;
  state.unreadBack = [];
  const text = back.some(copy => copy.text.trim());
  const files = back.some(copy => copy.pictures?.length);
  const file = back.some(copy => copy.file);
  message.value = state.draft ?? "";
  state.feedback = { text: !text ? UNREAD_PICTURES
    : [UNREAD_BACK, files && UNREAD_FILES_GONE, file && UNREAD_FILE].filter(Boolean).join(" "), error: false };
  message.focus({ preventScroll: true });
}

function sendAgain(state, copy, action = "send") {
  if (states.get(active?.id) !== state || !state.outbox?.includes(copy)
    || !["unsent", "unsure"].includes(copy.delivery) || copy.line === NOT_REPEATED) return;
  if (action === "edit") {
    if (message.value || state.draftFile || state.draftPictures?.length || state.fileRefusal) {
      return "Send or clear your draft first.";
    }
    const items = attached(copy);
    if (items.some(item => !item.file)) {
      if (items.some(item => item.file || item.id) || !copy.text.trim() || copy.delivery === "unsure") {
        return `To edit this message, start a new draft and add the ${copy.file ? "file" : "pictures"} again.`;
      }
      backToBox(active, state, copy, `${lostLine(copy)} Add it again.`);
    } else {
      const attachments = items.length ? draftAttachments(copy) : undefined;
      const warning = attachments && copy.delivery === "unsure" ? `${NOT_SEEN}. Check the conversation before sending again.` : "";
      backToBox(active, state, copy, warning, attachments);
    }
  } else if (action === "remove") {
    state.outbox = state.outbox.filter(item => item !== copy);
  } else {
    if (picturesLost(copy)) return copy.line;
    const reason = sendBlockReason(active, { ...state, draftGeneration: state.generation, draftPictures: [],
      draftFile: null, fileRefusal: null }, copy.text.trim() ? copy.text : "Pictures")
      || (copy.pictures?.length && !state.pictures ? "This session takes no pictures now." : "")
      || (copy.file && !state.files ? "This session takes no files now." : "");
    if (reason) return reason;
    const status = state.submissions?.find(row => row?.id === copy.mark);
    if (copy.repeats && copy.delivery === "unsure" && status && (status.picture_ids ?? status.file_ids)?.length !== attached(copy).length) {
      return "Waiting for the state of this submission.";
    }
    sendOnceMore(state, copy, state.generation);
    showOwnMessage(state);
    return void emptyOutbox(active, state);
  }
  saveOutbox(state);
  renderEvents(state);
  renderFooter();
}

// --- A message that waits in the queue of Codex ---

const drawChat = state => {
  if (!active || states.get(active.id) !== state) return;
  renderEvents(state);
  renderFooter();
};

// What the refusal of a change means. After no answer, or one of a server that failed, the change can have been made.
function refusedChange(action, error, label) {
  if (!(error.status >= 400 && error.status < 500)) return { doubt: CHANGE_DOUBT[action] };
  if (error.error === "gone") return { doubt: NOT_SEEN, left: true };
  const fixed = error.error === "not_editable";
  const why = fixed ? "It can no longer be changed here." : error.error === "write_off" ? WRITE_OFF
    : error.status === 422 ? namedRefusal(error.message, label) : "Try again.";
  return { fixed, line: `${action === "edit" ? "Not changed." : "Not removed."} ${why}` };
}

// A press on a waiting row. `edit` and `generation` are those that the row was drawn with. "open" and "cancel" are about the
// editor alone; "edit" and "remove" ask the server once, and the row is locked until the answer. The turn that runs is
// not touched.
async function changeWaiting(state, copy, { edit, generation }, action, text = "") {
  const session = active;
  if (!session || states.get(session.id) !== state || !state.outbox?.includes(copy) || copy.edit !== edit
    || state.generation !== generation || copy.change || !canChange(state, copy)) return;
  if (action === "open") {
    copy.editor = { text: copy.text };
    copy.line = QUEUED;
    drawChat(state);
    const field = events.querySelector(`[data-message-id="${copy.id}"] textarea`);
    field?.focus();
    field?.setSelectionRange(field.value.length, field.value.length);
    return;
  }
  if (action === "cancel" || (action === "edit" && text === copy.text)) {
    copy.editor = null;
    copy.line = QUEUED;
    return drawChat(state);
  }
  if (action === "edit" && !text.trim()) return;
  if (state.connection !== "connected" || globalThis.navigator?.onLine === false) {
    copy.line = `${action === "edit" ? "Not changed." : "Not removed."} Waiting for connection…`;
    return drawChat(state);
  }
  Object.assign(copy, { change: action, tried: action === "edit" ? text : null, line: QUEUED });
  // Before the request, so that a reload knows that a change was asked for.
  saveOutbox(state);
  drawChat(state);
  const selection = chatSelection;
  let refusal = null;
  try {
    const answer = await answered(request("/api/control", { session: session.id, action, edit, generation,
      ...(action === "edit" ? { text } : {}) }), SEND_ANSWER_MS);
    if (answer?.result !== { edit: "edited", remove: "removed" }[action]) refusal = { doubt: CHANGE_DOUBT[action] };
  } catch (error) {
    if (states.get(session.id) !== state) return;
    if (error.status === 401) return signInEnded(state);
    refusal = refusedChange(action, error, session.label);
  }
  if (states.get(session.id) !== state) return;
  if (selection !== chatSelection || !state.outbox?.includes(copy) || state.generation !== generation) {
    // The reply belongs to an earlier view. A copy that is still held must not stay locked.
    doubtChange(copy, CHANGE_DOUBT[action]);
    saveOutbox(state);
    return drawChat(state);
  }
  copy.change = null;
  if (!refusal) {
    if (action === "remove") state.outbox = state.outbox.filter(item => item !== copy);
    else Object.assign(copy, { text, tried: null, editor: null });
  } else if (refusal.doubt) {
    doubtChange(copy, refusal.doubt);
    if (refusal.left) Object.assign(copy, { tried: null, leftAt: Date.now() });
  } else {
    // Nothing was changed. The editor keeps what was typed, unless no change is possible any more.
    Object.assign(copy, { line: refusal.line, tried: null }, refusal.fixed ? { edit: null, editor: null } : {});
  }
  // A snapshot can have brought the message while the request ran.
  reconcileOutbox(state);
  saveOutbox(state);
  drawChat(state);
}

// The return of a waiting text to the box of its chat is adapted from `returnMessage`.
// Source: https://github.com/fatherdoctor/ha_codex, codex-cli-worker/web/assets/chat-shell.js
// Revision: c2d381147c03
// License: MIT, its full text is in NOTICE.
// Copyright (c) 2026 Yoav Mor
// Copyright (c) 2026 The Backshop
// Changed: the transcript gets the first chance to show the message, and the text goes only into an empty box (backToBox).
// Beside an open draft the row stays, and its menu offers the text.

// This long after the server said that the message left the queue, a snapshot of a connected stream has shown its entry.
const LEFT_WAIT_MS = 5000;

function recoverDeparted(session, state) {
  clearTimeout(state.leftTimer);
  // The next snapshot can hold the entry, and it draws the footer again.
  if (state.connection !== "connected") return;
  const left = state.outbox.filter(copy => copy.leftAt);
  const wait = Math.min(...left.map(copy => copy.leftAt)) + LEFT_WAIT_MS - Date.now();
  if (wait > 0) {
    state.leftTimer = setTimeout(() => drawChat(state), Math.min(wait, LEFT_WAIT_MS));
    return;
  }
  for (const copy of left.filter(item => item.leftAt + LEFT_WAIT_MS <= Date.now())) {
    copy.leftAt = null;
    backToBox(session, state, copy, NOT_SEEN_BACK);
  }
  saveOutbox(state);
  drawChat(state);
}

// After each edit of the field: typing, a paste, or the dictation of the keyboard.
function editDraft() {
  if (!active) return;
  const state = states.get(active.id);
  if (!state.draft?.trim() || !message.value) {
    // Pictures that wait are a draft already, and it belongs to the conversation they were added in.
    if (!state.draftPictures?.length && !state.draftFile) state.draftGeneration = message.value ? (state.generation ?? state.lastGeneration) : null;
    state.feedback = null;
  }
  state.pictureNote = "";
  state.draft = message.value;
  renderFooter();
}

// The box of a chat that takes no message adds no line either, and says why Send is off. Every agent that takes a message
// takes several lines (TERMINAL_MULTILINE in parlor_room/messages.py), so a ready Send has nothing to say here.
function refuseLine() {
  if (!active) return;
  const state = states.get(active.id);
  const reason = sendBlockReason(active, state, message.value);
  if (!reason) return;
  state.feedback = { text: reason, error: true, blocked: true };
  renderFooter();
}

// The box needs no start here: index.html holds it locked and empty, followSessions above hides it while no agent is
// open, and the first syncComposer draws over it.
export function initComposer() {
  const chosen = () => active && states.get(active.id);
  if (composer) followPictures(composer, {
    wants: () => Boolean(chosen()) && offersAdd(active, chosen()), take: files => addChosen(active, chosen(), files),
  });
  element("clear-recovered-drafts").addEventListener("click", () => {
    const state = chosen();
    if (!state) return showDraftRecovery();
    state.recoveredDrafts = [];
    renderFooter();
    if (!message.disabled) message.focus({ preventScroll: true });
  });
}
