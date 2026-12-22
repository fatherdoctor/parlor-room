// What the page shows about one session: the read-only chips under the desktop composer and the rows of the
// Connection details dialog. Both read this one model, so they never disagree. A provider detail appears only
// when the provider gives it, so Claude, Codex and Gemini sessions share one layout and differ only in which
// chips appear.
const FIELDS = [
  ["project", "Project"],
  ["connection", "Connection"],
  ["branch", "Branch"],
  ["model", "Model"],
  ["effort", "Effort"],
  ["permission_mode", "Permissions"],
];
const CONNECTION = Object.freeze({
  connected: "Connected",
  connecting: "Connecting",
  stalled: "Waiting for updates",
  disconnected: "Offline",
});
const MAX_VALUE = 120;

// A provider value is shown only as short plain text; anything else is left out rather than cut.
function shownValue(value) {
  if (typeof value !== "string") return null;
  const text = value.replace(/\s+/g, " ").trim();
  return text && text.length <= MAX_VALUE ? text : null;
}

function given(source) {
  return source && typeof source === "object" && !Array.isArray(source) ? source : {};
}

function connectionLabel(session, state) {
  const label = Object.hasOwn(CONNECTION, state?.connection) ? CONNECTION[state.connection] : CONNECTION.connecting;
  return session.send ? label : `${label}, read only`;
}

// The latest snapshot's context wins over the session's configured one. The page alone knows the connection.
export function contextChips(session, state) {
  if (!session) return [];
  const context = { ...given(session.context), ...given(state?.context), connection: connectionLabel(session, state) };
  return FIELDS.map(([key, label]) => ({ key, label, value: shownValue(context[key]) })).filter(chip => chip.value);
}

export function detailRows(session, state, status) {
  return [
    ["Chat", session.label],
    ["Provider", session.provider ?? "Unknown"],
    ["Status", status],
    ["Messages", session.send ? "From this page" : "From the terminal only"],
    ["Approvals", session.approvals ? "On this page" : "In the terminal"],
    ...contextChips(session, state).filter(chip => chip.key !== "connection").map(chip => [chip.label, chip.value]),
  ];
}

// Snapshots arrive every second; the list is rebuilt only when a chip changes, so a text selection survives.
export function renderContextChips(list, session, state) {
  const chips = contextChips(session, state);
  const key = JSON.stringify(chips);
  if (list.dataset.chips === key) return;
  list.dataset.chips = key;
  const doc = list.ownerDocument;
  list.replaceChildren(...chips.map(chip => {
    const item = doc.createElement("li");
    item.dataset.key = chip.key;
    item.title = `${chip.label}: ${chip.value}`;
    const label = doc.createElement("span");
    label.className = "chip-label";
    label.textContent = chip.label;
    const value = doc.createElement("span");
    value.className = "chip-value";
    value.textContent = chip.value;
    item.append(label, value);
    return item;
  }));
  list.hidden = !chips.length;
}
