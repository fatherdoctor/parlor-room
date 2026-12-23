// The model and the permission mode of the open session, where the session itself offers other values. The page asks
// for a change and shows a new value only when a snapshot has it. The server checks each change again.
import { can } from "../core/me.js";
import { createSlice, getState, subscribe, useStore } from "../core/store.js";
import { html, useLayoutEffect, useRef } from "../vendor/preact-htm.js";

const LABELS = Object.freeze({ model: "Model", permission_mode: "Permissions" });
const MODES = Object.freeze({
  default: "Asks first",
  acceptEdits: "Accepts edits",
  plan: "Plan",
  auto: "Auto",
  bypassPermissions: "Bypasses permissions",
});
const WAIT = "Wait until the agent finishes.";
const ASKED = "Asked the session. Waiting for its answer.";
const CHANGED = "The choices changed. Look again.";
const TIMEOUT = "The session did not report a change. Look in the terminal.";
const ANSWERS = new Map([
  ["busy", WAIT],
  ["refused", "The session refused the change."],
]);
const UNKNOWN = "No answer. Look at the value here or in the terminal.";

const REPORT_MS = 15000;

const name = "ui.liveSettings";
const empty = {
  session: null, working: false, fields: {}, open: null, question: null, notices: {}, waiting: null,
};
const slice = createSlice(name, empty);
const current = () => getState()[name];
// Asks the server. Until a module connects one, the page offers nothing.
let sender;
let followedSession;
let followedState;
let nextOpen; // The field of the chip that was pressed.

function record(value) {
  return value && typeof value === "object" && !Array.isArray(value);
}

export function settingText(value) {
  if (typeof value !== "string") return null;
  const text = value.replace(/\s+/g, " ").trim();
  return text && text.length <= 120 ? text : null;
}

export function reportedContext(session, state) {
  return {
    ...(record(session?.context) ? session.context : {}),
    ...(record(state?.context) ? state.context : {}),
  };
}

export function permissionLabel(mode) {
  return typeof mode === "string" && Object.hasOwn(MODES, mode) ? MODES[mode] : mode;
}

// `send({ session, field, offer, choice, confirmed })` promises "sent", "busy" or "refused". Anything else
// is no answer.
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
    const label = settingText(choice.label);
    if (!label || Array.from(label).some(char => char.charCodeAt(0) < 32 ||
      (char.charCodeAt(0) >= 127 && char.charCodeAt(0) <= 159))) return null;
    ids.add(choice.id);
    choices.push({
      id: choice.id,
      label,
      // Without the word a permission counts as full access.
      full_access: field === "permission_mode" ? choice.full_access !== false : choice.full_access === true,
    });
  }
  return { id: offer.id, choices };
}

function withNotice(ui, field, text) {
  return { ...ui, notices: { ...ui.notices, [field]: text } };
}

function sameChoice(choice, other) {
  return choice?.id === other.id && choice.label === other.label && choice.full_access === other.full_access;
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
    const value = settingText(field === "permission_mode" ? permissionLabel(raw) : raw);
    return [field, { offer: offerOf(state, field), value, raw }];
  }));
  const working = Boolean(state?.controls?.active || state?.status === "Working" ||
    state?.status?.startsWith("The session is busy.") || state?.pending?.length);

  slice.update(previous => {
    if (previous.session !== session.id) return { ...empty, session: session.id, fields, working };
    const sameFields = JSON.stringify(previous.fields) === JSON.stringify(fields);
    if (sameFields && previous.working === working) return previous;
    let next = { ...previous, fields: sameFields ? previous.fields : fields, working };
    const { question, open, waiting } = next;
    const offer = fields[open]?.offer;
    const kept = offer?.id === question?.offer && offer?.choices.some(choice => sameChoice(choice, question?.choice));
    if (question && !kept) {
      next = withNotice({ ...next, question: null, open: null }, open, CHANGED);
    } else if (open && !offer) {
      next = { ...next, open: null };
    }
    if (waiting) {
      const { field, raw, value } = fields[waiting.field];
      if (value && (raw !== waiting.raw || value !== waiting.value)) {
        const close = next.open === waiting.field;
        next = withNotice({
          ...next, waiting: null, open: close ? null : next.open, question: close ? null : next.question,
        }, waiting.field, `Now: ${value}`);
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

export function openSetting(field) {
  nextOpen = field;
}

export function startSettingsDetails(session, state) {
  followSettings(session, state);
  const field = nextOpen;
  nextOpen = null;
  slice.update(ui => {
    const open = ui.fields[field]?.offer ? field : null;
    return ui.open === open && !ui.question ? ui : { ...ui, open, question: null };
  });
}

// The session can report the ID of a choice or its label.
function currentChoice({ offer, raw, value }) {
  return offer.choices.find(choice => choice.id === raw) ?? offer.choices.find(choice => choice.label === value);
}

// Does nothing when the session reported a value meanwhile, or another chat is open.
function finish(request, text) {
  slice.update(ui => ui.waiting === request ? withNotice({ ...ui, waiting: null }, request.field, text) : ui);
}

async function ask(session, field, offer, choice, confirmed, reported) {
  const send = sender;
  const request = { field, raw: reported.raw, value: reported.value };
  slice.update(ui => withNotice({ ...ui, question: null, waiting: request }, field, ASKED));

  let answer;
  try {
    answer = await send({ session, field, offer, choice: choice.id, confirmed });
  } catch {
    answer = undefined;
  }
  if (answer === "sent") setTimeout(() => finish(request, TIMEOUT), REPORT_MS);
  else finish(request, ANSWERS.get(answer) ?? UNKNOWN);
}

function choose(session, field, offerId, choice, confirmed, event) {
  const ui = current();
  const reported = ui.fields[field];
  const offer = reported?.offer;
  if (ui.session !== session || ui.open !== field || ui.working || ui.waiting || offer?.id !== offerId) return;
  const latest = offer.choices.find(item => sameChoice(item, choice));
  if (!latest || latest === currentChoice(reported)) return;

  if (confirmed) {
    if (event.detail > 1 || ui.question?.offer !== offerId || !sameChoice(ui.question.choice, latest)) return;
  } else if (field === "permission_mode" || latest.full_access) {
    // The page cannot tell which permission is wider than the one of now, so it asks for each.
    slice.update(now => withNotice({ ...now, question: { offer: offerId, choice: latest } }, field, ""));
    return;
  }
  void ask(session, field, offerId, latest, confirmed, reported);
}

function showList(session, field) {
  slice.update(ui => {
    if (ui.session !== session || !ui.fields[field]?.offer) return ui;
    return withNotice({ ...ui, open: ui.open === field ? null : field, question: null }, field,
      ui.waiting?.field === field ? ASKED : "");
  });
}

export function SettingValue({ session, field, value }) {
  const ui = useStore(state => state[name]);
  const own = ui.session === session;
  const reported = own ? ui.fields[field] : null;
  const shown = reported?.value ?? String(value);
  const offer = reported?.offer;
  const open = Boolean(offer && ui.open === field);
  const question = open ? ui.question : null;
  const notice = own ? ui.notices[field] : "";
  const waiting = open ? ui.waiting?.field : undefined;
  const note = open && ui.working && waiting !== field ? WAIT : waiting ? ASKED : notice;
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
  function cancelQuestion() {
    trigger.current?.focus();
    slice.update(now => ({ ...now, question: null }));
  }

  const choice = question?.choice;
  const prompt = choice?.full_access
    ? `Full access: the agent can then do everything without asking you. Change to ${choice.label}?`
    : choice && `Change the permissions to ${choice.label}?`;
  const disabled = ui.working || Boolean(ui.waiting);
  return html`
    <div class="live-setting" tabindex="-1" ref=${wrapper} onKeyDown=${escape}>
      ${offer ? html`
        <button type="button" ref=${trigger} aria-expanded=${String(open)} aria-label=${`${label}: ${shown}. Change`}
                aria-describedby=${open && disabled ? noteId : undefined}
                onClick=${() => showList(session, field)}>${shown}</button>` : shown}
      ${open && (question ? html`
        <div class="live-setting-options" role="group" aria-label=${`Confirm ${label.toLowerCase()} change`}>
          <p class=${choice.full_access ? "live-setting-warning" : ""}>${prompt}</p>
          <button type="button" ref=${cancel} onClick=${cancelQuestion}>Cancel</button>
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
                    onClick=${event => choose(session, field, offer.id, item, false, event)}>${item.label}</button>`)}
        </div>`)}
      <p role="status" id=${noteId}>${note}</p>
    </div>`;
}
