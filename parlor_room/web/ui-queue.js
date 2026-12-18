// The turn controls above the composer: the queue with its Edit and Remove actions, Stop and Run queued.
import { renderFooter } from "./ui-composer.js";
import { accessRequired, active, states } from "./ui-sessions.js";
import {
  element, message, queue, queueCount, queueEditNotice, queueEditor, queueEditSave, queueEditText, queueItems,
  request, runButton, sendButton, stopButton, textElement, turnControls,
} from "./ui-dom.js";

let queueEdit = null;

export function renderTurnControls(state) {
  const controls = state.controls || {};
  const queued = Array.isArray(controls.queued) ? controls.queued.filter(text => typeof text === "string") : [];
  if (state.submission && queued.length < 8 && !queued.includes(state.submission.preview)) {
    queued.push(state.submission.preview);
  }
  const count = queued.length;
  sendButton.title = controls.active || count ? "Queue message" : "Send message";
  const online = state.connection === "connected" && !state.controlPending;
  stopButton.hidden = typeof controls.stop !== "string";
  stopButton.disabled = !online;
  // As in the apps: Stop takes the send spot while a turn runs, and Send returns beside it
  // once there is a draft to queue.
  sendButton.hidden = !stopButton.hidden && !message.value.trim();
  runButton.hidden = typeof controls.run !== "string";
  runButton.disabled = !online;
  queue.hidden = count === 0;
  const label = `${count}${controls.more ? "+" : ""} queued`;
  if (queueCount.textContent !== label) queueCount.textContent = label;
  const entries = Array.isArray(controls.entries) ? controls.entries : [];
  const serialized = JSON.stringify([queued, entries.map(entry => entry.token), online]);
  if (queueItems.dataset.content !== serialized) {
    queueItems.dataset.content = serialized;
    queueItems.replaceChildren(...queued.map((text, index) => queuedRow(text, entries[index], state, online)));
  }
  turnControls.hidden = queue.hidden && runButton.hidden;
}

function queuedRow(text, entry, state, online) {
  const row = textElement("li", text);
  if (!entry || typeof entry.token !== "string" || entry.preview !== text) return row;
  const target = { token: entry.token, sessionId: active.id, generation: state.generation };
  const actions = textElement("div", "", "queue-actions");
  if (typeof entry.text === "string") {
    const edit = textElement("button", "Edit", "secondary");
    edit.type = "button";
    edit.disabled = !online;
    edit.addEventListener("click", () => {
      queueEdit = target;
      queueEditText.value = entry.text;
      queueEditNotice.textContent = "";
      queueEditor.showModal();
    });
    actions.append(edit);
  }
  const remove = textElement("button", "Remove", "secondary");
  remove.type = "button";
  remove.disabled = !online;
  remove.addEventListener("click", () => void controlTurn("delete", target));
  actions.append(remove);
  row.append(actions);
  return row;
}

async function controlTurn(action, target = null, text = null) {
  const session = active;
  if (!session || (target && session.id !== target.sessionId)) return false;
  const state = states.get(session.id);
  const token = target?.token ?? state.controls?.[action];
  const generation = target?.generation ?? state.generation;
  if (typeof token !== "string" || state.connection !== "connected" || state.controlPending) return false;
  state.controlPending = true;
  state.feedback = null;
  renderFooter();
  try {
    const body = { session: session.id, action, token, generation };
    if (action === "edit") body.text = text;
    await request("/api/control", body);
    const confirmed = { stop: "Stop requested.", run: "Queue start requested.",
      edit: "Queued message updated.", delete: "Queued message removed." };
    state.feedback = { text: confirmed[action], error: false };
    return true;
  } catch (error) {
    if (error.status === 401) {
      accessRequired();
      return false;
    }
    const reason = error.status === 422 ? error.message : target
      ? "The queued message may have changed or started. Check the queue."
      : "Codex did not confirm the action. Check the session.";
    state.feedback = { text: reason, error: true };
    if (action === "edit" && queueEdit === target) queueEditNotice.textContent = reason;
    return false;
  } finally {
    state.controlPending = false;
    if (active?.id === session.id) renderFooter();
  }
}

export function initQueue() {
  element("queue-edit-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (!queueEdit || !queueEditText.value.trim() || queueEditSave.disabled) return;
    queueEditSave.disabled = true;
    queueEditNotice.textContent = "";
    try {
      if (await controlTurn("edit", queueEdit, queueEditText.value)) queueEditor.close();
      else if (!queueEditNotice.textContent) queueEditNotice.textContent = "The edit could not be confirmed.";
    } finally {
      queueEditSave.disabled = false;
    }
  });
  element("queue-edit-cancel").addEventListener("click", () => queueEditor.close());
  queueEditor.addEventListener("close", () => { queueEdit = null; });
  stopButton.addEventListener("click", () => void controlTurn("stop"));
  runButton.addEventListener("click", () => void controlTurn("run"));
}
