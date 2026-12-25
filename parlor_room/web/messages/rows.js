// The rows of a session's transcript: a message, or one line for everything between two messages.
import { showToolSteps } from "../settings/settings.js";
import { html, render } from "../vendor/preact-htm.js";
import { activityWords } from "./activity.js";
import { Markdown, MessageRow, rowTime } from "./row.js";
import { elapsedLabel, helperCount, isStep, isToolStep, peerResults, runningTool, shownChips, stepFailed, stepParts, stepSeconds } from "./transcript-view.js";

const PEER_TITLES = { sent: "Sent a message", received: "Message from a colleague" };

function ActivityItem({ item }) {
  const detail = isToolStep(item);
  const title = item.kind === "peer" ? PEER_TITLES[item.direction] ?? "Message from another session"
    : detail && typeof item.summary === "string" && item.summary !== item.text ? item.summary : "";
  return html`
    <div class=${`activity-item${stepFailed(item) ? " activity-failed" : ""}`}
      data-activity-id=${String(item.id)}>
      ${title !== "" && html`<p class="activity-title">${title}</p>`}
      <${Markdown} text=${typeof item.text === "string" ? item.text : ""} literal=${detail} />
    </div>
  `;
}

// The one line for all steps between two bubbles. It has both of its texts from the start: while the agent works, the
// page shows the second one (showWork in ui-messages.js), so the line turns into the finished one in its place.
// `helpers` is the number of helper calls that run now; it stands at the end of the working words.
function ActivityRow({ items, folded, seconds, open, helpers = 0 }) {
  const tool = runningTool(items);
  const doneWords = parts => parts.join(" · ");
  const running = helpers > 0 ? `${helpers} helper ${helpers === 1 ? "call" : "calls"} running` : null;
  const nowWords = ([first, ...rest]) => [...(tool ? [tool] : []), first.replace(/^(Ran|Sent|Got) /, word => word.toLowerCase()),
    ...rest, ...(running ? [running] : [])].join(" · ");
  const parts = stepParts(items, folded), whole = stepParts(items, folded, true);
  // A line that is shortened for the eye has its whole words for a screen reader.
  const short = doneWords(parts) !== doneWords(whole) ? "true" : undefined;
  return html`
    <details class=${`activity${items.some(stepFailed) ? " failed" : ""}`} open=${open}>
      <summary>
        <span class="activity-caret" aria-hidden="true"></span>
        ${rowTime(items[0])}
        <span class="row-meta activity-done" aria-hidden=${short}>${doneWords(parts)}</span>
        ${short && html`<span class="visually-hidden heard-done">${doneWords(whole)}</span>`}
        ${seconds > 0 && html`<span class="row-meta activity-time">· ${seconds < 600 ? elapsedLabel(seconds) : elapsedLabel(seconds).replace(/ \d+s$/, "")}</span>`}
        <span class="row-meta activity-now" aria-hidden=${short} title=${activityWords(items)}><b>Working</b> · ${nowWords(parts)}</span>
        ${short && html`<span class="visually-hidden heard-now">Working · ${nowWords(whole)}</span>`}
        <span class="row-meta activity-clock"></span>
      </summary>
      <div class="activity-body">
        ${items.map(item => html`<${ActivityItem} item=${item} />`)}
      </div>
    </details>
  `;
}

// The chip below the last reply of a finished turn: one quiet line of plain text, and the files of its diff when it
// is open. It is a details of its own, so the keyboard works as on a line of steps, and `openChips` keeps a chip the
// reader opened when the row is drawn again.
function DiffChip({ chip, open }) {
  const sides = (added, removed) => [added > 0 && `+${added}`, removed > 0 && `−${removed}`].filter(Boolean).join(" ");
  return html`
    <details class="turn-diff" data-reply-id=${chip.replyId} open=${open}>
      <summary>
        <span class="activity-caret" aria-hidden="true"></span>
        <span class="row-meta activity-done">Diff ${sides(chip.added, chip.removed)}</span>
      </summary>
      <div class="diff-body">
        ${chip.files.map(file => html`<p class="diff-file" title=${file.path}>${[file.path.split("/").slice(-2).join("/"), sides(file.added, file.removed)].filter(Boolean).join(" ")}</p>`)}
      </div>
    </details>
  `;
}

// A line the reader opened or closed stays so when it is built again.
function startsOpen(items, activityStates) {
  const saved = items.map(item => activityStates.get(String(item.id))).filter(open => open !== undefined);
  return saved.length ? saved.includes(true) : showToolSteps && items.some(isToolStep);
}

// Each row is a Preact root of its own, and the caller puts its node into the list. The list itself is not a root:
// modules that are not converted yet replace its content directly (no access, first setup), and a root there would
// then redraw rows that are no longer in the page.
function draw(row) {
  const host = document.createElement("div");
  render(row, host);
  return host.firstChild;
}

// The rows of `items` from the index `from` on. The items before it say what the first new row belongs to. `state` is
// the view: it says whether the last group may show its chip now, which chips the reader opened, and how many helper
// calls run on the live line of steps. Without it the last group shows no chip and no helper is counted, while an
// earlier proven group still shows its chip.
export function eventRows(items, activityStates = new Map(), from = 0, state = {}) {
  // A picture that the agent shows is a bubble and no step, so it ends a line of steps.
  if (items.some(item => item.kind === "picture")) {
    items = items.map(item => item.kind === "picture" ? { ...item, role: "assistant" } : item);
  }
  const rows = [];
  const paired = peerResults(items);
  const folded = new Set(paired.values());
  const turnStart = items.findLastIndex(item => item.role === "user" && item.kind !== "peer");
  // The messages of the outbox stand last. They are not confirmed, so they neither start nor end a turn.
  const outboxIds = new Set((state.outbox ?? []).map(copy => copy.id));
  const confirmed = outboxIds.size ? items.filter(item => !outboxIds.has(item.id)) : items;
  const chips = shownChips(state, confirmed);
  const openChips = state.openChips ?? new Set();
  // The number of helpers stands on the live line of steps, which is the last one only when a step is last.
  const helpers = items.length > from && isStep(items.at(-1)) ? helperCount(state) : 0;
  for (let index = from; index < items.length;) {
    if (!isStep(items[index])) {
      const row = draw(html`<${MessageRow} item=${items[index]} />`);
      // Belongs to the list, not to the message: renderEvents changes it when a later user message arrives.
      row.dataset.currentTurn = String(index++ >= turnStart);
      rows.push(row);
      const chip = chips.get(index - 1);
      if (chip) {
        const mark = draw(html`<${DiffChip} chip=${chip} open=${openChips.has(chip.replyId)} />`);
        // A chip that the reader opened stays open when it is drawn again, by the way of an open line of steps.
        mark.addEventListener("toggle", () => {
          const kept = state.openChips ?? (state.openChips = new Set());
          if (mark.open) kept.add(chip.replyId); else kept.delete(chip.replyId);
        });
        rows.push(mark);
      }
      continue;
    }
    const before = items[index - 1], group = [];
    for (; items[index] && isStep(items[index]); index++) {
      const item = items[index];
      // The result of a sent message stands below it, also when a bubble came between them.
      if (!folded.has(item)) group.push(item, ...(paired.has(item) ? [paired.get(item)] : []));
    }
    if (group.length) {
      rows.push(draw(html`<${ActivityRow} items=${group} folded=${folded} open=${startsOpen(group, activityStates)}
        seconds=${stepSeconds(before, group, items[index])} helpers=${index === items.length ? helpers : 0} />`));
    }
  }
  return rows;
}
