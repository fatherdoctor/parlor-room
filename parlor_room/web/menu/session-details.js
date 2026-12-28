// What the provider says about one session: the one quiet row of facts under the message box of a wide page, the short
// line in the message box of a phone, and the rows of the Connection details dialog. All read this one model, so they
// never disagree. A provider detail appears only when the provider gives it, so Claude, Codex and Gemini sessions share
// one layout and differ only in which facts appear.
// A fact is a button only while the session offers other values, or an answer waits to be seen (live-settings.js).
import {
  NOT_KNOWN, followSettings, openSettingList, permissionLabel, reportedContext, settingOpens, settingText,
} from "./live-settings.js";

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
// The line icon before each fact of that row, drawn on a grid of 16 by 16: a folder, a fork, a chip, a dial and a shield.
const ICONS = Object.freeze({
  project: "M2 4.5A1.5 1.5 0 0 1 3.5 3H6l1.5 2h5A1.5 1.5 0 0 1 14 6.5v5a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 11.5z",
  branch: "M3 3.5a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0-3 0M3 12.5a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0-3 0"
    + "M10 5.5a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0-3 0M4.5 5v6M11.5 7c0 2.5-7 1.5-7 4",
  model: "M4.5 4.5h7v7h-7zM6.5 4.5V2M9.5 4.5V2M6.5 14v-2.5M9.5 14v-2.5M4.5 6.5H2M4.5 9.5H2M14 6.5h-2.5M14 9.5h-2.5",
  effort: "M2.5 12a6 6 0 1 1 11 0M8 9.5l2.5-3",
  permission_mode: "M8 2l5 2v4c0 3-2 5-5 6c-3-1-5-3-5-6V4z",
});

// The latest snapshot's context wins over the session's configured one. The status dot shows the connection.
export function contextChips(session, state) {
  if (!session) return [];
  const context = reportedContext(session, state);
  context.permission_mode = permissionLabel(context.permission_mode, session.provider);
  return FIELDS.map(([key, label]) => ({ key, label, value: settingText(context[key]) })).filter(chip => chip.value);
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
  return [model && shortModel(model), effort, ![permissionLabel("default"), NOT_KNOWN].includes(mode) && mode, branch]
    .filter(Boolean).join(" · ");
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
  /* The "+" for a picture stands in the same corner. */
  .conversation-footer:has(.add-picture) .phone-context button {
    max-inline-size: calc(100% - 2 * var(--tap) - 1.5rem);
    margin-inline-start: calc(var(--tap) + .3rem + 1px);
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

// The page allows no inline style and no image from a `data:` address, so an icon is an SVG node with plain attributes.
function factIcon(doc, key) {
  const space = "http://www.w3.org/2000/svg";
  const icon = doc.createElementNS(space, "svg");
  const line = doc.createElementNS(space, "path");
  for (const [name, value] of [["class", "fact-icon"], ["viewBox", "0 0 16 16"], ["fill", "none"],
    ["stroke", "currentColor"], ["stroke-width", "1.25"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"],
    ["aria-hidden", "true"]]) icon.setAttribute(name, value);
  line.setAttribute("d", ICONS[key]);
  icon.append(line);
  return icon;
}

// The fact of a field after the list was built again, or what is near it when the session offers nothing there now. On a
// page that became narrow, that is the line in the message box. A hidden node does not take the focus.
export function focusChip(list, field) {
  const doc = list.ownerDocument;
  for (const node of [list.querySelector(`[data-key="${field}"] button`), list.querySelector("button"),
    phoneLayers.get(list)?.firstChild, doc.getElementById("open-menu")]) {
    node?.focus();
    if (node && doc.activeElement === node) return;
  }
}

// Snapshots arrive every second; the list is rebuilt only when a fact changes, so a text selection survives.
export function renderContextChips(list, session, state) {
  followSettings(session, state);
  const chips = contextChips(session, state).map(chip => ({ ...chip, offered: settingOpens(chip.key) }));
  const key = JSON.stringify(chips);
  if (list.dataset.chips === key) return;
  list.dataset.chips = key;
  renderPhoneLine(list, phoneLine(chips));
  const doc = list.ownerDocument;
  const focused = doc.activeElement && list.contains(doc.activeElement)
    ? doc.activeElement.closest("[data-key]")?.dataset.key : null;
  list.replaceChildren(...chips.map(chip => {
    const item = doc.createElement("li");
    item.dataset.key = chip.key;
    // Which end of the row the fact stands on (menu/menu.css puts the first fact of the right end at that end).
    item.dataset.side = AT_LEFT.includes(chip.key) ? "start" : "end";
    item.title = `${chip.label}: ${chip.value}`;
    // The row shows a small line icon and the value; the words of the label reach a screen reader alone.
    const label = doc.createElement("span");
    label.className = "chip-label visually-hidden";
    label.textContent = chip.label;
    const value = doc.createElement("span");
    value.className = "chip-value";
    value.textContent = chip.value;
    const icon = factIcon(doc, chip.key);
    if (chip.offered) {
      const button = doc.createElement("button");
      button.type = "button";
      button.setAttribute("aria-label", `${chip.label}: ${chip.value}. Change`);
      button.setAttribute("aria-haspopup", "menu");
      button.addEventListener("click", () => openSettingList(chip.key));
      button.append(icon, label, value);
      item.append(button);
    } else {
      item.append(icon, label, value);
    }
    return item;
  }));
  list.hidden = !chips.length;
  if (focused) focusChip(list, focused);
}
