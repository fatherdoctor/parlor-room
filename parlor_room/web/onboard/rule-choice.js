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
let nextTitle = 0;

async function readPreview(id) {
  const found = await readWithin(`${PATH}?agent=${encodeURIComponent(id)}`, WAIT_MS);
  if (found?.agent !== id || !Number.isInteger(found.version) ||
      typeof found.question !== "string" || typeof found.text !== "string" ||
      !Array.isArray(found.answers) || found.answers.length !== 2 ||
      !found.answers.every(word => typeof word === "string" && word) ||
      (found.answer !== null && !known(found.answer))) throw new Error("Invalid preview");
  return found;
}

const samePreview = (left, right) => left.version === right.version && left.program === right.program &&
  left.text === right.text && left.question === right.question && left.answers.every((word, index) => word === right.answers[index]);

async function save(id, label, preview, answer) {
  if (changeFor(id)?.busy) return;
  setChange(id, { busy: true });
  try {
    const current = await readPreview(id);
    if (known(current.answer)) {
      setChange(id, { answer: current.answer });
      return;
    }
    if (!samePreview(current, preview)) {
      setChange(id, { review: true, note: "The preview changed. Review it again before choosing." });
      return;
    }
    const words = answer === "yes" ? `add project instructions for ${label}` : `decline project instructions for ${label}`;
    const written = await answered(request(PATH, { agent: id, version: preview.version, answer }, words), WAIT_MS);
    if (written?.agent !== id || written.answer !== answer || !Array.isArray(written.attention)) {
      throw new Error("Invalid answer");
    }
    setChange(id, { answer, attention: written.attention.filter(item => typeof item?.path === "string") });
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

export function RuleChoice({ id, label, remote = false, initial, initialNote = "", onDone, restoreFocus }) {
  const [found, setFound] = useState(initial);
  const [reading, setReading] = useState(!initial && !remote && !initialNote);
  const [note, setNote] = useState(initialNote);
  const [unavailable, setUnavailable] = useState(remote);
  const [title] = useState(() => `agent-rules-${++nextTitle}`);
  const root = useRef(null);
  const turn = useRef(0);
  const focusAfter = useRef(null);
  const operation = useStore(state => changeFor(id, state));
  const answer = found && (found.answer ?? operation?.answer);
  const attention = operation?.attention;
  const busy = operation?.busy === true;

  async function review(control) {
    const readingTurn = ++turn.current;
    const before = changeFor(id);
    setReading(true);
    setNote("");
    try {
      const preview = await readPreview(id);
      if (readingTurn !== turn.current) return;
      if (control) {
        focusAfter.current = control;
      }
      if (changeFor(id) === before && (
        (control && before?.review) || (before?.answer && preview.answer !== before.answer)
      )) setChange(id, undefined);
      setFound(preview);
    } catch (error) {
      if (readingTurn !== turn.current) return;
      if (error.error === "owner_says_no") setUnavailable(true);
      else if (error.status === 404) {
        if (control) setNote("This link no longer has a project instructions offer.");
        setFound(null);
      }
      else {
        setFound(undefined);
        setNote("Could not read the project instructions.");
      }
    } finally {
      if (readingTurn === turn.current) setReading(false);
    }
  }

  useEffect(() => {
    if (!initial && !remote && !initialNote) void review();
    return () => { turn.current++; };
  }, []);
  useLayoutEffect(() => {
    const control = focusAfter.current;
    if (!control || busy || reading) return;
    focusAfter.current = null;
    if (document.activeElement !== control && document.activeElement !== document.body) return;
    if (root.current) root.current.focus({ preventScroll: true });
    else restoreFocus?.();
  });
  useEffect(() => {
    if ((answer && !attention?.length) || (found === null && !note)) onDone?.();
  }, [answer, attention, found, note]);

  if (unavailable) return html`<p style=${rowStyle} class="join-where">${guidance}</p>`;
  if (!busy && !operation?.review && !attention?.length && (answer || (found === null && !note))) return null;
  const pending = busy ? "Saving your answer…" : reading ? "Reading project instructions…" : "";
  const needsReview = operation?.review || note;
  const choose = choice => event => {
    if (event.detail > 1 || busy || reading || needsReview || changeFor(id)?.answer) return;
    const control = event.currentTarget;
    control.focus();
    focusAfter.current = control;
    void save(id, label, found, choice);
  };
  return html`
    <section style=${rowStyle} ref=${root} tabindex="-1" aria-labelledby=${title}>
      <h4 id=${title}>${found?.question ?? "Project instructions"}</h4>
      ${found && html`<pre style=${previewStyle}>${found.text}</pre>`}
      <div class="join-actions">
        ${needsReview ? html`<button type="button" class="secondary" aria-disabled=${String(reading || busy)}
          onClick=${event => { if (!reading && !busy && event.detail <= 1) void review(event.currentTarget); }}>Review instructions</button>`
          : found && !answer && html`
          <button type="button" class="secondary" aria-disabled=${String(busy || reading)} onClick=${choose("no")}>${found.answers[1]}</button>
          <button type="button" class="secondary" aria-disabled=${String(busy || reading)} onClick=${choose("yes")}>${found.answers[0]}</button>`}
      </div>
      <p class="join-where" role="status">${pending}</p>
      ${(note || operation?.note) && html`<p class="join-refusal" role="alert">${note || operation.note}</p>`}
      ${attention?.length > 0 && html`<div role="status"><p>Answer saved. Review these files on the host computer.</p>
        <ul>${attention.map(({ path }) => html`<li key=${path}>${path}</li>`)}</ul></div>`}
    </section>
  `;
}

const rowStyle = { gridColumn: "1 / -1", flex: "1 1 100%", minInlineSize: 0, overflowWrap: "anywhere" };
const previewStyle = {
  whiteSpace: "pre-wrap", overflowWrap: "anywhere", marginBlock: ".5rem 1rem",
  padding: ".75rem", borderRadius: ".5rem", background: "var(--raised)", fontSize: ".85rem",
};

function AfterJoin({ agent, preview, remote, note, done }) {
  const dialog = useRef(null);
  const title = useRef(null);
  useLayoutEffect(() => {
    dialog.current.showModal();
    title.current.focus();
  }, []);
  const close = () => { if (dialog.current?.open) dialog.current.close(); };
  return html`
    <dialog ref=${dialog} class="text-size-dialog" aria-labelledby="join-rules-title" onClose=${done}
      style=${{ width: "min(44rem, calc(100% - 2rem))", boxSizing: "border-box" }}>
      <h2 id="join-rules-title" tabindex="-1" ref=${title}>Project instructions for ${agent.label}</h2>
      <${RuleChoice} id=${agent.id} label=${agent.label} initial=${preview} remote=${remote} initialNote=${note} onDone=${close} />
      <button type="button" class="secondary" onClick=${close}>Continue to chat</button>
    </dialog>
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
  if (preview && before?.answer && changeFor(agent.id) === before) setChange(agent.id, undefined);
  const host = document.createElement("div");
  document.body.append(host);
  try {
    await new Promise(done => render(html`<${AfterJoin} agent=${agent} preview=${preview} remote=${remote} note=${note} done=${done} />`, host));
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
