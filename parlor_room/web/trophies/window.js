// The three windows of the trophies: one trophy, which a press on its picture opens; all trophies of an agent; and giving
// one, which is for an owner. The server keeps them (trophies_api.py), and every device shows the same ones.
import { request } from "../core/api.js";
import { upcalls } from "../core/legacy-dom.js";
import { can } from "../core/me.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { anchorDialog } from "../lib/anchored-dialog.js";
import { Face } from "../room-feed/members.js";
import { useAgents } from "../sessions/names.js";
import { html, render, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { Picture, TROPHIES } from "./art.js";

const MAX_WHY = 80;
const FAILED = "This did not work. Look at the trophies before you try again.";
const NOTES = {
  invalid_why: `Write one line of plain text, up to ${MAX_WHY} characters.`,
  invalid_agent: "Only an agent can have a trophy.",
  invalid_id: "Reload the page and try again.",
  invalid_kind: "Reload the page and try again.",
  invalid_trophy: "This trophy cannot be saved, because the ID of its agent or giver is not allowed.",
  too_many: "The file of the trophies is full, so no new one can be given.",
  already_given: "The trophy before this one was given after all. Press again to give this one too.",
  trophy_moved: "This trophy has moved on, so it stays a win on record.",
  unknown_chat: "This agent is not in the list any more.",
  unknown_trophy: "This trophy was already taken away.",
};
const day = new Intl.DateTimeFormat(undefined, { dateStyle: "long" });
const dayOf = at => day.format(new Date(at * 1000));

// Calls into ui-sessions.js, which holds the list (see core/legacy-dom.js).
const { trophiesChanged } = upcalls("trophiesChanged");
// Null, or { chat, view: "one" | "list" | "give", id, opener }, with the ID of the one trophy.
const slice = createSlice("ui.trophies", null);

// A newer server can have a trophy that this page has no picture of.
export const known = entry => (entry?.trophies?.now ?? []).filter(({ kind }) => Object.hasOwn(TROPHIES, kind));
const winsOf = (entry, kind) => entry?.trophies?.wins?.[kind]?.count ?? 0;
const winWords = count => count === 1 ? "1 win" : `${count} wins`;
const agentIdOf = entry => entry?.members?.[0]?.id ?? entry?.id;
const holderOf = (entries, kind) => entries.find(entry => entry.kind !== "room" && known(entry).some(one => one.kind === kind)) ??
  entries.find(entry => known(entry).some(one => one.kind === kind));
const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
const from = one => `${dayOf(one.at)}${one.by ? `, from ${one.by}` : ""}`;

// The ID of each give that the server has not settled, by its agent, kind and reason. It is here and not in the form, so the
// same trophy sent again after a lost answer is no second one, also when the window was closed in between.
const unsettled = new Map();
// The answers that settle an ID. Any other refusal says nothing about an earlier try, and an ID that was not used is still good.
const SETTLED = ["done", "unknown_trophy", "already_given"];

let host = null;

function open(view) {
  if (!host) {
    host = document.createElement("div");
    document.body.append(host);
    render(html`<${TrophyWindows} />`, host);
  }
  slice.update(() => view);
}

export const openTrophy = (chat, one, opener) => open({ chat, view: "one", id: one.id, opener });
export const openTrophies = (chat, view, opener) => open({ chat, view, opener });

// The dialog goes with the view that it shows, so the browser cannot give the focus back by itself.
function close() {
  const { opener } = getState()["ui.trophies"] ?? {};
  slice.update(() => null);
  if (opener?.isConnected) opener.focus();
}

function useModal() {
  const dialog = useRef(null);
  useLayoutEffect(() => { dialog.current.showModal(); }, []);
  return dialog;
}

function OneTrophy({ entry, one, opener }) {
  const dialog = useModal();
  useLayoutEffect(() => anchorDialog(dialog.current, opener, { phoneBackdrop: true }), [opener]);
  const { name, weekly } = TROPHIES[one.kind];
  return html`<dialog class="member-menu trophy-card" ref=${dialog} aria-labelledby="trophy-name" onClose=${close}>
    <div class="menu-body">
      <div class="trophy-head"><${Picture} kind=${one.kind} /><h2 id="trophy-name">${name}</h2></div>
      <p>${one.why}</p>
      <p class="hint">${from(one)}</p>
      ${weekly && html`<p class="hint">Moves on each week. ${entry.label} has ${winWords(winsOf(entry, one.kind))}.</p>`}
      <button type="button" class="quiet" onClick=${() => openTrophies(entry.id, "list", opener)}>All trophies of ${entry.label}</button>
    </div>
  </dialog>`;
}

function aboutWords(entries, entry, kind) {
  const { about, weekly } = TROPHIES[kind];
  if (!weekly) return about;
  const holder = holderOf(entries, kind);
  if (!holder) return `${about} It moves on each week.`;
  if (agentIdOf(holder) === agentIdOf(entry)) return `${about} ${entry.label} has it now; giving it again adds a win.`;
  return `${about} It moves from ${holder.label} to ${entry.label}. ${holder.label} keeps ${winWords(winsOf(holder, kind))}.`;
}

function Give({ entry, entries, act, setNote }) {
  const [kind, setKind] = useState("cup");
  const [why, setWhy] = useState("");
  const line = why.trim();
  async function send(event) {
    event.preventDefault();
    if (!line) return;
    // The row of an agent and its direct room stand for the same agent.
    const key = JSON.stringify([agentIdOf(entry), kind, line]);
    const id = unsettled.get(key) ?? newId();
    unsettled.set(key, id);
    // Not "now has": when this is a repeat, a weekly trophy can have moved on since the first try.
    const answer = await act("give", { chat: entry.id, kind, why: line, id }, `The ${TROPHIES[kind].name} was given to ${entry.label}.`);
    if (SETTLED.includes(answer) && unsettled.get(key) === id) unsettled.delete(key);
    if (answer === "done") setWhy("");
  }
  return html`<form class="name-form" onSubmit=${send}>
    <h3 id="trophy-pick">Give ${entry.label} a trophy</h3>
    <div class="trophy-choices" role="group" aria-labelledby="trophy-pick" aria-describedby="trophy-about">
      ${Object.entries(TROPHIES).map(([id, { name }]) => html`<button type="button" class="secondary" key=${id}
        aria-pressed=${String(id === kind)} onClick=${() => { setKind(id); setNote({}); }}><${Picture} kind=${id} />${name}</button>`)}
    </div>
    <p class="hint" id="trophy-about" aria-live="polite">${aboutWords(entries, entry, kind)}</p>
    <label for="trophy-why">Why? One line, for everyone to read</label>
    <input id="trophy-why" type="text" maxlength=${MAX_WHY} autocomplete="off" value=${why}
      onInput=${event => setWhy(event.target.value)} />
    <div class="trophy-foot">
      <button type="submit" class="primary" aria-disabled=${String(!line)}>Give trophy</button>
      <button type="button" class="quiet" onClick=${() => slice.update(state => ({ ...state, view: "list" }))}>
        All trophies of ${entry.label} (${known(entry).length})</button>
    </div>
  </form>`;
}

function Won({ entry, one, gives, asking, ask, act }) {
  const { name, weekly } = TROPHIES[one.kind];
  const row = useRef(null);
  const asked = useRef(false);
  // The button that was pressed goes, and the focus must stay in this row.
  useLayoutEffect(() => {
    if (asked.current !== asking) row.current.querySelector("button")?.focus();
    asked.current = asking;
  }, [asking]);
  // The second press of a double click must not answer the question.
  const once = action => event => { if (event.detail < 2) action(); };
  return html`<li ref=${row}><${Picture} kind=${one.kind} /><div>
    <strong>${name}</strong>
    <p>${one.why}</p>
    <p class="hint">${from(one)}${weekly && ` · moves on each week · ${winWords(winsOf(entry, one.kind))}`}</p>
    ${gives && (asking ? html`<div class="trophy-foot" role="group" aria-label=${`Take away ${name}?`}>
        <span>Take it away?</span>
        <button type="button" class="secondary" key="keep" onClick=${once(() => ask(null))}>Keep</button>
        <button type="button" class="secondary danger" key="take"
          onClick=${once(() => act("take", { id: one.id }, `${name} is taken away.`))}>Take away</button></div>`
      : html`<button type="button" class="secondary" key="ask" aria-label=${`Take away ${name}`}
          onClick=${once(() => ask(one.id))}>Take away</button>`)}
  </div></li>`;
}

function List({ entry, entries, gives, act, setNote }) {
  const [asking, setAsking] = useState(null);
  const now = known(entry);
  const before = Object.entries(entry.trophies?.wins ?? {})
    .filter(([kind]) => Object.hasOwn(TROPHIES, kind) && !now.some(one => one.kind === kind));
  const holder = kind => holderOf(entries, kind)?.label;
  return html`
    <h3>Has now</h3>
    ${now.length ? html`<ul class="trophy-list">${now.map(one => html`<${Won} key=${one.id} entry=${entry} one=${one} gives=${gives}
        asking=${asking === one.id} ask=${id => { setAsking(id); setNote({}); }} act=${act} />`)}</ul>`
      : html`<p class="hint">${entry.label} has no trophy now.</p>`}
    ${before.length > 0 && html`<h3>Weekly trophies won before</h3>
      <ul class="trophy-list">${before.map(([kind, { count, last }]) => html`<li key=${kind} data-before><${Picture} kind=${kind} /><div>
        <strong>${TROPHIES[kind].name}</strong> · ${winWords(count)}
        <p class="hint">Last won on ${dayOf(last)}.${holder(kind) && ` Now with ${holder(kind)}.`}</p></div></li>`)}</ul>`}
    ${gives && html`<div class="trophy-foot"><button type="button" class="primary"
      onClick=${() => slice.update(state => ({ ...state, view: "give" }))}>Give a trophy</button></div>`}`;
}

function Trophies({ entry, entries, agent, view, gives }) {
  const dialog = useModal();
  const said = useRef(null);
  const sending = useRef(false);
  const [note, setNote] = useState({});
  useLayoutEffect(() => { setNote({}); dialog.current.querySelector(".trophy-close").focus(); }, [view]);
  // Sends one change: "done", the word of a refusal, or "unsure", when it can have worked with the answer lost.
  async function act(action, body, done) {
    if (sending.current) return "unsure";
    sending.current = true;
    setNote({});
    try {
      await request(`/api/trophies/${action}`, body);
      setNote({ text: done });
      // The row with the button that was pressed is gone.
      if (action === "take") said.current?.focus();
      return "done";
    } catch (error) {
      const words = NOTES[error?.error];
      setNote({ text: words ?? FAILED, failed: true });
      return words ? error.error : "unsure";
    } finally {
      sending.current = false;
      trophiesChanged();
    }
  }
  const View = view === "give" ? Give : List;
  return html`<dialog class="room-dialog desktop-window desktop-compact trophy-window" ref=${dialog} aria-labelledby="trophy-title"
      onClose=${close}>
    <div class="dialog-head">
      ${agent && html`<${Face} member=${agent} />`}
      <h2 id="trophy-title">Trophies of ${entry.label}</h2>
      <button type="button" class="icon-button trophy-close" aria-label="Close" onClick=${() => dialog.current.close()}>
        <span class="close-cross" aria-hidden="true"></span></button>
    </div>
    <${View} entry=${entry} entries=${entries} gives=${gives} act=${act} setNote=${setNote} />
    <p class="trophy-note" role="status" tabIndex="-1" ref=${said} data-failed=${note.failed ? "" : undefined}>${note.text}</p>
  </dialog>`;
}

function TrophyWindows() {
  const shown = useStore(state => state["ui.trophies"]);
  const entries = useStore(state => state.sessions) ?? [];
  const gives = useStore(state => can("administer", state));
  const { byEntry } = useAgents(entries);
  const entry = entries.find(({ id }) => id === shown?.chat);
  const one = shown?.view === "one" ? known(entry).find(({ id }) => id === shown.id) : null;
  const gone = shown !== null && (!entry || one === undefined);
  // It goes with the agent, a card with its trophy, and neither comes back by itself.
  useLayoutEffect(() => { if (gone) slice.update(() => null); }, [gone]);
  if (!shown || gone) return null;
  if (one) return html`<${OneTrophy} key=${one.id} entry=${entry} one=${one} opener=${shown.opener} />`;
  return html`<${Trophies} key=${entry.id} entry=${entry} entries=${entries} agent=${byEntry.get(entry.id)} gives=${gives}
    view=${gives ? shown.view : "list"} />`;
}

// The entry of the three-dot menu. The menu draws it each time it opens, so it holds no hook.
// Not in a group room, and not for an agent of another host: that one can only be read here. It opens on the list of the
// trophies of this agent, also for an owner: giving one is one press from there (as the row in Settings does).
export function TrophyEntry() {
  const { sessions = [], activeId } = getState();
  const entry = sessions.find(({ id }) => id === activeId);
  if (!entry || entry.host || (entry.kind === "room" && entry.form !== "direct") || !(can("administer") || entry.trophies)) return null;
  return html`<button type="button" role="menuitem" aria-haspopup="dialog" onClick=${() => {
    const menu = document.getElementById("open-menu");
    menu.focus();
    openTrophies(entry.id, "list", menu);
  }}>Trophies</button>`;
}
