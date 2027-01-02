// The closed line that an answered permission request leaves in the chat (`answered` of the snapshot), and its place.
//
// The line is not a message: it never goes into the list of events, so no count of the transcript (steps, working time,
// diff chips, helpers, search) sees it. The rows of the chat are drawn first, and the lines go between them.
import { textElement } from "../core/legacy-dom.js";
import { isStep } from "../messages/transcript-view.js";
import { CHECKING, RECEIPT_WAIT_MS, UNKNOWN_DECISION, partNodes } from "./ui-approvals.js";

const WORDS = { allowed: "Allowed once", denied: "Denied",
  expired: "The time to answer is over. Nothing was allowed.", unsure: CHECKING,
  terminal: "Answered in the terminal", answered: "Answered", approved: "Plan approved", declined: "Declined" };
const NOTES = {
  unsure: "Look in the terminal.",
};

function whole(line) {
  const text = value => typeof value === "string" && value !== "";
  return text(line?.id) && Object.hasOwn(WORDS, line.word) && typeof line.summary === "string"
    && typeof line.short === "string" && Number.isSafeInteger(line.at) && Array.isArray(line.parts)
    && line.parts.length > 0 && line.parts.every(part => text(part?.name) && typeof part.text === "string");
}

// The events with the answered lines at their times. A line never splits a group of steps, and it stands before a group
// that started by its time, not after it: a group that still grows would else move the line. The times are whole
// seconds, and a message of the same second is the reply that came after the answer. `clipped` says that older
// events are not loaded; a line from their time waits for them.
export function withAnswered(events, answered, clipped = false) {
  const lines = (Array.isArray(answered) ? answered : []).filter(whole).sort((one, other) => one.at - other.at);
  if (!lines.length) return events;
  const first = events.find(item => Number.isSafeInteger(item.timestamp))?.timestamp;
  const merged = [];
  let taken = 0;
  for (const { id, word, summary, short, parts, cut, at, by } of lines) {
    if (clipped && at < first) continue;
    let index = events.findIndex(item => item.timestamp >= at);
    if (index < 0) index = events.length;
    while (index > 0 && isStep(events[index - 1])) index--;
    merged.push(...events.slice(taken, index),
      { id: `answered-${id}`, kind: "answered", role: "system", word, summary, short, parts, cut: cut === true, at, by });
    taken = index;
  }
  return [...merged, ...events.slice(taken)];
}

const shownLines = new WeakMap();

function lineNode(item) {
  const node = document.createElement("details");
  node.className = "answered";
  node.dataset.answered = item.id;
  node.dataset.word = item.word;
  const caret = textElement("span", "", "activity-caret");
  caret.setAttribute("aria-hidden", "true");
  const outcome = ["expired", "unsure"].includes(item.word);
  const words = outcome ? document.createElement("span") : textElement("span", `: ${item.short}`, "answered-line");
  const applied = item.word === "allowed" || item.word === "denied";
  const question = ["answered", "approved", "declined"].includes(item.word);
  const answer = question || (applied && (item.by || item.summary.startsWith("Gemini wants ")))
    ? `${WORDS[item.word]} on the page${typeof item.by === "string" && item.by ? ` (${item.by})` : ""}`
    : WORDS[item.word];
  const label = textElement("span", answer, "answered-word");
  if (item.word === "unsure") {
    const left = item.at * 1000 + RECEIPT_WAIT_MS - Date.now();
    const unknown = () => { label.textContent = UNKNOWN_DECISION; };
    if (left > 0) setTimeout(unknown, Math.min(left, RECEIPT_WAIT_MS));
    else unknown();
  }
  words.prepend(label);
  const head = document.createElement("summary");
  head.append(caret, words);
  const body = document.createElement("div");
  body.className = "answered-body";
  body.append(textElement("p", item.summary, "answered-summary"),
    ...(item.cut ? [textElement("p", "Not all of it is shown here.", "approval-cut")] : []),
    ...partNodes(item.parts),
    ...(NOTES[item.word] ? [textElement("p", NOTES[item.word], "answered-note")] : []));
  node.append(head, body);
  return node;
}

// The direct child of the list that shows each event.
function rowsById(list) {
  const rows = new Map();
  for (const row of list.children) {
    if (row.dataset.messageId !== undefined) rows.set(row.dataset.messageId, row);
    for (const step of row.querySelectorAll("[data-activity-id]")) rows.set(step.dataset.activityId, row);
  }
  return rows;
}

// Call before the rows of `list` are drawn, and call what it returns after that. A line that did not change keeps its
// node, so it stays open; the focus and the places of its boxes come back when the drawing took it out of the list.
export function holdAnswered(list) {
  const old = new Map(Array.from(list.querySelectorAll(":scope > .answered"), node => [node.dataset.answered, node]));
  const focused = [...old.values()].find(node => node.contains(document.activeElement));
  const focus = focused && document.activeElement;
  const places = Array.from(list.querySelectorAll(".answered .approval-text"), box => [box, box.scrollTop]);
  return (events, answered, clipped) => {
    const rows = rowsById(list);
    const lines = withAnswered(events, answered, clipped);
    let next = null;
    // From the end, so that each line is put before what already stands right.
    for (const item of lines.toReversed()) {
      if (item.kind !== "answered") {
        next = rows.get(String(item.id)) ?? next;
        continue;
      }
      const shown = JSON.stringify(item);
      let node = old.get(item.id);
      old.delete(item.id);
      if (!node || shownLines.get(node) !== shown) {
        const open = node?.open ?? false;
        node?.remove();
        node = lineNode(item);
        node.open = open;
        shownLines.set(node, shown);
      }
      if (node.parentNode !== list || node.nextSibling !== next) list.insertBefore(node, next);
      next = node;
    }
    for (const node of old.values()) node.remove();
    for (const [box, top] of places) if (box.isConnected) box.scrollTop = top;
    if (focused && document.activeElement !== focus) {
      const again = focus.isConnected ? focus
        : list.querySelector(`:scope > [data-answered="${CSS.escape(focused.dataset.answered)}"] > summary`);
      again?.focus({ preventScroll: true });
    }
  };
}
