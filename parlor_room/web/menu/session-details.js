// What the provider says about one session: the one quiet row of facts under the message box of a wide page, the short
// line in the message box of a phone, and the rows of the Connection details dialog. All read this one model, so they
// never disagree. A provider detail appears only when the provider gives it, so Claude, Codex and Gemini sessions share
// one layout and differ only in which facts appear.
const FIELDS = [
  ["project", "Project"],
  ["branch", "Branch"],
  ["model", "Model"],
  ["effort", "Effort"],
  ["permission_mode", "Permissions"],
];
// Where a fact stands in the row under the message box on a wide page: the work of the project at the left, the session
// itself at the right. Every other key of FIELDS stands at the right (menu/menu.css). A phone has no such row.
const AT_LEFT = ["project", "branch"];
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

// "claude-opus-5-6" is "Opus 5.6" where there is little room. A name of another form stays as it is.
function shortModel(name) {
  const [, family, major, minor] = name.match(/^claude-([a-z]+)-(\d{1,2})(?:-(\d{1,2}))?(?:-\d{8})?$/) ?? [];
  return family ? `${family[0].toUpperCase()}${family.slice(1)} ${major}${minor ? `.${minor}` : ""}` : name;
}

// The one line for a phone. The branch is last, because the end of a long line is cut.
export function phoneLine(chips) {
  const { model, effort, permission_mode: mode, branch } = Object.fromEntries(chips.map(chip => [chip.key, chip.value]));
  return [model && shortModel(model), effort, mode !== MODES.default && mode, branch].filter(Boolean).join(" · ");
}

// The row of the arrow is inside the form, and each draw of the form removes every node that Preact did not put there.
// So the line is a layer of the footer, over the empty left part of that row: the form is the last thing that a phone
// shows in the footer. The layer inherits the padding of the footer, so its corner is the corner of the form, also
// while somebody types. The two margins are the border and the padding of the form (composer/composer.css).
const PHONE_LINE_CSS = `
.phone-context { display: none; }
@media (max-width: 44rem) {
  .conversation-footer { position: relative; }
  .phone-context { display: flex; position: absolute; inset: auto 0 0; padding: inherit; pointer-events: none; }
  .phone-context button {
    display: block;
    max-inline-size: calc(100% - var(--tap) - 1.25rem);
    block-size: var(--tap);
    margin: 0 0 calc(.25rem + 1px) calc(.3rem + 1px);
    padding: 0 .4rem;
    overflow: hidden;
    background-color: transparent;
    color: var(--muted);
    font-size: .8125rem;
    font-weight: 400;
    text-align: start;
    text-overflow: ellipsis;
    white-space: nowrap;
    pointer-events: auto;
  }
}`;
const phoneLayers = new WeakMap();

function phoneLayer(list) {
  const doc = list.ownerDocument;
  // The styles come this way because the page allows no inline style. A browser without it keeps the details dialog.
  if (!doc.adoptedStyleSheets) return null;
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(PHONE_LINE_CSS);
  doc.adoptedStyleSheets = [...doc.adoptedStyleSheets, sheet];
  const layer = doc.createElement("div");
  layer.className = "phone-context";
  const button = doc.createElement("button");
  button.type = "button";
  button.setAttribute("aria-haspopup", "dialog");
  // The text field keeps the focus until the dialog opens, so nothing moves under the finger.
  button.addEventListener("mousedown", event => event.preventDefault());
  button.addEventListener("click", () => doc.getElementById("open-details").click());
  layer.append(button);
  list.after(layer);
  return layer;
}

function renderPhoneLine(list, text) {
  if (!phoneLayers.has(list)) {
    if (!text) return;
    phoneLayers.set(list, phoneLayer(list));
  }
  const layer = phoneLayers.get(list);
  if (!layer) return;
  layer.hidden = !text;
  layer.firstChild.textContent = text;
  layer.firstChild.setAttribute("aria-label", `Session details: ${text}`);
}

// Snapshots arrive every second; the list is rebuilt only when a fact changes, so a text selection survives.
export function renderContextChips(list, session, state) {
  const chips = contextChips(session, state);
  const key = JSON.stringify(chips);
  if (list.dataset.chips === key) return;
  list.dataset.chips = key;
  renderPhoneLine(list, phoneLine(chips));
  const doc = list.ownerDocument;
  list.replaceChildren(...chips.map(chip => {
    const item = doc.createElement("li");
    item.dataset.key = chip.key;
    // Which end of the row the fact stands on (menu/menu.css puts the first fact of the right end at that end).
    item.dataset.side = AT_LEFT.includes(chip.key) ? "start" : "end";
    item.title = `${chip.label}: ${chip.value}`;
    // The row shows a small line and the value; the words of the label reach a screen reader alone.
    const label = doc.createElement("span");
    label.className = "chip-label visually-hidden";
    label.textContent = chip.label;
    const value = doc.createElement("span");
    value.className = "chip-value";
    value.textContent = chip.value;
    item.append(label, value);
    return item;
  }));
  list.hidden = !chips.length;
}
