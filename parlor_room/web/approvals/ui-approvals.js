// The approval cards above the composer, and the decision they send.
//
// There are two kinds of entry in `pending`. A legacy one (Codex) has an ID and a summary, and the page offers Approve and
// Deny. A terminal one also has `choices`, the options of the provider's own question in its order: { id, label, scope? }.
// The page sends the opaque `id` of the choice back as the decision, and shows the other two exactly as they came.
import { answered, request } from "../core/api.js";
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

// Entries that take no press until the server says how things stand. Each snapshot brings new objects, so an entry leaves
// this set by itself when fresh state arrives.
const heldItems = new WeakSet();
// The question that a terminal card shows, as text. A card whose question changed is built again and never patched, so a
// button cannot get another meaning.
const shownQuestions = new WeakMap();
let scopeCount = 0;

// The question of a terminal entry, or null when a part is missing. Then no part is shown: a card with one choice less
// would be another question.
function terminalQuestion({ summary, choices }) {
  const word = value => typeof value === "string" && value.trim() !== "";
  if (!word(summary) || !Array.isArray(choices) || !choices.length) return null;
  if (!choices.every(choice => word(choice?.id) && word(choice.label)
    && (choice.scope === undefined || choice.scope === null || typeof choice.scope === "string"))) return null;
  if (new Set(choices.map(choice => choice.id)).size !== choices.length) return null;
  return { summary, choices: choices.map(({ id, label, scope }) => ({ id, label, scope: scope ?? "" })) };
}

// Whether the person can answer everything that waits on a card of this page. If not, the composer names the terminal.
export function cardsCover(session, state) {
  const pending = state.pending ?? [];
  return Boolean(session.approvals) && pending.length > 0 && pending.every(item =>
    !Object.hasOwn(item, "choices") || (!heldItems.has(item) && terminalQuestion(item) !== null));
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

// All choices look the same: the page does not know which one allows and which one refuses.
function makeTerminalCard(sessionId, id, question) {
  const card = document.createElement("article");
  card.className = "approval terminal-question";
  card.dataset.id = id;
  const list = document.createElement("div");
  list.className = "approval-choices";
  for (const choice of question.choices) {
    const row = document.createElement("div");
    row.className = "approval-choice";
    const button = textElement("button", choice.label);
    button.type = "button";
    button.addEventListener("click", () => chooseInTerminal(sessionId, id, choice.id));
    row.append(button);
    if (choice.scope.trim()) {
      const scope = textElement("p", choice.scope, "approval-scope");
      scope.id = `approval-scope-${scopeCount += 1}`;
      button.setAttribute("aria-describedby", scope.id);
      row.append(scope);
    }
    list.append(row);
  }
  card.append(textElement("strong", "Permission required"), textElement("p", question.summary, "copy"), list);
  return card;
}

function renderTerminalCard(session, state, item, question, old) {
  const id = String(item.id);
  const shown = JSON.stringify(question);
  let card = old;
  if (!card || shownQuestions.get(card) !== shown) {
    card = makeTerminalCard(session.id, id, question);
    shownQuestions.set(card, shown);
    if (old) old.replaceWith(card);
    else approvals.append(card);
  }
  const disabled = state.connection !== "connected" || state.deciding.has(id) || heldItems.has(item);
  for (const button of card.querySelectorAll("button")) button.disabled = disabled;
}

export function renderApprovals(session, state) {
  const pending = session.approvals ? state.pending : [];
  const current = new Map(Array.from(approvals.children, card => [card.dataset.id, card]));
  for (const item of pending) {
    const id = String(item.id);
    let card = current.get(id);
    if (Object.hasOwn(item, "choices")) {
      const question = terminalQuestion(item);
      // An old card of a question that is no longer whole goes with the others below.
      if (!question) continue;
      renderTerminalCard(session, state, item, question, card);
      current.delete(id);
      continue;
    }
    if (card && shownQuestions.has(card)) {
      card.remove();
      card = null;
    }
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
  approvals.hidden = approvals.children.length === 0;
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

// Without an answer in this time nobody knows whether the choice arrived.
const DECISION_ANSWER_MS = 15000;

// What an answer of the server means for a terminal question.
function decisionOutcome(error) {
  if (!error) return "taken";
  // The word comes first: a status alone cannot tell a write that is off from a question that closed.
  if (error.status === 403 || error.error === "disabled") return "off";
  return [404, 409, 410].includes(error.status) ? "closed" : "unsure";
}

const DECISION_LINES = {
  taken: { text: "Decision sent.", error: false },
  closed: { text: "This question closed. Nothing changed.", error: false },
  off: { text: "Answers from this page are off. Nothing was sent. Answer in the terminal.", error: true },
  unsure: { text: "Decision could not be confirmed. Check the terminal.", error: true },
};

// One press sends one request, and nothing here sends it again.
async function chooseInTerminal(sessionId, id, choice) {
  const state = states.get(sessionId);
  const find = () => state.pending.find(item => String(item.id) === id);
  if (active?.id !== sessionId || !state || state.connection !== "connected" || state.deciding.has(id)) return;
  const item = find();
  if (!item || heldItems.has(item)) return;
  state.deciding.add(id);
  state.feedback = null;
  renderFooter();
  let failure = null;
  try {
    const answer = await answered(request("/api/decision", { session: sessionId, id, decision: choice }), DECISION_ANSWER_MS);
    if (answer?.ok !== true) failure = new Error("The answer confirms nothing");
  } catch (error) {
    failure = error;
  }
  state.deciding.delete(id);
  // The chat left the list, or the sign-in ended, while the request was open.
  if (states.get(sessionId) !== state) return;
  if (failure?.status === 401) {
    // The person can have opened another chat since, and the text in the box is the draft of that one.
    const shown = states.get(active?.id) ?? state;
    accessRequired(undefined, [...shown.recoveredDrafts, shown.draft].filter(Boolean));
    return;
  }
  const outcome = decisionOutcome(failure);
  const waiting = find();
  // A snapshot came before this answer and has the question no more. A wait that the page still knows is then another one.
  // Without a connection the list is empty and says nothing.
  const passed = !waiting && ["connected", "stalled"].includes(state.connection);
  if (outcome === "taken" || outcome === "closed") {
    // Only a confirmed decision hides the ID from later snapshots. After "closed" the next snapshot has the last word.
    if (outcome === "taken" && !passed) state.resolved.add(id);
    state.pending = state.pending.filter(row => String(row.id) !== id);
  } else if (waiting) heldItems.add(waiting);
  // What this line belongs to, so that it goes when another question comes (renderFooter in composer/ui-composer.js): the
  // list that is shown now, and the questions that the person knew. A question that closed and is back counts as new.
  const known = state.pending.map(row => String(row.id));
  if (outcome === "off" || outcome === "unsure") known.push(id);
  state.feedback = { ...DECISION_LINES[outcome], decision: { id, list: state.pending, known, passed } };
  renderSessions();
  if (active?.id === sessionId) renderFooter();
}
