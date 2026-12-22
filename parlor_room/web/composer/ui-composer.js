// The composer and the footer around it: the draft, Send and Stop, delivery notices and recovered drafts.
import { renderApprovals } from "../approvals/ui-approvals.js";
import { request } from "../core/api.js";
import {
  activityStatus, answerUpcalls, composer, element, events, followSessions, message, notice, sendButton,
  setNotice, stopButton, textElement, upcalls,
} from "../core/legacy-dom.js";
import { renderContextChips } from "../menu/session-details.js";
import { recordSentMessage, renderEvents, renderSessionStatus, sentBaseline } from "../messages/ui-messages.js";

// The selected entry and the per-session states, read from the store. sessions/ui-sessions.js owns and writes them.
let active;
let states;
followSessions((entry, chats) => {
  active = entry;
  states = chats;
});
// A call into the module above this one (see core/legacy-dom.js). The name is bound through a pattern because the
// function has one plain declaration, in the module that owns it.
const { accessRequired } = upcalls("accessRequired");
// approvals/ui-approvals.js is below this module and redraws the footer after a decision.
answerUpcalls({ renderFooter });

export let displayedRecovery;

// A reconnect, a terminal that dropped out for a moment, or a new conversation all give the live view a new
// generation. A draft typed before that waits for the operator: one press of Send adopts it, a reload is never needed.
export const STALE_DRAFT = "The session changed after you typed this. Check the conversation, then press Send to keep the draft.";
export const STALE_DRAFT_KEPT = "Draft kept for the conversation shown now. Press Send again to send it.";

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
    if (state.status && state.status !== "Connected") return state.status;
    return !state.lastGeneration ? "Send from the terminal." : "Cannot send right now.";
  }
  if (!hasDraft) {
    return "Type a message to send.";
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
  const empty = !message.value.trim();
  const turn = Boolean(state?.controls?.active || state?.status === "Working");
  const label = "Send";
  sendButton.hidden = empty;
  sendButton.setAttribute?.("aria-label", label);
  if (sendButton.dataset) sendButton.dataset.turn = String(turn);
  const voice = typeof element === "function" && element("voice");
  if (voice) {
    voice.hidden = !empty || !active?.send;
    voice.disabled = Boolean(state?.sending);
    voice.textContent = state?.recognition ? "Cancel" : "Voice";
  }
  sendButton.disabled = false;
  if (blocked) {
    sendButton.setAttribute?.("aria-disabled", "true");
    sendButton.title = reason;
    if (sendButton.dataset) sendButton.dataset.reason = reason;
  } else {
    sendButton.removeAttribute?.("aria-disabled");
    sendButton.title = label;
    if (sendButton.dataset) delete sendButton.dataset.reason;
  }
  const placeholder = !active ? "Select a session" : !active.send ? "Read-only session" :
    state.sending ? "Sending…" : state.connection !== "connected" ? "Waiting for connection…" :
    canSubmit ? `Message ${active.label}` :
    state.delivery === "pending" ? "Sent. Receipt pending…" :
    !state.lastGeneration ? "Send from the terminal" : "Draft a message…";
  // A keyboard can restart its input session when an attribute of the focused field is written, even unchanged.
  if (message.placeholder !== placeholder) message.placeholder = placeholder;
}

function renderActivity(state) {
  let text = "";
  if (state.sending) text = "Sending…";
  else {
    const reason = visibleBlockReason(active, state, sendBlockReason(active, state, message.value));
    if (reason && (notice.hidden || notice.textContent !== reason)) text = reason;
  }
  if (activityStatus.textContent !== text) activityStatus.textContent = text;
  activityStatus.hidden = !text;
}

function renderTurnControls(state) {
  stopButton.hidden = typeof state.controls?.stop !== "string";
  stopButton.disabled = state.connection !== "connected" || Boolean(state.controlPending);
}

async function stopTurn() {
  const session = active;
  if (!session) return;
  const state = states.get(session.id);
  const token = state.controls?.stop;
  if (typeof token !== "string" || state.connection !== "connected" || state.controlPending) return;
  state.controlPending = true;
  state.feedback = null;
  renderFooter();
  try {
    await request("/api/control", { session: session.id, action: "stop", token, generation: state.generation });
    state.feedback = { text: "Stop requested.", error: false };
  } catch (error) {
    if (error.status === 401) return accessRequired();
    state.feedback = { text: "Stop could not be confirmed. Check the session.", error: true };
  } finally {
    state.controlPending = false;
    if (active?.id === session.id) renderFooter();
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
  renderActivity(state);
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

async function sendMessage() {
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
  const selection = [message.selectionStart, message.selectionEnd, message.selectionDirection];
  const generation = state.draftGeneration;
  const baseline = typeof sentBaseline === "function" ? sentBaseline(state) : null;
  state.sending = true;
  state.feedback = null;
  // Empty the field now, so text typed while the request runs is a new draft that no reply can erase.
  state.draft = message.value = "";
  state.draftGeneration = null;
  message.focus({ preventScroll: true });
  renderFooter();
  try {
    await request("/api/send", { session: session.id, text, generation });
    if (active === session && !state.draft && !message.value && globalThis.navigator?.maxTouchPoints > 0) {
      message.blur();
      // Some mobile browsers keep the keyboard offset until the next viewport event.
      const style = document.documentElement.style;
      style.removeProperty("--visible-top");
      style.removeProperty("--visible-height");
    }
    if (typeof recordSentMessage === "function" && recordSentMessage(state, text, generation, baseline)
      && active?.id === session.id && typeof renderEvents === "function") {
      renderEvents(state);
    }
  } catch (error) {
    if (!state.draft) {
      state.draft = text;
      state.draftGeneration = generation;
      if (active === session) {
        message.value = text;
        message.setSelectionRange?.(...selection);
      }
    } else {
      state.recoveredDrafts = [...state.recoveredDrafts, text];
    }
    if (error.status === 401) {
      return accessRequired(undefined, [...state.recoveredDrafts, state.draft].filter(Boolean));
    }
    state.feedback = {
      text: [409, 423].includes(error.status) ? "The session changed. Check the terminal before sending again." :
        error.status === 422 ? error.message : "Delivery could not be confirmed. Check the terminal before sending again.",
      error: true,
    };
  } finally {
    state.sending = false;
    if (active?.id === session.id) renderFooter();
  }
}

function toggleVoice() {
  if (!active?.send || message.value.trim()) return;
  const state = states.get(active.id);
  if (state.sending) return;
  if (state.recognition) {
    state.recognition.abort();
    state.recognition = null;
    syncComposer();
    return;
  }
  const Recognition = window.SpeechRecognition ?? window.webkitSpeechRecognition;
  const recognition = Recognition && new Recognition();
  // Never fall back to sending microphone audio to a remote recognition service.
  if (!recognition || !("processLocally" in recognition)) {
    setNotice("Local voice input unavailable. Use keyboard dictation.", true);
    message.focus({ preventScroll: true });
    return;
  }
  recognition.processLocally = true;
  const generation = state.generation;
  const current = () => active && states.get(active.id) === state && state.recognition === recognition;
  recognition.onresult = event => {
    if (!current() || !active.send || generation !== state.generation || message.value.trim()) return;
    const text = event.results?.[event.resultIndex]?.[0]?.transcript ?? "";
    if (!text.trim()) return;
    message.value = text;
    message.dispatchEvent(new Event("input", { bubbles: true }));
  };
  recognition.onerror = () => {
    if (current()) setNotice("Voice input unavailable. Use keyboard dictation.", true);
  };
  recognition.onend = () => {
    if (!current()) return;
    state.recognition = null;
    syncComposer();
  };
  state.recognition = recognition;
  syncComposer();
  try {
    recognition.start();
  } catch {
    recognition.onerror();
    recognition.onend();
  }
}

export function initComposer() {
  element("voice").addEventListener("click", toggleVoice);
  composer.addEventListener("mousedown", event => {
    if (event.target.closest("#send")) event.preventDefault();
  });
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
  stopButton.addEventListener("click", stopTurn);
  composer.addEventListener("submit", event => {
    event.preventDefault();
    void sendMessage();
  });
  message.addEventListener("input", () => {
    if (!active) return;
    const state = states.get(active.id);
    if (state.recognition) {
      const recognition = state.recognition;
      state.recognition = null;
      recognition.abort();
    }
    if (!state.draft?.trim() || !message.value) {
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
