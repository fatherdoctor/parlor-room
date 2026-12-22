// The composer of a session and the footer around it: the draft, Send and Stop, delivery notices and recovered
// drafts. ComposerBox (box.js) draws the box; this file decides what it shows.
import { renderApprovals } from "../approvals/ui-approvals.js";
import { request } from "../core/api.js";
import {
  activityStatus, answerUpcalls, composer, element, events, followSessions, message, notice, setNotice,
  textElement, upcalls,
} from "../core/legacy-dom.js";
import { renderContextChips } from "../menu/session-details.js";
import { recordSentMessage, renderEvents, renderSessionStatus, sentBaseline } from "../messages/ui-messages.js";
import { html, render } from "../vendor/preact-htm.js";
import { ComposerBox } from "./box.js";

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

// What the Stop button shows. renderTurnControls writes it and drawBox hands it to the box; it is not the element.
const stopButton = { hidden: true, disabled: false };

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
    ["A question is open in the terminal.", "Respond to the dialog in the terminal."].includes(state.status);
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
  const reason = sendBlockReason(active, state, message.value);
  if (active) logBlockReason(active, state, reason);
  drawBox({
    text: message.value,
    // Only a missing or read-only session locks the field. A field locked while connecting or sending drops
    // focus, closes the phone keyboard and resets voice entry and spell check; Send carries the block instead.
    disabled: !active?.send,
    reason,
    working: Boolean(state?.controls?.active || state?.status === "Working"),
    voice: active?.send ? { listening: Boolean(state.recognition), disabled: Boolean(state.sending) } : null,
    multiline: active?.multiline !== false,
    placeholder: !active ? "Select a session" : !active.send ? "Read-only session" :
      state.sending ? "Sending…" : state.connection !== "connected" ? "Waiting for connection…" :
      canSubmit ? `Message ${active.label}` :
      state.delivery === "pending" ? "Sent. Receipt pending…" :
      !state.lastGeneration ? "Send from the terminal" : "Draft a message…",
  });
}

// The first draw takes over the form of index.html, so the elements that core/legacy-dom.js looked up stay the ones in
// the page. Naming the form as the node to draw on also makes each draw compare with the attributes the page has now:
// the v0.1 sessions module still writes some of them itself when access ends. The draw is done when this returns, so
// a caller can focus the field next. An unchanged attribute of the field is never written: a phone keyboard can
// restart its input session on such a write.
function drawBox(controls) {
  const stop = active && !stopButton.hidden ? { disabled: stopButton.disabled } : null;
  render(html`<${ComposerBox} viewId=${active?.id ?? ""} kind="session" onSubmit=${sendMessage} controls=${{
    ...controls, stop, onStop: stopTurn, onVoice: toggleVoice, onInput: editDraft, onRefusedLine: refuseLine,
  }} />`, composer.parentNode, composer);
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
  } else if (state.delivery === "unconfirmed" && state.receipt?.delivery !== "delivered") {
    // The page can find the text in the transcript when the server no longer looks for it.
    setNotice("Delivery could not be confirmed. Check the terminal before sending again.", true);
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
    const answer = await request("/api/send", { session: session.id, text, generation });
    // Set before the copy is recorded: the message can be in the conversation already, and then the line goes at once.
    // In a new generation the copy is not followed, so nothing could take the line away.
    if (answer?.queued === true && state.generation === generation) {
      state.feedback = {
        text: "Queued: Codex reads it after this step.", error: false, queued: true, sentText: text,
      };
    }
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
      // The line goes when this text arrives late (reconcileSentMessages).
      sentText: text,
    };
    if (typeof recordSentMessage === "function" && recordSentMessage(state, text, generation, baseline, "unconfirmed")
      && active?.id === session.id && typeof renderEvents === "function") {
      renderEvents(state);
    }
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

// After each edit of the field: typing, a paste, or dictated text.
function editDraft() {
  if (!active) return;
  const state = states.get(active.id);
  if (state.recognition) {
    const recognition = state.recognition;
    state.recognition = null;
    recognition.abort();
  }
  if (!state.draft?.trim() || !message.value) {
    state.draftGeneration = message.value ? (state.generation ?? state.lastGeneration) : null;
    // The line about a queued message stays until the next send or until the message shows.
    if (!state.feedback?.queued) state.feedback = null;
  }
  state.draft = message.value;
  renderFooter();
}

function refuseLine() {
  if (!active) return;
  const state = states.get(active.id);
  state.feedback = { text: "This provider accepts one line. Send multiple lines from the terminal.", error: true };
  renderFooter();
}

// The box needs no start here: index.html holds it locked and empty, and the first syncComposer draws over it.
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
}
