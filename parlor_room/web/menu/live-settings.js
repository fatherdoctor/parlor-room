// The model and the permission mode of the open session, where the session itself offers other values. The page asks
// for a change and shows a new value only when a snapshot has it. The server checks each change again.
import { can } from "../core/me.js";
import { createSlice, getState, subscribe, useStore } from "../core/store.js";
import { html, useLayoutEffect, useRef } from "../vendor/preact-htm.js";

export const LABELS = Object.freeze({ model: "Model", permission_mode: "Permissions" });
const MODES = Object.freeze({
  default: "Asks first",
  acceptEdits: "Accepts edits",
  plan: "Plan",
  auto: "Auto",
  bypassPermissions: "Bypasses permissions",
  ":read-only": "Read only",
  ":workspace": "Workspace",
  ":danger-full-access": "Full access",
});
// The value of permissions that the session offers to change but does not report.
export const NOT_KNOWN = "Not known";
const WAIT = "Wait until the agent finishes.";
const ASKED = "Asked the session. Waiting for its answer.";
const CHANGED = "The choices changed. Look again.";
const NOT_CONFIRMED = "The change was not confirmed.";
const ANSWERS = new Map([
  ["busy", WAIT],
  ["gone", CHANGED],
  ["refused", "The change was not made."],
]);
const TAKEN = `${NOT_KNOWN}. The session took the change.`;

const NOW = "Now: ";

const REPORT_MS = 15000;

const name = "ui.liveSettings";
// `late` has the choice of each field whose change nobody confirmed, for as long as its line stands.
const empty = {
  session: null, working: false, fields: {}, open: null, above: false, question: null, notices: {}, late: {}, waiting: null,
};
const slice = createSlice(name, empty);
export const settingsState = state => state[name];
const current = () => settingsState(getState());
// Asks the server. Until a module connects one, the page offers nothing.
let sender;
let followedSession;
let followedState;

function record(value) {
  return value && typeof value === "object" && !Array.isArray(value);
}

export function settingText(value) {
  if (typeof value !== "string") return null;
  const text = value.replace(/\s+/g, " ").trim();
  return text && text.length <= 120 ? text : null;
}

// A label or a line of an offer in plain text, or null.
function offeredText(value) {
  const text = settingText(value);
  return text && !/[\u0000-\u001f\u007f-\u009f]/.test(text) ? text : null;
}

export function reportedContext(session, state) {
  const context = {
    ...(record(session?.context) ? session.context : {}),
    ...(record(state?.context) ? state.context : {}),
  };
  // Next to an offer only the snapshot counts: a session that no longer knows its permissions leaves them out.
  if (offerOf(state, "permission_mode")) {
    context.permission_mode = settingText(state.context?.permission_mode) ?? NOT_KNOWN;
  }
  if (record(state?.context)) {
    context.model = settingText(state.context?.model);
  }
  return context;
}

// The names of Codex itself start with ":". Another one is a user's own, also when it is a word of another agent.
export function permissionLabel(mode, provider) {
  if (typeof mode !== "string" || !Object.hasOwn(MODES, mode)) return mode;
  return provider === "codex" && !mode.startsWith(":") ? mode : MODES[mode];
}

// `send({ session, field, offer, choice, confirmed })` promises "sent", "busy", "gone" or "refused".
// Anything else is no answer.
export function connectSettings(send) {
  sender = typeof send === "function" ? send : null;
  followSettings(followedSession, followedState);
}

// The offer of a snapshot when it is whole, or null: a part of a damaged one could hide a choice.
export function offerOf(state, field) {
  if (!sender || !can("write") || state?.connection !== "connected" || !Object.hasOwn(LABELS, field)) return null;
  if (!record(state.settingOffers) || !Object.hasOwn(state.settingOffers, field)) return null;
  const offer = state.settingOffers[field];
  if (!record(offer) || typeof offer.id !== "string" || !offer.id.trim()) return null;
  if (!Array.isArray(offer.choices) || !offer.choices.length || offer.choices.length > 100) return null;

  const ids = new Set();
  const choices = [];
  for (const choice of offer.choices) {
    if (!record(choice) || typeof choice.id !== "string" || !choice.id.trim() || ids.has(choice.id)) return null;
    const label = offeredText(choice.label);
    if (!label) return null;
    ids.add(choice.id);
    choices.push({
      id: choice.id,
      label,
      // What a permission means. The list does without words that are missing or damaged.
      about: field === "permission_mode" ? offeredText(choice.description) : null,
      // Without the word a permission counts as full access.
      full_access: field === "permission_mode" ? choice.full_access !== false : choice.full_access === true,
      // And as wider than the one of now.
      wider: field === "permission_mode" && choice.wider !== false,
      // The session's own words for what a change to it means.
      warning: field === "permission_mode" ? offeredText(choice.warning) : null,
    });
  }
  return { id: offer.id, choices };
}

// The line of a field. Another line ends the offer to try an unconfirmed change again.
function withNotice(ui, field, text, late = text === ui.notices[field] ? ui.late[field] : undefined) {
  return { ...ui, notices: { ...ui.notices, [field]: text }, late: { ...ui.late, [field]: late } };
}

const isKnown = ({ raw, value }) => Boolean(value) && raw !== NOT_KNOWN;

// The line after a change to `choice` that no report confirmed in time, or whose request got no answer: what the last
// snapshot says of the field. Without an answer (`unanswered`) the page does not say that the session took the change.
function withLate(ui, field, choice) {
  const reported = ui.fields[field];
  if (isKnown(reported)) {
    const now = currentChoice({ ...reported, offer: reported.offer ?? { choices: [choice] } });
    return now?.id === choice.id ? withNotice(ui, field, `${NOW}${reported.value}`)
      : withNotice(ui, field, `Still ${reported.value}. ${NOT_CONFIRMED}`, choice);
  }
  return field === "permission_mode" && !choice.unanswered ? withNotice(ui, field, TAKEN)
    : withNotice(ui, field, `${NOT_KNOWN}. ${NOT_CONFIRMED}`, choice);
}

function sameChoice(choice, other) {
  return choice?.id === other.id && choice.label === other.label && choice.full_access === other.full_access
    && choice.wider === other.wider && choice.warning === other.warning;
}

// The only permissions with an order that is known.
const ORDERED = [":read-only", ":workspace", ":danger-full-access"];
export const WIDER = "Wider than now.";
// Where one of the two is not one of the built-in permissions, no order is known, so the page says only that the
// access may grow. It keeps the words "Wider than now." for a change the code can measure.
const BROADER = "May give broader access.";
// The permissions of now may be unknown; the same sentence then keeps that fact beside the words of the change.
const UNKNOWN_NOW = "May give broader access: the present permissions are not known.";

// What a choice of permissions is next to the one of now, or nothing for a narrower one.
export function widerWords(choice, reported) {
  if (!choice.wider) return "";
  if (reported.raw === NOT_KNOWN) return UNKNOWN_NOW;
  return ORDERED.includes(choice.id) && ORDERED.includes(reported.raw) ? WIDER : BROADER;
}

// Called with each snapshot. A null session is a sign-out.
export function followSettings(session, state) {
  followedSession = session;
  followedState = state;
  if (!session) {
    slice.update(() => empty);
    return;
  }
  const context = reportedContext(session, state);
  const fields = Object.fromEntries(Object.keys(LABELS).map(field => {
    const raw = typeof context[field] === "string" ? context[field] : null;
    const value = settingText(field === "permission_mode" ? permissionLabel(raw, session.provider) : raw);
    return [field, { offer: offerOf(state, field), value, raw }];
  }));
  const working = Boolean(state?.controls?.active || state?.status === "Working" ||
    state?.status?.startsWith("The session is busy.") || state?.pending?.length);

  slice.update(previous => {
    if (previous.session !== session.id) return { ...empty, session: session.id, fields, working };
    const sameFields = JSON.stringify(previous.fields) === JSON.stringify(fields);
    if (sameFields && previous.working === working) return previous;
    let next = { ...previous, fields: sameFields ? previous.fields : fields, working };
    const { question, open, above, waiting } = next;
    // The answer in the open list was on the screen until now, when the busy line covers it: it does not come again.
    // An unconfirmed change does: it can still be tried again.
    if (open && !waiting && working && !previous.working && !next.late[open]) next = withNotice(next, open, "");
    const offer = fields[open]?.offer;
    const kept = offer?.id === question?.offer && offer?.choices.some(choice => sameChoice(choice, question?.choice));
    if (question && !kept) {
      next = withNotice({ ...next, question: null, open: above && offer ? open : null }, open, CHANGED);
    } else if (open && !offer && !(above && (waiting?.field === open || next.notices[open]))) {
      // The list above a label stays for the answer to a change, also without choices: nothing else on the page has it.
      next = { ...next, open: null };
    }
    // A report that came after the wait, of this change or of one from another device.
    for (const field of Object.keys(LABELS)) {
      const { raw, value } = fields[field];
      const before = previous.fields[field];
      if (raw === before.raw && value === before.value) continue;
      if (!next.late[field] && next.notices[field] !== TAKEN && !next.notices[field]?.startsWith(NOW)) continue;
      next = isKnown(fields[field]) ? withNotice(next, field, `${NOW}${value}`)
        : next.late[field] ? withLate(next, field, next.late[field]) : withNotice(next, field, NOT_KNOWN);
    }
    if (waiting) {
      const { raw, value } = fields[waiting.field];
      const reported = fields[waiting.field];
      if (isKnown(reported) && (raw !== waiting.raw || value !== waiting.value)
          && currentChoice({ ...reported, offer: reported.offer ?? { choices: [waiting.choice] } })?.id === waiting.choice.id) {
        const close = next.open === waiting.field;
        next = withNotice({
          ...next, waiting: null, open: close ? null : next.open, question: close ? null : next.question,
        }, waiting.field, `${NOW}${value}`);
      }
    }
    if (previous.working && !working && !next.waiting) {
      next = { ...next, notices: Object.fromEntries(Object.entries(next.notices).filter(([, text]) => text !== WAIT)) };
    }
    return next;
  });
}

// A capability update can arrive between snapshots.
let writable = can("write");
subscribe(() => {
  const allowed = can("write");
  if (allowed === writable) return;
  writable = allowed;
  followSettings(followedSession, followedState);
});

// Opens the details dialog. `field` is what a tap on the phone bar asked for: the chat and its offer are checked again
// here, and the list opens when it still stands. A choice or a question never goes along to another chat.
export function startSettingsDetails(session, state, field) {
  followSettings(session, state);
  slice.update(ui => {
    if (field && Object.hasOwn(LABELS, field) && ui.fields[field]?.offer) {
      return withNotice({ ...ui, open: field, above: false, question: null }, field, unseen(ui, field));
    }
    return ui.open || ui.above || ui.question ? { ...ui, open: null, above: false, question: null } : ui;
  });
}

// Whether a press on a label has something to show: choices, or the answer to a change that nobody saw yet.
export function settingOpens(field) {
  const ui = current();
  return Boolean(ui.fields[field]?.offer || ui.waiting?.field === field || unseen(ui, field));
}

function unseen(ui, field) {
  const text = ui.notices[field];
  return text && text !== CHANGED && !text.startsWith(NOW) ? text : "";
}

// The list above a label (setting-list.js). An answer that came while the list was closed shows when it opens again.
export function openSettingList(field) {
  slice.update(ui => {
    if (!settingOpens(field)) return ui;
    return withNotice({ ...ui, open: field, above: true, question: null }, field, unseen(ui, field));
  });
}

export function closeSettingList(field) {
  slice.update(ui => {
    if (!ui.above || ui.open !== field) return ui;
    const closed = { ...ui, open: null, question: null };
    return ui.waiting?.field === field ? closed : withNotice(closed, field, hidden(ui, field));
  });
}

// The answer that another line covers in the open list. Nobody saw it, so it stays for the next time.
function hidden(ui, field) {
  return noteText(ui, field) === ui.notices[field] ? "" : unseen(ui, field);
}

export function cancelQuestion(question) {
  slice.update(ui => ui.question === question ? { ...ui, question: null } : ui);
}

function noteText(ui, field) {
  const waiting = ui.waiting?.field;
  return ui.working && waiting !== field ? WAIT : waiting ? ASKED : ui.notices[field];
}

// "Try again" beside the line of a change that nobody confirmed, while the session takes one.
function againButton(ui, field) {
  if (!ui.late[field] || !ui.fields[field]?.offer || ui.working || ui.waiting) return null;
  return html`<button type="button" onClick=${() => tryAgain(ui.session, field)}>Try again</button>`;
}

// The line below the choices, with its button when it has one, and whether the choices are off.
export function settingNote(ui, field) {
  const again = againButton(ui, field);
  return {
    note: again ? html`${noteText(ui, field)} ${again}` : noteText(ui, field),
    disabled: ui.working || Boolean(ui.waiting),
  };
}

// The session can report the ID of a choice or its label.
export function currentChoice({ offer, raw, value }) {
  return offer.choices.find(choice => choice.id === raw) ?? offer.choices.find(choice => choice.label === value);
}

// Does nothing when the session reported a value meanwhile, or another chat is open.
function finish(request, text) {
  slice.update(ui => ui.waiting === request ? withNotice({ ...ui, waiting: null }, request.field, text) : ui);
}

async function ask(session, field, offer, choice, confirmed, reported) {
  const send = sender;
  const request = { field, choice, raw: reported.raw, value: reported.value };
  slice.update(ui => withNotice({ ...ui, question: null, waiting: request }, field, ASKED));

  let answer;
  try {
    answer = await send({ session, field, offer, choice: choice.id, confirmed });
  } catch {
    answer = undefined;
  }
  if (answer === "sent" && request.raw === NOT_KNOWN) finish(request, TAKEN); // No report may ever come.
  else if (answer === "sent") setTimeout(() => finishLate(request), REPORT_MS);
  else if (ANSWERS.has(answer)) finish(request, ANSWERS.get(answer));
  else finishLate(request, { ...choice, unanswered: true }); // The change may have arrived: a later report still counts.
}

// Each snapshot of the wait was a new read of the value, so the last one is what is known now.
function finishLate(request, choice = request.choice) {
  slice.update(ui => ui.waiting === request ? withLate({ ...ui, waiting: null }, request.field, choice) : ui);
}

// Each change of the permissions, also to narrower ones, and full access. The server refuses these without the answer.
const needsQuestion = (field, choice) => field === "permission_mode" || choice.full_access;

// A press on "Try again". It takes the choices of now, and a change that needs its question asks it again.
export function tryAgain(session, field) {
  const ui = current();
  const reported = ui.fields[field];
  const wanted = ui.late[field];
  if (ui.session !== session || !wanted || !reported?.offer || ui.working || ui.waiting) return;
  const { id, choices } = reported.offer;
  const choice = choices.find(item => item.id === wanted.id);
  if (!choice) {
    slice.update(now => withNotice(now, field, CHANGED));
  } else if (choice === currentChoice(reported)) {
    slice.update(now => withNotice(now, field, `${NOW}${reported.value}`));
  } else if (needsQuestion(field, choice)) {
    slice.update(now => withNotice({
      ...now, open: field, above: now.above && now.open === field, question: { offer: id, choice },
    }, field, ""));
  } else {
    void ask(session, field, id, choice, false, reported);
  }
}

export function choose(session, field, offerId, choice, confirmed, event) {
  const ui = current();
  const reported = ui.fields[field];
  const offer = reported?.offer;
  if (ui.session !== session || ui.open !== field || ui.working || ui.waiting || offer?.id !== offerId) return;
  const latest = offer.choices.find(item => sameChoice(item, choice));
  if (!latest || latest === currentChoice(reported)) return;

  if (confirmed) {
    if (event.detail > 1 || ui.question?.offer !== offerId || !sameChoice(ui.question.choice, latest)) return;
  } else if (needsQuestion(field, latest)) {
    slice.update(now => withNotice({ ...now, question: { offer: offerId, choice: latest } }, field, ""));
    return;
  }
  void ask(session, field, offerId, latest, confirmed, reported);
}

function showList(session, field) {
  slice.update(ui => {
    if (ui.session !== session || !ui.fields[field]?.offer) return ui;
    return withNotice({ ...ui, open: ui.open === field ? null : field, question: null }, field,
      ui.waiting?.field === field ? ASKED : ui.open === field ? hidden(ui, field) : "");
  });
}

export function SettingValue({ session, field, value, short }) {
  const ui = useStore(state => state[name]);
  const own = ui.session === session;
  const reported = own ? ui.fields[field] : null;
  const told = reported?.value ?? String(value);
  // The phone bar shows a known model name short; the dialog shows it the same way, also when the session reports a
  // new one. A name of another form stays as it is.
  const shown = short ? short(told) : told;
  const offer = reported?.offer;
  const open = Boolean(offer && ui.open === field && !ui.above);
  const question = open ? ui.question : null;
  const notice = own ? ui.notices[field] : "";
  const note = open ? noteText(ui, field) : notice;
  const disabled = open && (ui.working || Boolean(ui.waiting));
  const again = own ? againButton(ui, field) : null;
  // A line that is there from the first draw is not announced, so the choices that are off name it.
  const noteId = `setting-note-${field}`;
  const label = LABELS[field];
  const wrapper = useRef();
  const trigger = useRef();
  const cancel = useRef();
  const wasInteractive = useRef(false);
  if (offer || notice) wasInteractive.current = true;
  const focused = wrapper.current?.contains(document.activeElement) ? document.activeElement : null;

  useLayoutEffect(() => {
    if (focused && !wrapper.current?.contains(focused)) (cancel.current ?? trigger.current ?? wrapper.current)?.focus();
  });
  useLayoutEffect(() => {
    if (question) cancel.current?.focus();
  }, [question]);

  if (!wasInteractive.current) return shown;

  function escape(event) {
    if (event.key !== "Escape" || !open) return;
    event.preventDefault();
    event.stopPropagation();
    trigger.current?.focus();
    slice.update(now => ({ ...now, open: null, question: null }));
  }
  function cancelHere() {
    trigger.current?.focus();
    cancelQuestion(question);
  }

  const choice = question?.choice;
  const prompt = choice?.warning ? `${choice.warning} Change to ${choice.label}?` : choice?.full_access
    ? `Full access: the agent can then do everything without asking you. Change to ${choice.label}?`
    : choice && `${widerWords(choice, reported)} Change the permissions to ${choice.label}?`.trim();
  return html`
    <div class="live-setting" data-field=${field} tabindex="-1" ref=${wrapper} onKeyDown=${escape}>
      ${offer ? html`
        <button type="button" ref=${trigger} aria-expanded=${String(open)} aria-label=${`${label}: ${shown}. Change`}
                aria-describedby=${open && disabled ? noteId : undefined}
                onClick=${() => showList(session, field)}>${shown}</button>` : shown}
      ${open && (question ? html`
        <div class="live-setting-options" role="group" aria-label=${`Confirm ${label.toLowerCase()} change`}>
          <p class=${choice.full_access ? "live-setting-warning" : ""}>${prompt}</p>
          <button type="button" ref=${cancel} onClick=${cancelHere}>Cancel</button>
          <button type="button" aria-disabled=${String(disabled)}
                  aria-describedby=${disabled ? noteId : undefined}
                  onClick=${event => choose(session, field, question.offer, choice, true, event)}>
            ${`Change to ${choice.label}`}
          </button>
        </div>` : html`
        <div class="live-setting-options" role="group" aria-label=${`${label} choices`}>
          ${offer.choices.map(item => html`
            <button key=${item.id} type="button" aria-current=${item === currentChoice(reported) ? "true" : undefined}
                    aria-disabled=${String(disabled)}
                    aria-describedby=${disabled ? noteId : undefined}
                    onClick=${event => choose(session, field, offer.id, item, false, event)}>
              <span>${item.label}</span>${item.wider && html` <small>${widerWords(item, reported)}</small>`}
            </button>`)}
        </div>`)}
      <p role="status" id=${noteId}>${note}</p>
      ${again}
    </div>`;
}
