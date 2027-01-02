import { answered, readWithin, request } from "../core/api.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { html, render, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const PATH = "/api/agents/rules";
const WAIT_MS = 8000;
const changes = createSlice("ui.agentRules", {});
const changeFor = (id, state = getState()) => state["ui.agentRules"][id];
const setChange = (id, value) => changes.update(current => ({ ...current, [id]: value }));

const known = answer => answer === "yes" || answer === "no";
const guidance = "Ask the agent’s owner to review project instructions in a terminal on its host computer.";
const reasons = {
  occupied: "A file already exists here.",
  changed: "The original Parlor text has changed.",
  link: "The file or a folder is a symbolic link.",
  damaged: "Check the file’s size, encoding and format.",
  failed: "Parlor could not read or write the file. Check the file and the agent’s private folder.",
  missing: "The file does not contain the expected Parlor instructions.",
};
const validAttention = items => Array.isArray(items) && items.every(item =>
  typeof item?.path === "string" && typeof item.code === "string");
const complete = preview => preview?.answer === "yes" && !preview.attention?.length;
let nextTitle = 0;

async function readPreview(id) {
  const found = await readWithin(`${PATH}?agent=${encodeURIComponent(id)}`, WAIT_MS);
  if (found?.agent !== id || !Number.isInteger(found.version) ||
      typeof found.program !== "string" || typeof found.text !== "string" ||
      (found.attention !== undefined && !validAttention(found.attention)) ||
      (found.answer !== null && !known(found.answer))) throw new Error("Invalid preview");
  return found;
}

const samePreview = (left, right) => left.version === right.version && left.program === right.program &&
  left.text === right.text && left.answer === right.answer;

async function save(id, label, preview, answer) {
  if (changeFor(id)?.busy) return;
  setChange(id, { busy: true, answer: preview.answer, attention: preview.attention });
  try {
    const current = await readPreview(id);
    if (complete(current)) {
      setChange(id, { answer: current.answer, attention: current.attention });
      return;
    }
    if (!samePreview(current, preview)) {
      setChange(id, { review: true, note: "The preview changed. Review it again before choosing." });
      return;
    }
    const written = await answered(request(PATH, { agent: id, version: preview.version, answer },
      answer === "yes" ? `add project instructions for ${label}` : undefined), WAIT_MS);
    if (written?.agent !== id || !validAttention(written.attention) ||
        (written.answer !== answer && !(answer === "yes" && written.answer === null && written.attention.length))) {
      throw new Error("Invalid answer");
    }
    setChange(id, { answer: written.answer, attention: written.attention, saved: true });
  } catch (error) {
    const messages = {
      agent_changed: "The link changed. Review the current agent before choosing.",
      preview_changed: "The preview changed. Review it again before choosing.",
      owner_says_no: guidance,
      passkey_needed: error.message,
      touch_cancelled: error.message,
      touch_failed: error.message,
    };
    setChange(id, { review: true, note: Object.hasOwn(messages, error.error) ? messages[error.error] :
      "The answer could not be confirmed. Review the current instructions and saved answer before deciding." });
  }
}

const rowStyle = { gridColumn: "1 / -1", flex: "1 1 100%", minInlineSize: 0, overflowWrap: "anywhere" };
const previewStyle = {
  whiteSpace: "pre-wrap", overflowWrap: "anywhere", marginBlock: ".5rem 1rem",
  padding: ".75rem", borderRadius: ".5rem", background: "var(--raised)", fontSize: ".85rem",
};
const dialogStyle = { width: "min(30rem, calc(100% - 2rem))", boxSizing: "border-box", overflowWrap: "anywhere" };
const rowLine = { display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between",
  gap: ".25rem .75rem", paddingInlineStart: "3.25rem", color: "var(--muted)", fontSize: ".9rem" };
const lineStyle = { marginBlock: ".75rem" };
const summaryStyle = { paddingBlock: ".75rem", color: "var(--accent)", fontWeight: 600, cursor: "pointer" };

function NoteDialog({ title, label, found, unavailable, busy, reading, problem, attention, saved, onReview, onChoose, onClose }) {
  const dialog = useRef(null);
  const heading = useRef(null);
  useLayoutEffect(() => {
    dialog.current.showModal();
    heading.current.focus();
  }, []);
  const close = () => dialog.current.close();
  const added = saved && complete(found);
  const canDecline = found?.answer === null && !problem && !attention?.length && !unavailable;
  useLayoutEffect(() => {
    if (!busy && ((complete(found) && !added) || (saved && found?.answer === "no"))) close();
    else if (!dialog.current.contains(document.activeElement)) heading.current.focus({ preventScroll: true });
  }, [found, attention, busy, problem, saved]);

  const program = { claude: "Claude", codex: "Codex", gemini: "Gemini", agy: "Gemini" }[found?.program];
  const description = `This adds a short note to ${label}’s project folder` + (found?.program === "claude" ?
    `. ${label} then sends its pictures here too, without asking you each time.` :
    ", so it knows that you read this chat in Parlor.");
  return html`
    <dialog ref=${dialog} class="text-size-dialog" aria-labelledby=${title} onClose=${onClose}
      onCancel=${event => { if (busy) event.preventDefault(); }} style=${dialogStyle}>
      <h2 id=${title} tabindex="-1" ref=${heading}>${added ? "Note added" : `Tell ${label} about Parlor?`}</h2>
      ${added && html`<p role="status">Start a new session to pick up the change.</p>`}
      ${unavailable && html`<p class="join-where">${guidance}</p>`}
      ${found && !added && html`
        <p style=${lineStyle}>${description}</p>
        <p style=${lineStyle}>All ${program} sessions in this folder get the note.</p>
        <details style=${{ marginBlockEnd: ".75rem" }}>
          <summary style=${summaryStyle}>See exactly what is added</summary>
          <pre style=${previewStyle}>${found.text}</pre>
        </details>`}
      <div class="join-actions">
        <button type="button" class="secondary" disabled=${busy || reading}
          onClick=${event => {
            if (busy || reading) return;
            if (canDecline) onChoose(event, "no");
            else close();
          }}>${canDecline ? "Not now" : "Close"}</button>
        ${problem && !unavailable ? html`<button type="button" class="secondary"
          aria-disabled=${String(reading || busy)} onClick=${onReview}>Review instructions</button>`
          : found && !complete(found) && html`<button type="button" class="primary"
            aria-disabled=${String(reading || busy)} onClick=${event => onChoose(event, "yes")}>Add note</button>`}
      </div>
      <${NoteStatus} busy=${busy} reading=${reading} problem=${problem} attention=${attention} />
    </dialog>
  `;
}

function NoteStatus({ busy, reading, problem, attention }) {
  return html`
    ${(busy || reading) && html`<p class="join-where" role="status">${busy ? "Saving your answer…" : "Reading project instructions…"}</p>`}
    ${problem && html`<p class="join-refusal" role="alert">${problem}</p>`}
    ${attention?.length > 0 && html`<div role="status"><p>The note was not added to these files. Check them on the host computer and try again.</p>
      <ul>${attention.map(({ path, code }) => html`<li key=${path}>${path} — ${Object.hasOwn(reasons, code)
        ? reasons[code] : reasons.failed}</li>`)}</ul></div>`}
  `;
}

export function RuleChoice({ id, label, remote = false, initial, initialNote = "", onDone, restoreFocus }) {
  const [found, setFound] = useState(initial);
  const [reading, setReading] = useState(!onDone && !remote);
  const [note, setNote] = useState(initialNote);
  const [unavailable, setUnavailable] = useState(remote);
  const [open, setOpen] = useState(Boolean(onDone));
  const [title] = useState(() => `agent-rules-${++nextTitle}`);
  const turn = useRef(0);
  const opener = useRef(null);
  const returning = useRef(false);
  const operation = useStore(state => changeFor(id, state));
  const busy = operation?.busy === true;
  const problem = note || operation?.note;
  const preview = found && operation && "answer" in operation ? { ...found, ...operation } : found;
  const attention = preview?.attention;

  async function review(explicit = false) {
    const readingTurn = ++turn.current;
    const before = changeFor(id);
    setReading(true);
    try {
      const current = await readPreview(id);
      if (readingTurn !== turn.current) return;
      if (before && !before.busy && changeFor(id) === before &&
          ((explicit && before.review) || "answer" in before)) setChange(id, undefined);
      setFound(current);
      setNote("");
    } catch (error) {
      if (readingTurn !== turn.current) return;
      setFound(null);
      if (error.error === "owner_says_no") setUnavailable(true);
      else if (error.status === 404) setNote(explicit ? "This link no longer has a project instructions offer." : "");
      else setNote("Could not read the project instructions.");
    } finally {
      if (readingTurn === turn.current) setReading(false);
    }
  }

  useEffect(() => {
    if (!onDone && !remote) void review();
    return () => { turn.current++; };
  }, []);

  useLayoutEffect(() => {
    if (open || !returning.current) return;
    returning.current = false;
    if (opener.current?.isConnected) opener.current.focus();
    else restoreFocus?.();
  }, [open]);

  function close() {
    if (operation?.saved) setChange(id, { ...operation, saved: false });
    if (onDone) return onDone();
    returning.current = true;
    setOpen(false);
  }

  const status = { busy, reading, problem, attention };
  const dialog = open && html`<${NoteDialog} title=${title} label=${label} found=${preview} unavailable=${unavailable}
    ...${status} saved=${operation?.saved} onClose=${close}
    onReview=${event => { if (!reading && !busy && event.detail <= 1) void review(true); }}
    onChoose=${(event, answer) => {
      if (event.detail <= 1 && !reading && !busy && !problem && preview && !complete(preview)) {
        void save(id, label, preview, answer);
      }
    }} />`;

  if (onDone) return dialog;
  if (unavailable && !open) return html`<p style=${rowStyle} class="join-where">${guidance}</p>`;
  const offered = preview && !complete(preview);
  const declined = preview?.answer === "no";
  if (!open && !offered && !problem && !reading && !busy && !attention?.length) return null;
  return html`
    <div style=${rowStyle}>
      <div style=${rowLine}>
        ${offered && !declined && !attention?.length && html`<span>Has no note about Parlor</span>`}
        ${(problem || offered) && html`<button type="button" class="secondary" aria-haspopup="dialog"
          aria-disabled=${String(busy || reading)} onClick=${event => {
            if (busy || reading || event.detail > 1) return;
            opener.current = event.currentTarget;
            setOpen(true);
            if (problem) void review(true);
          }}>${problem || declined ? "Review instructions" : "Add note"}</button>`}
      </div>
      ${open ? dialog : html`<${NoteStatus} ...${status} />`}
    </div>
  `;
}

async function showOffer(agent) {
  const before = changeFor(agent.id);
  let preview, note, remote;
  try {
    preview = await readPreview(agent.id);
  } catch (error) {
    if (error.status === 404) return;
    remote = error.error === "owner_says_no";
    if (!remote) note = "Could not read the project instructions.";
  }
  if (known(preview?.answer)) return;
  if (preview && before && !before.busy && "answer" in before && changeFor(agent.id) === before) setChange(agent.id, undefined);
  const host = document.createElement("div");
  document.body.append(host);
  try {
    await new Promise(done => render(html`<${RuleChoice} id=${agent.id} label=${agent.label}
      initial=${preview} remote=${remote} initialNote=${note} onDone=${done} />`, host));
  } finally {
    render(null, host);
    host.remove();
  }
}

let afterJoin = Promise.resolve();
export function offerRulesAfterJoin(agent) {
  const offered = afterJoin.then(() => showOffer(agent));
  afterJoin = offered.catch(() => {});
  return afterJoin;
}
