// The approval cards above the composer, and the decision they send.
//
// There are two kinds of entry in `pending`. A legacy one (Codex) has an ID and a summary, and the page offers Approve and
// Deny. A terminal one also has `choices`, the options of the provider's own question in its order: { id, label, scope? }.
// The page sends the opaque `id` of the choice back as the decision, and shows the other two exactly as they came.
// A permission request of Claude Code also has `parts`, what the tool will do as { name, text }, and `cut: true` when
// not all of it is here.
import { answered, request } from "../core/api.js";
import { approvals, conversationHistory, followSessions, textElement, upcalls } from "../core/legacy-dom.js";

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
function terminalQuestion({ summary, choices, parts, cut }) {
  const word = value => typeof value === "string" && value.trim() !== "";
  if (!word(summary) || !Array.isArray(choices) || !choices.length) return null;
  if (!choices.every(choice => word(choice?.id) && word(choice.label)
    && (choice.scope === undefined || choice.scope === null || typeof choice.scope === "string"))) return null;
  if (new Set(choices.map(choice => choice.id)).size !== choices.length) return null;
  if (parts !== undefined && !(Array.isArray(parts) && parts.length
    && parts.every(part => word(part?.name) && typeof part.text === "string"))) return null;
  // Nobody can allow what they cannot read as a whole.
  if (cut && choices.some(choice => choice.id === "allow")) return null;
  return {
    summary, choices: choices.map(({ id, label, scope }) => ({ id, label, scope: scope ?? "" })),
    parts: parts?.map(({ name, text }) => ({ name, text })), cut: Boolean(cut),
  };
}

// Whether the person can answer everything that waits on a card of this page. If not, the composer names the terminal.
export function cardsCover(session, state) {
  const pending = state.pending ?? [];
  return Boolean(session.approvals) && pending.length > 0 && pending.every(item =>
    !heldItems.has(item) && (!Object.hasOwn(item, "choices") || terminalQuestion(item) !== null));
}

// A card that comes, goes or changes can put another button under the finger. A press that began sooner than this after
// that was meant for what stood there before.
const CARD_GUARD_MS = 1000;
let cardsChangedAt = -Infinity;

// Calls `act` for each press of a card's button that counts. An event's `timeStamp` is on the clock of
// `performance.now()`, and the start of the press decides, as for Stop (composer/box.js).
function takePresses(button, act) {
  let pressedAt = null;
  button.addEventListener("pointerdown", event => { pressedAt = event.timeStamp; });
  button.addEventListener("keydown", event => {
    if (event.key !== "Enter" && event.key !== " ") return;
    // A key that is held can have gone down on another element.
    if (event.repeat) pressedAt ??= -Infinity;
    else pressedAt = event.timeStamp;
  });
  button.addEventListener("click", event => {
    // A screen reader can click with no pointer and no key before it. That click is the whole press.
    const began = pressedAt ?? event.timeStamp;
    pressedAt = null;
    if (began >= cardsChangedAt + CARD_GUARD_MS) act();
  });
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
    takePresses(button, () => decide(sessionId, card.dataset.id, decision));
    actions.append(button);
  }
  card.append(textElement("strong", "Permission required"), textElement("p", item.summary, "copy"), actions);
  return card;
}

// A card takes its room from the chat. Who reads the end stays there, and sees what the question is about: call before a
// change of the size, and call what it returns after that.
function holdEnd() {
  const atEnd = conversationHistory.scrollHeight - conversationHistory.scrollTop - conversationHistory.clientHeight < 4;
  return () => { if (atEnd) conversationHistory.scrollTop = conversationHistory.scrollHeight; };
}

// A longer text of a part, or one with line breaks, gets a box of its own.
const LINE_LENGTH = 80;

// How much a box holds, for the line that says it scrolls. Lines are those of the text, not the rows that the width
// makes.
function textSize(text) {
  const lines = text.replace(/\n$/, "").split("\n").length;
  if (lines === 1 && text.length > LINE_LENGTH) return `${[...text].length.toLocaleString("en-US")} characters`;
  return lines === 1 ? "1 line" : `${lines.toLocaleString("en-US")} lines`;
}

// The last line of a shortened text, which says how much there was (claude_permissions.py).
const SHORTENED = /\n\[shortened: (\d+ lines?), (\d+ characters) in all\]$/;

function partBox({ name, text }, cut) {
  const part = document.createElement("div");
  part.className = "approval-part";
  const whole = cut && text.match(SHORTENED);
  const more = textElement("p", whole ? `${whole[whole[1] === "1 line" ? 2 : 1]}. Scroll to read the part that is here.`
    : `${textSize(text)}. Scroll to read all of it.`, "approval-more");
  more.hidden = true;
  const box = textElement("pre", text, "approval-text");
  // Only the size on the screen says whether the text fits: it changes with the window, the keyboard and the text size.
  new ResizeObserver(() => {
    // A card that is not shown has no size, and says nothing about its text.
    if (!box.clientHeight) return;
    const scrolls = box.scrollHeight > box.clientHeight + 1 || box.scrollWidth > box.clientWidth + 1;
    const toEnd = holdEnd();
    more.hidden = !scrolls;
    toEnd();
    // The keyboard stops at a box only while there is something to scroll.
    for (const [attribute, value] of [["tabindex", "0"], ["role", "region"], ["aria-label", name]]) {
      if (scrolls) box.setAttribute(attribute, value);
      else box.removeAttribute(attribute);
    }
  }).observe(box);
  part.append(textElement("p", name, "approval-name"), more, box);
  return part;
}

// What the tool will do, for the card and for the line that stays when it is answered (answered.js).
export function partNodes(parts, cut) {
  return parts.map((part, index) => index === 0 || part.text.includes("\n") || part.text.length > LINE_LENGTH
    ? partBox(part, cut) : textElement("p", `${part.name}: ${part.text}`, "approval-detail"));
}

// The buttons of a permission request stay in sight while its card scrolls, and the one that allows is the main one.
function permissionNodes(sessionId, id, question) {
  const nodes = partNodes(question.parts, question.cut);
  if (question.cut) {
    // Before the parts, so that it is read first.
    nodes.unshift(textElement("p",
      "Not all of it can be shown here, so it cannot be allowed here. Read it in the terminal.", "approval-cut"));
  }
  const actions = document.createElement("div");
  actions.className = "approval-actions approval-foot";
  for (const choice of question.choices) {
    const button = textElement("button", choice.label, choice.id === "allow" ? "" : "secondary");
    button.type = "button";
    takePresses(button, () => decide(sessionId, id, choice.id));
    actions.append(choice.scope.trim() ? scopedChoice(button, choice.scope) : button);
  }
  // In the row of the buttons, so that nothing hides it.
  actions.append(textElement("p", "Other choices are in the terminal.", "approval-other"));
  return [...nodes, actions];
}

function scopedChoice(button, text) {
  const row = document.createElement("div");
  row.className = "approval-choice";
  row.append(button);
  if (text.trim()) {
    const scope = textElement("p", text, "approval-scope");
    scope.id = `approval-scope-${scopeCount += 1}`;
    button.setAttribute("aria-describedby", scope.id);
    row.append(scope);
  }
  return row;
}

// All choices look the same: the page does not know which one allows and which one refuses.
function choiceList(sessionId, id, question) {
  const list = document.createElement("div");
  list.className = "approval-choices";
  for (const choice of question.choices) {
    const button = textElement("button", choice.label);
    button.type = "button";
    takePresses(button, () => decide(sessionId, id, choice.id));
    list.append(scopedChoice(button, choice.scope));
  }
  return list;
}

function makeTerminalCard(session, id, question) {
  const card = document.createElement("article");
  card.className = `approval terminal-question${question.parts ? " permission-request" : ""}`;
  card.dataset.id = id;
  if (session.provider === "gemini" && question.parts) card.classList.add("gemini-permission");
  card.append(textElement("strong", "Permission required"), textElement("p", question.summary, "copy"),
    ...(question.parts ? permissionNodes(session.id, id, question) : [choiceList(session.id, id, question)]));
  return card;
}

function renderTerminalCard(session, state, item, question, old) {
  const id = String(item.id);
  const shown = JSON.stringify(question);
  let card = old;
  if (!card || shownQuestions.get(card) !== shown) {
    card = makeTerminalCard(session, id, question);
    shownQuestions.set(card, shown);
    if (old) old.replaceWith(card);
    else approvals.append(card);
  }
  const disabled = state.connection !== "connected" || state.deciding.has(id) || heldItems.has(item);
  for (const button of card.querySelectorAll("button")) button.disabled = disabled;
}

export function renderApprovals(session, state) {
  const pending = session.approvals ? state.pending : [];
  const toEnd = holdEnd();
  const before = Array.from(approvals.children);
  const current = new Map(before.map(card => [card.dataset.id, card]));
  let changed = false;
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
    if (summary.textContent !== item.summary) {
      summary.textContent = item.summary;
      changed = true;
    }
    const choices = Array.isArray(item.decisions) ? item.decisions : ["accept", "decline"];
    for (const button of card.querySelectorAll("button")) {
      button.hidden = !choices.includes(button.dataset.decision);
      button.disabled = state.connection !== "connected" || state.deciding.has(id) || heldItems.has(item);
    }
    current.delete(id);
  }
  for (const card of current.values()) card.remove();
  const after = Array.from(approvals.children);
  if (changed || after.length !== before.length || after.some((card, index) => card !== before[index])) {
    cardsChangedAt = performance.now();
  }
  approvals.hidden = approvals.children.length === 0;
  toEnd();
}

// Without an answer in this time nobody knows whether the decision arrived.
const DECISION_ANSWER_MS = 15000;

// What an answer of the server means for the entry.
function decisionOutcome(error) {
  if (!error) return "taken";
  // The word comes first: a status alone cannot tell a write that is off from a question that closed.
  if (error.status === 403 || error.error === "disabled") return "off";
  return [404, 409, 410].includes(error.status) ? "closed" : "unsure";
}

const DECISION_LINES = {
  taken: { text: "Decision sent.", error: false },
  closed: { text: "Too late: this question closed before your answer came. Nothing changed.", error: false },
  off: { text: "Answers from this page are off. Nothing was sent. Answer in the terminal.", error: true },
  unsure: { text: "Decision could not be confirmed. Check the terminal.", error: true },
};

// The lines for a legacy entry. Its refusals do not say that answers from this page are off.
const APPROVAL_LINES = {
  ...DECISION_LINES,
  closed: { text: "This approval is no longer pending.", error: false },
  off: DECISION_LINES.unsure,
};

// Both kinds of entry. One press sends one request, and nothing here sends it again.
async function decide(sessionId, id, decision) {
  const state = states.get(sessionId);
  const find = () => state.pending.find(item => String(item.id) === id);
  if (active?.id !== sessionId || !state || state.connection !== "connected" || state.deciding.has(id)) return;
  const item = find();
  if (!item || heldItems.has(item)) return;
  const lines = Object.hasOwn(item, "choices") ? DECISION_LINES : APPROVAL_LINES;
  state.deciding.add(id);
  state.feedback = null;
  renderFooter();
  let failure = null;
  try {
    const answer = await answered(request("/api/decision", { session: sessionId, id, decision }), DECISION_ANSWER_MS);
    if (answer?.ok !== true) failure = new Error("The answer confirms nothing");
  } catch (error) {
    failure = error;
  }
  state.deciding.delete(id);
  // The chat left the list, or the sign-in ended, while the request was open.
  if (states.get(sessionId) !== state) return;
  if (failure?.status === 401) {
    accessRequired();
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
  state.feedback = { ...lines[outcome], decision: { id, list: state.pending, known, passed } };
  renderSessions();
  if (active?.id === sessionId) renderFooter();
}
