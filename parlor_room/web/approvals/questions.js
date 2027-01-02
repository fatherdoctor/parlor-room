import { textElement } from "../core/legacy-dom.js";

const types = ["choice", "choices", "text", "number", "integer", "boolean"];
const word = value => typeof value === "string" && value.trim() !== "";
const description = value => value === undefined || typeof value === "string";

export function knownFields(fields) {
  return Array.isArray(fields) && fields.length > 0 && fields.every(field => {
    if (!word(field?.name) || !word(field.label) || !types.includes(field.type)
      || typeof field.required !== "boolean" || !description(field.description)) return false;
    if (field.type !== "choice" && field.type !== "choices") return field.options === undefined;
    return Array.isArray(field.options) && field.options.length > 0
      && field.options.every(option => word(option?.value) && word(option.label) && description(option.description))
      && new Set(field.options.map(option => option.value)).size === field.options.length;
  }) && new Set(fields.map(field => field.name)).size === fields.length;
}

export function knownLink(link) {
  if (typeof link?.address !== "string" || !/^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$/.test(link.host)
    || typeof link.host !== "string" || /[\s\p{C}\\@]/u.test(link.address)) return false;
  try {
    const url = new URL(link.address);
    return /^https:\/\//i.test(link.address) && url.hostname === link.host;
  } catch {
    return false;
  }
}

// Source: https://github.com/fatherdoctor/ha_codex/blob/c2d381147c03/codex-cli-worker/web/assets/chat-thread.js
// Revision c2d381147c03, MIT. See notices/questions.txt for ranges and copyright.
// Keep the live controls with their chat and question, even while a different chat is visible.
const questionFields = new WeakMap();

function optionRow(type, name, label, description, checked) {
  const row = textElement("label", "", "question-option");
  const input = document.createElement("input");
  Object.assign(input, { type, name, checked });
  const words = textElement("span", label);
  if (description) words.append(textElement("span", description, "question-description"));
  row.append(input, words);
  return { row, input };
}

function questionField({ type, label, description, required, options, other, default: start, low, high }, name) {
  const group = textElement("fieldset", "", "question-field");
  group.append(textElement("legend", required ? `${label} (required)` : label));
  if (description) group.append(textElement("p", description, "question-description"));

  if (type === "choice" || type === "choices") {
    const many = type === "choices";
    const rows = options.map(option => optionRow(many ? "checkbox" : "radio", name, option.label,
      option.description, many ? Array.isArray(start) && start.includes(option.value) : start === option.value));
    group.append(...rows.map(({ row }) => row));
    if (many) return { group, read: () => {
      const values = options.filter((_, index) => rows[index].input.checked).map(option => option.value);
      return values.length ? values : undefined;
    } };
    if (other) {
      const custom = optionRow("radio", name, "Something else", "", typeof start?.other === "string");
      const input = textInput("text", start?.other);
      input.setAttribute("aria-label", `${label} — Something else`);
      input.addEventListener("input", () => { custom.input.checked = true; });
      group.append(custom.row, input);
      return { group, read: () => custom.input.checked ? { other: input.value }
        : options[rows.findIndex(({ input }) => input.checked)]?.value };
    }
    return { group, read: () => options[rows.findIndex(({ input }) => input.checked)]?.value };
  }

  if (type === "boolean") {
    const { row, input } = optionRow("checkbox", name, label, "", start === true);
    group.firstChild.classList.add("question-boolean-legend");
    group.append(row);
    return { group, read: () => input.checked };
  }
  const input = textInput(type, start);
  input.setAttribute("aria-label", label);
  if (low !== undefined) input.min = low;
  if (high !== undefined) input.max = high;
  group.append(input);
  return { group, read: () => {
    // A malformed number has an empty value in the DOM. Send null so the server can explain the error.
    if (input.validity.badInput) return null;
    if (input.value === "") return undefined;
    return type === "text" ? input.value : Number(input.value);
  } };
}

function textInput(type, start) {
  const input = textElement("input", "", "question-input");
  input.type = type === "text" ? "text" : "number";
  input.autocomplete = "off";
  if (type === "text") input.maxLength = 4000;
  if (type === "number") input.step = "any";
  input.value = start ?? "";
  input.addEventListener("keydown", event => { if (event.key === "Enter") event.preventDefault(); });
  return input;
}

let nextGroup = 0;

export function questionContent(state, id, fields) {
  let drafts = questionFields.get(state);
  if (!drafts) questionFields.set(state, drafts = new Map());
  const shape = JSON.stringify(fields);
  const previous = drafts.get(id);
  if (previous?.shape === shape) return previous;
  const box = textElement("div", "", "question-fields");
  const controls = fields.map(field => questionField(field, `question-option-${nextGroup += 1}`));
  box.append(...controls.map(({ group }) => group));
  const content = { shape, box, missedAt: 0, values: () => Object.fromEntries(fields.map(({ name }, index) =>
    [name, controls[index].read()])) };
  drafts.set(id, content);
  return content;
}

// One look at the helper can be slow: the snapshot of that look reports `pending: []` while the question is still
// open. A draft then stays for a short grace, so the card comes back with the answer the person typed. The draft
// goes only when a later look still finds the question gone after the grace. `missedAt` on a draft is the time of
// the first look that found the question gone, or 0 when the last look showed it.
const DRAFT_GRACE_MS = 5000;

export function forgetClosedQuestions(state, ids) {
  const drafts = questionFields.get(state);
  if (!drafts) return;
  const now = Date.now();
  for (const [id, content] of drafts) {
    if (ids.has(id)) content.missedAt = 0;
    else if (content.missedAt === 0) content.missedAt = now;
    else if (now - content.missedAt >= DRAFT_GRACE_MS) drafts.delete(id);
  }
}

export function forgetQuestion(state, id) {
  questionFields.get(state)?.delete(id);
}
