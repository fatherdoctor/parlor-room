// The approval cards above the composer, and the decision they send.
import { request } from "../core/api.js";
import { approvals, followSessions, textElement, upcalls } from "../core/legacy-dom.js";

// The selected entry and the per-session states, read from the store. sessions/ui-sessions.js owns and writes them.
let active;
let states;
followSessions((entry, chats) => {
  active = entry;
  states = chats;
});
// Calls into the modules above this one (see core/legacy-dom.js). The names are bound through a pattern because each
// function has one plain declaration, in the module that owns it.
const { accessRequired, renderFooter, renderSessions } = upcalls("accessRequired", "renderFooter", "renderSessions");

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
