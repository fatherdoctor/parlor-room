// What the provider says about one session: the read-only chips under the desktop composer, and the rows of the details
// dialog behind the three-dot menu, the one place for them on a phone. Both read this one model, so they never disagree.
// A provider detail appears only when the provider gives it, so Claude, Codex and Gemini sessions share one layout and
// differ only in which chips appear.
const FIELDS = [
  ["project", "Project"],
  ["branch", "Branch"],
  ["model", "Model"],
  ["effort", "Effort"],
  ["permission_mode", "Permissions"],
];
// The permission modes of Claude Code. The page shows any other word as it is.
const MODES = Object.freeze({
  default: "Asks first",
  acceptEdits: "Accepts edits",
  plan: "Plan",
  auto: "Auto",
  bypassPermissions: "Bypasses permissions",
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

// The latest snapshot's context wins over the session's configured one. The status dot shows the connection.
export function contextChips(session, state) {
  if (!session) return [];
  const context = { ...given(session.context), ...given(state?.context) };
  const mode = context.permission_mode;
  if (typeof mode === "string" && Object.hasOwn(MODES, mode)) context.permission_mode = MODES[mode];
  return FIELDS.map(([key, label]) => ({ key, label, value: shownValue(context[key]) })).filter(chip => chip.value);
}

export function detailRows(session, state, status) {
  return [
    ["Chat", session.label],
    ["Provider", session.provider ?? "Unknown"],
    ["Status", status],
    ["Messages", session.send ? "From this page" : "From the terminal only"],
    ["Approvals", session.approvals ? "On this page" : "In the terminal"],
    ...contextChips(session, state).map(chip => [chip.label, chip.value]),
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
