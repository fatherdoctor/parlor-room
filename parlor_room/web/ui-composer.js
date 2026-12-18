// The composer and the footer around it: the draft, Send and Send now, delivery notices and recovered drafts.
import { renderContextChips } from "./session-details.js";
import { renderApprovals, renderSessionStatus } from "./ui-messages.js";
import { renderTurnControls } from "./ui-queue.js";
import { accessRequired, active, states } from "./ui-sessions.js";
import {
  activityStatus, composer, element, events, message, notice, request, sendButton, sendNowButton, textElement,
} from "./ui-dom.js";

export let displayedRecovery;

// A reconnect, a terminal that dropped out for a moment, or a new conversation all give the live view a new
// generation. A draft typed before that waits for the operator: one press of Send adopts it, a reload is never needed.
export const STALE_DRAFT = "The session changed after you typed this. Check the conversation, then press Send to keep the draft.";
export const STALE_DRAFT_KEPT = "Draft kept for the conversation shown now. Press Send again to send it.";

export function setNotice(text, error = false) {
  if (notice.textContent !== text) notice.textContent = text;
  notice.hidden = !text;
  notice.classList.toggle("error", error);
}

export function sendBlockReason(session, state, draft = "") {
  if (!session || !state) return "Select a session.";
  if (!session.send) return state.status && state.status !== "Connected" ? state.status : "Read-only session.";
  if (state.sending) return "Sending…";
  if (state.connection !== "connected") {
    if (state.connection === "connecting") return "Connecting…";
    if (state.connection === "stalled") return "No recent updates. Waiting for connection…";
    return "Connection lost. Reconnecting…";
  }
  const hasDraft = Boolean(draft.trim());
  if (hasDraft && state.draftGeneration !== state.generation) return STALE_DRAFT;
  if (!state.canSend) {
    if (state.delivery === "pending") return "Sent. Receipt pending.";
    if (state.status === "Working. The message will wait in the queue.") {
      return `${session.label} is busy: your message will queue.`;
    }
    if (state.status && state.status !== "Connected") return state.status;
    return !state.lastGeneration ? "Send from the terminal." : "Cannot send right now.";
  }
  if (!hasDraft) {
    return state.controls?.active ? "Type a message to queue." : "Type a message to send.";
  }
  return "";
}

export function hasPermissionPrompt(state) {
  return (state.pendingCount ?? state.pending?.length ?? 0) > 0 ||
    state.status === "Respond to the dialog in the terminal.";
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
  if (!reason || !session?.send || state.sending || !message.value.trim()) return "";
  return reason;
}

export function syncComposer() {
  const state = active && states.get(active.id);
  const canSubmit = active?.send && state.canSend && state.connection === "connected";
  // Only a missing or read-only session locks the field. A field locked while connecting or sending drops
  // focus, closes the phone keyboard and resets voice entry and spell check; Send carries the block instead.
  message.disabled = !active?.send;
  const reason = sendBlockReason(active, state, message.value);
  const blocked = Boolean(reason);
  if (active) logBlockReason(active, state, reason);
  const sendLabel = state?.controls?.active || state?.controls?.queued?.length ? "Queue message" : "Send message";
  sendButton.disabled = false;
  if (blocked) {
    sendButton.setAttribute?.("aria-disabled", "true");
    sendButton.title = reason;
    sendButton.setAttribute?.("aria-label", reason);
    if (sendButton.dataset) sendButton.dataset.reason = reason;
  } else {
    sendButton.removeAttribute?.("aria-disabled");
    sendButton.title = sendLabel;
    sendButton.setAttribute?.("aria-label", sendLabel);
    if (sendButton.dataset) delete sendButton.dataset.reason;
  }
  sendNowButton.hidden = !state?.controls?.active || typeof state.controls.steer !== "string";
  sendNowButton.disabled = sendNowButton.hidden || blocked || state.controlPending;
  const placeholder = !active ? "Select a session" : !active.send ? "Read-only session" :
    state.sending ? "Sending…" : state.connection !== "connected" ? "Waiting for connection…" :
    canSubmit ? (state.controls?.active ? "Queue a message" : `Message ${active.label}`) :
    state.delivery === "pending" ? "Sent. Receipt pending…" :
    !state.lastGeneration ? "Send from the terminal" : "Draft a message…";
  // A keyboard can restart its input session when an attribute of the focused field is written, even unchanged.
  if (message.placeholder !== placeholder) message.placeholder = placeholder;
}

function renderActivity(state, label) {
  let text = "";
  if (state.sending) text = "Sending…";
  else if (state.connection === "connected" && state.submission) text = `Message queued. Waiting for ${label}.`;
  else {
    const reason = visibleBlockReason(active, state, sendBlockReason(active, state, message.value));
    if (reason && (notice.hidden || notice.textContent !== reason)) text = reason;
  }
  if (activityStatus.textContent !== text) activityStatus.textContent = text;
  activityStatus.hidden = !text;
}

export function reconcileSubmission(state, events) {
  const submission = state.submission;
  if (!submission) return;
  if (submission.generation !== state.generation) {
    state.submission = null;
    state.feedback = { text: "Delivery could not be confirmed. Check the conversation before sending again.", error: true };
  } else if (state.controls?.queued?.includes(submission.preview) ||
      events.some(item => item.role === "user" && item.text === submission.text && !submission.previous.has(item.id))) {
    state.submission = null;
  }
}

export function renderFooter() {
  if (!active) return;
  const state = states.get(active.id);
  showDraftRecovery(state);
  renderSessionStatus(state, active.label);
  renderApprovals(active, state);
  renderTurnControls(state);
  renderContextChips(element("composer-context"), active, state);
  // Hides the actions of a reply that is still being written.
  events.dataset.working = String(Boolean(state.controls?.active || state.status === "Working"));
  if (state.feedback?.blocked && !sendBlockReason(active, state, message.value)) {
    state.feedback = null;
  }
  if (state.feedback) {
    setNotice(state.feedback.text, state.feedback.error);
  } else if (state.delivery === "pending") {
    setNotice("Sent. Receipt pending.");
  } else if (state.delivery === "unconfirmed") {
    setNotice("Delivery could not be confirmed. Check the terminal before sending again.", true);
  } else if (state.delivery === "confirmed") {
    setNotice("Delivered.");
  } else if (state.connection === "connected" && !active.approvals && hasPermissionPrompt(state)) {
    setNotice("Answer permission prompts in the terminal.");
  } else {
    setNotice("");
  }
  renderActivity(state, active.label);
  syncComposer();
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

async function sendMessage(now = false) {
  if (now && sendNowButton.disabled) return;
  const session = active;
  const state = session && states.get(session.id);
  const reason = sendBlockReason(session, state, message.value);
  if (reason === STALE_DRAFT && state.generation) {
    keepStaleDraft(state);
    return;
  }
  if (reason) {
    if (state && !state.sending) {
      state.feedback = {
        text: reason,
        error: (!state.canSend && state.delivery !== "pending") || state.connection !== "connected",
        blocked: true,
      };
      renderFooter();
      if (!message.disabled && !message.value.trim()) message.focus({ preventScroll: true });
    } else if (typeof setNotice === "function") {
      setNotice(reason, false);
    }
    return;
  }
  const text = message.value;
  const characters = [...text];
  const token = state.controls?.steer;
  const generation = state.draftGeneration;
  const queued = !now && session.queuedInput;
  const submission = queued ? {
    text,
    preview: characters.slice(0, 180).join("") + (characters.length > 180 ? "…" : ""),
    generation,
    previous: new Set(state.events.filter(item => item.role === "user").map(item => item.id)),
  } : null;
  state.sending = queued ? "queue" : "send";
  state.feedback = null;
  // Empty the field now, so text typed while the request runs is a new draft that no reply can erase.
  state.draft = message.value = "";
  state.draftGeneration = null;
  message.focus({ preventScroll: true });
  renderFooter();
  try {
    if (now) {
      await request("/api/control", { session: session.id, action: "steer", text, token, generation });
      state.feedback = { text: "Message sent to the current turn.", error: false };
    } else {
      await request("/api/send", { session: session.id, text, generation });
      state.submission = submission;
      reconcileSubmission(state, state.events);
    }
  } catch (error) {
    if (!state.draft) {
      state.draft = text;
      state.draftGeneration = generation;
      if (active?.id === session.id) message.value = text;
    } else {
      state.recoveredDrafts = [...state.recoveredDrafts, text];
    }
    if (error.status === 401) {
      return accessRequired(undefined, [...state.recoveredDrafts, state.draft].filter(Boolean));
    }
    state.feedback = {
      text: now && error.status === 409 ? "Send now is no longer available. Your draft is still here." :
        [409, 423].includes(error.status) ? "The session changed. Check the terminal before sending again." :
        error.status === 422 ? error.message : "Delivery could not be confirmed. Check the terminal before sending again.",
      error: true,
    };
  } finally {
    state.sending = false;
    if (active?.id === session.id) renderFooter();
  }
}

export function initComposer() {
  element("clear-recovered-drafts").addEventListener("click", () => {
    if (!active) {
      showDraftRecovery();
      return;
    }
    const state = states.get(active.id);
    state.recoveredDrafts = [];
    renderFooter();
    if (!message.disabled) message.focus({ preventScroll: true });
  });
  sendNowButton.addEventListener("click", () => void sendMessage(true));
  composer.addEventListener("submit", event => {
    event.preventDefault();
    void sendMessage();
  });
  message.addEventListener("input", () => {
    if (!active) return;
    const state = states.get(active.id);
    if (!state.draft || !message.value) {
      state.draftGeneration = message.value ? (state.generation ?? state.lastGeneration) : null;
      state.feedback = null;
    }
    state.draft = message.value;
    renderFooter();
  });
  message.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
    if (event.shiftKey) {
      if (active?.multiline === false) {
        event.preventDefault();
        const state = states.get(active.id);
        state.feedback = { text: "This provider accepts one line. Send multiple lines from the terminal.", error: true };
        renderFooter();
      }
      return;
    }
    event.preventDefault();
    void sendMessage();
  });
}
