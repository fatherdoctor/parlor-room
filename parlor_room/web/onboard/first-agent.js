// "Add your first agent": the three steps in the place of the conversation while the list is empty, and the same view in the
// dialog "Add another agent" (docs/designs/first-install.md, sections 4.3 and 5). The page starts no agent: it shows the
// command, and the card comes when the agent asks. After "Allow", the status of an agent whose chat is late stands here
// while this view is there; join-card.js draws it above the chat list when the view is not, and the row goes when the
// chat comes into the list.
import { useStore } from "../core/store.js";
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.js";
import { JoinCard, JoinCards, PROGRAMS, WaitingChats, agentsState, isAsking, isPutOff, loadAgents } from "./join-card.js";

const DOCS = "https://github.com/fatherdoctor/parlor-room/blob/main/docs/linking-agents.md";
const ASK_MS = 2000;
const COPIED_MS = 1500;
// The programs that `start-agent` takes (`start_agent.PROGRAMS`). A button shows the name of its program, and the
// command keeps the word.
const STARTS = ["claude", "codex", "agy"];
const PUT_OFF = { not_now: "Not now", taken_back: "Taken back" };

export const startCommand = program => STARTS.includes(program) ? `parlor-room start-agent ${program}` : null;

export function JoinOrStart() {
  return html`To read a running Gemini CLI session, use <code>parlor-room join</code> from a terminal in the same account,
    choose the session if prompted, and press Allow on the page. For a new writable chat, choose Claude Code, Codex or
    Antigravity under Add another agent. For example, in your work folder run <${Command} words=${startCommand("claude")} />.`;
}

// A command to paste into a terminal, with "Copy". Without the clipboard the words are selected instead.
export function Command({ words }) {
  // Changing the command discards its confirmation and detaches the old code ref.
  return html`<${CopyCommand} key=${words} words=${words} />`;
}

function CopyCommand({ words }) {
  const code = useRef(null);
  const timer = useRef(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => () => clearTimeout(timer.current), []);
  async function copy() {
    try {
      await navigator.clipboard.writeText(words);
    } catch {
      if (!code.current) return;
      const range = document.createRange();
      range.selectNodeContents(code.current);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      return;
    }
    if (!code.current) return;
    setCopied(true);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), COPIED_MS);
  }
  return html`<span class="command"><code ref=${code}>${words}</code><button type="button" class="secondary"
    onClick=${copy}>${copied ? "Copied" : "Copy"}</button></span>`;
}

function useVisible() {
  const [visible, setVisible] = useState(!document.hidden);
  useEffect(() => {
    const read = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", read);
    return () => document.removeEventListener("visibilitychange", read);
  }, []);
  return visible;
}

// An agent with "Not now" or "Taken back". Its Allow only opens the card, where the person looks at the name and the switches.
function PutOff({ agent, onDone }) {
  const [open, setOpen] = useState(false);
  if (open) {
    return html`<li><${JoinCard} agent=${agent} focus onDone=${() => {
      setOpen(false);
      onDone?.(agent.id);
    }} /></li>`;
  }
  return html`<li class="put-off" data-agent=${agent.id}><span>${agent.label} · ${PUT_OFF[agent.state]}</span>
    <button type="button" class="secondary" aria-label=${`Allow ${agent.label}`} onClick=${() => setOpen(true)}>Allow</button></li>`;
}

// `titled` is false in the dialog, which has a title of its own. `onAllowed` runs when an agent is on the page.
export function FirstAgent({ site, titled = true, onAllowed }) {
  const { state, agents } = useStore(agentsState);
  const visible = useVisible();
  const [program, setProgram] = useState(STARTS[0]);
  const asks = visible && state !== "none";
  useEffect(() => {
    if (!asks) return undefined;
    void loadAgents();
    const timer = setInterval(() => void loadAgents(), ASK_MS);
    return () => clearInterval(timer);
  }, [asks]);

  // "Not now" is an answer too, and leaves the view open.
  const settled = () => {
    const allowed = new Set(agents.filter(agent => agent.state === "allowed").map(({ id }) => id));
    if (agentsState().agents.some(agent => agent.state === "allowed" && !allowed.has(agent.id))) onAllowed?.();
  };

  // The server cannot take an agent from the page, or this device may not.
  if (state === "none" || state === "loading") {
    const name = typeof site?.name === "string" && site.name ? site.name : "Parlor Room";
    return html`
      <section class="first-setup first-agent">
        <h2>${name}</h2>
        <p>No agents yet.${state === "none" && html` Add an existing agent to start a conversation. <a href=${DOCS}
          target="_blank" rel="noopener noreferrer">How to link an agent</a>`}</p>
        <${WaitingChats} />
      </section>
    `;
  }
  const later = agents.filter(isPutOff);
  return html`
    <section class="first-setup first-agent" aria-labelledby=${titled ? "first-agent-title" : undefined}>
      ${titled && html`<h2 id="first-agent-title">Add your first agent</h2>`}
      <ol class="steps">
        <li><p>Open a new terminal window on the computer where Parlor Room runs, in the folder of your work.</p></li>
        <li>
          <div class="programs" role="group" aria-label="Program">${STARTS.map(word => html`<button type="button" class="secondary"
            key=${word} aria-pressed=${String(word === program)} onClick=${() => setProgram(word)}>${PROGRAMS[word] ?? word}</button>`)}</div>
          <${Command} words=${startCommand(program)} />
          <p>It runs already? <code>parlor-room join</code>, in any terminal of that computer.</p>
        </li>
        <li>
          ${state === "off" || agents.some(isAsking) ? html`<${JoinCards} onDone=${settled} />`
            : html`<p class="waits"><span class="pulse" data-on=${String(visible)} aria-hidden="true"></span>It asks here to join.</p>`}
          <${WaitingChats} />
        </li>
      </ol>
      ${later.length > 0 && html`<ul class="later">${later.map(agent => html`<${PutOff} key=${agent.id} agent=${agent}
        onDone=${settled} />`)}</ul>`}
    </section>
  `;
}
