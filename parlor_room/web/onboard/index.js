// The first ten minutes (docs/designs/first-install.md, sections 4 and 5). This file says when the page asks for the agents,
// and puts the parts in their places: the cards at the top of the chat list, "Add another agent" under it, the lines at the
// box, and the switches in "Connection details".
import { composer, conversationHistory, element, lists, upcalls } from "../core/legacy-dom.js";
import { provide } from "../core/slots.js";
import { createSlice, getState, subscribe, useStore } from "../core/store.js";
import { followFirstLine } from "../rooms/first-line.js";
import { RoomsDialog, connectPowers, refreshUntil } from "../rooms/new-room.js";
import { html, render, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Command, FirstAgent, NO_START, startCommand } from "./first-agent.js";
import { JoinCards, PowerSwitch, agentsState, changeAgent, isAsking, loadAgents, openAgent } from "./join-card.js";
import { AgentsSetting } from "./agents-setting.js";
import { AfterHello, SayHello } from "./say-hello.js";

// A call into the module above this one (see core/legacy-dom.js).
const { renderSessions } = upcalls("renderSessions");

// --- Add another agent ---

// True while the dialog is open.
const adding = createSlice("ui.add-agent", false);

function AddAnother() {
  const { state } = useStore(agentsState);
  // With an empty list the page itself is this view.
  const hasList = useStore(({ sessions = [] }) => sessions.length > 0);
  if (!hasList || (state !== "ready" && state !== "off")) return null;
  return html`<button type="button" class="secondary" aria-haspopup="dialog" onClick=${event => {
    // Not every browser gives a pressed button the focus, and the dialog gives it back at the end.
    event.currentTarget.focus();
    adding.update(() => true);
  }}>Add another agent</button>`;
}

function AddDialog() {
  const dialog = useRef(null);
  useLayoutEffect(() => { dialog.current?.classList.add("desktop-window", "desktop-compact"); }, []);
  return html`
    <${RoomsDialog} dialog=${dialog} title="Add another agent" onClose=${() => adding.update(() => false)}>
      <${FirstAgent} titled=${false} onAllowed=${() => dialog.current?.close()} />
      <div class="actions"><button type="button" class="secondary" onClick=${() => dialog.current.close()}>Close</button></div>
    </${RoomsDialog}>
  `;
}

const AddView = () => useStore(state => state["ui.add-agent"]) ? html`<${AddDialog} />` : null;

// --- The lines above the box ---

const nameOf = ({ sessions = [], activeId }) => sessions.find(({ id }) => id === activeId)?.label;

function ChatLines() {
  const agent = useStore(openAgent);
  const name = useStore(nameOf);
  if (!agent) return null;
  // A program that `start-agent` does not take gets the words of `NO_START` instead of a command.
  const command = startCommand(agent.program);
  return html`
    ${agent.running === false && html`<p>${name ?? agent.label} does not run. ${command
      ? html`Start it with ${" "}<${Command} words=${command} /> in <span class="folder">${agent.folder}</span>.`
      : NO_START}</p>`}
    ${agent.write !== true && html`<div class="write-off" key=${agent.id}>
      ${agent.why === "no_terminal" && agent.can_write !== true && html`<p>Read only. ${command
        ? html`To write to an agent, start one with ${" "}<${Command} words=${command} /> in a terminal.`
        : NO_START}</p>`}
      <${PowerSwitch} agent=${agent} power="write" />
    </div>`}
    <${SayHello} />
  `;
}

// --- Connection details ---

let takeBackId = 0;

function RemoveAccess({ agent, onDone }) {
  const [wordsId] = useState(() => `take-back-words-${++takeBackId}`);
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const first = useRef(null);
  const turned = useRef(false);
  // The button that was pressed goes, and the focus must not go with it.
  useLayoutEffect(() => { if (turned.current) first.current?.focus(); }, [asking]);
  const turn = value => {
    turned.current = true;
    setNote("");
    setAsking(value);
  };
  async function takeBack() {
    setNote("");
    const result = await changeAgent("take-back", agent.id);
    if (!result) return;
    if (!result.done) {
      setNote(result.words);
      return;
    }
    onDone();
    // The page opens another chat when this one is out of the list.
    await refreshUntil(entries => !entries.some(({ id }) => id === agent.id));
  }
  if (!asking) return html`<button type="button" class="secondary" ref=${first} key="ask" onClick=${() => turn(true)}>Remove access</button>`;
  // "Remove access" stands second here, so the second press of a double click does not reach it.
  return html`<div class="remove-access-question" key="answer">
    <p id=${wordsId}>${agent.label} leaves the page. Its session goes on.</p>
    <div class="join-actions">
      <button type="button" class="secondary" ref=${first} aria-describedby=${wordsId} onClick=${() => turn(false)}>Cancel</button>
      <button type="button" class="secondary" aria-describedby=${wordsId} onClick=${event => {
        if (event.detail <= 1) void takeBack();
      }}>Remove access</button>
    </div>
    <p class="join-refusal" role="alert">${note}</p>
  </div>`;
}

function Details({ dialog }) {
  const agent = useStore(openAgent);
  // Each time the dialog opens the question is gone.
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    const closed = () => setTurn(count => count + 1);
    dialog.addEventListener("close", closed);
    return () => dialog.removeEventListener("close", closed);
  }, []);
  if (!agent) return null;
  return html`<div key=${`${agent.id} ${turn}`}>
    <${PowerSwitch} agent=${agent} power="write" />
    <${PowerSwitch} agent=${agent} power="wake" />
    <${RemoveAccess} agent=${agent} onDone=${() => dialog.close()} />
  </div>`;
}

// --- The places ---

function hostOf(className, component) {
  const host = document.createElement("div");
  host.className = className;
  render(component, host);
  return host;
}

// The cards stand above the rows, as the heading of the rooms stands between them: the list owns only its rows. Without a
// card nothing is there, and what has the focus never moves.
function placeCards(list, host) {
  const { state, agents } = agentsState();
  if (state !== "off" && !agents.some(isAsking)) host.remove();
  else if (list.firstChild !== host && !host.contains(document.activeElement)) list.prepend(host);
}

const ANNOUNCE_MS = 100;

// Says each new card once. The same card can stand in the list and in the page, so the cards themselves say nothing. While a
// dialog is open a screen reader hears only what is inside it.
function followCards() {
  const region = document.createElement("p");
  region.className = "visually-hidden";
  region.setAttribute("role", "status");
  document.body.append(region);
  let said = new Set();
  let waiting = [];
  let timer = null;
  return ({ state, agents }) => {
    if (state !== "ready") return;
    const asking = agents.filter(isAsking);
    const fresh = asking.filter(({ id }) => !said.has(id));
    said = new Set(asking.map(({ id }) => id));
    if (!fresh.length) return;
    waiting.push(...fresh.map(({ label }) => `${label} wants to join.`));
    const place = [...document.querySelectorAll("dialog[open]")].at(-1) ?? document.body;
    region.textContent = "";
    if (region.parentNode !== place) place.append(region);
    clearTimeout(timer);
    // A region that comes with its words is often not read.
    timer = setTimeout(() => {
      region.textContent = waiting.join(" ");
      waiting = [];
    }, ANNOUNCE_MS);
  };
}

function start() {
  // The first draw of a list clears what is in it, and a site without a session was not drawn yet.
  renderSessions();
  const cards = lists.map(list => [list, hostOf("join-cards", html`<${JoinCards} />`)]);
  const place = () => { for (const [list, host] of cards) placeCards(list, host); };
  for (const list of lists) {
    list.after(hostOf("add-another", html`<${AddAnother} />`));
    new MutationObserver(place).observe(list, { childList: true });
  }
  composer.before(hostOf("chat-lines", html`<${ChatLines} />`));
  conversationHistory.append(hostOf("after-hello", html`<${AfterHello} />`));
  render(html`<${Details} dialog=${element("details-dialog")} />`, element("agent-powers"));
  document.body.append(hostOf("add-agent", html`<${AddView} />`));
  followFirstLine(element("active-view"));

  const say = followCards();
  let shown = agentsState();
  let { sessions } = getState();
  subscribe(state => {
    if (agentsState(state) !== shown) {
      shown = agentsState(state);
      place();
      say(shown);
    }
    // The list is a new array after each refresh, every 10 seconds, and there is none while the page is hidden.
    if (state.sessions !== sessions) {
      ({ sessions } = state);
      void loadAgents();
    }
  });
  place();
  say(shown);
  void loadAgents();
}

export function init() {
  connectPowers(PowerSwitch);
  provide("settings", { id: "agents", order: 22, needs: "administer",
    component: () => html`<${AgentsSetting} RemoveAccess=${RemoveAccess} />` });
  // Before the first list nobody is signed in.
  const stop = subscribe(({ site }) => {
    if (!site) return;
    stop();
    queueMicrotask(start);
  });
}
