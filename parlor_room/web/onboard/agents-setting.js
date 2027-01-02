// The agent rows of Settings use the same names and order as the chat list. Each one is a single row that stands open:
// the face and the name on the left, the buttons with their words on the right, and on a phone the buttons below the name.
import { request } from "../core/api.js";
import { upcalls } from "../core/legacy-dom.js";
import { useStore } from "../core/store.js";
import { Face } from "../room-feed/members.js";
import { refreshUntil } from "../rooms/new-room.js";
import { adjacentMove, roomGroup } from "../sessions/arrange.js";
import { openNames, useAgents } from "../sessions/names.js";
import { openTrophies } from "../trophies/window.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { PowerSwitch, agentsState, changeAgent, loadAgents } from "./join-card.js";
import { RuleChoice } from "./rule-choice.js";

function Connection({ agent }) {
  const [pending, setPending] = useState(false);
  const [note, setNote] = useState("");
  const working = agent.repair_status === "running";
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => void loadAgents(), 1500);
    return () => clearInterval(timer);
  }, [working]);

  async function press(event, pick) {
    if (pending || working || event.detail > 1) return;
    setPending(true);
    setNote("");
    const fields = { repair: agent.repair };
    if (pick) fields.pick = pick;
    const verb = agent.repair === "open" ? "open" : "connect";
    const result = await changeAgent("powers", agent.id, fields, `${verb} ${agent.label} again`);
    setNote(result?.words ?? "");
    setPending(false);
    if (!result?.done) void loadAgents({ again: true });
  }

  const refused = {
    waiting: "The agent is waiting. It may have a question.",
    open_failed: "The conversation could not be opened.",
    expired: "That session is no longer available. Choose again.",
    already_open: "The conversation may already be open.",
  };
  const fault = agent.repair_status === "refused"
    ? refused[agent.repair_error] ?? "Could not connect. Try again." : "";
  const pick = agent.repair === "pick";
  const open = agent.repair === "open";
  return html`<div class="agents-setting-connection" style="grid-column:1/-1;min-width:0;overflow-wrap:anywhere">
    ${pending || working ? html`<p role="status">Connecting…</p>` : agent.can_repair ? html`
      <p>${pick ? "Two sessions have its name. Choose one." : open ? "It is not running." : "It runs, but it is not connected."}</p>
      ${pick ? agent.choices.map(item => html`<button type="button" class="secondary" style="text-align:start" key=${item.pick}
        onClick=${event => press(event, item.pick)}>${item.folder} · ${new Date(item.started * 1000).toLocaleString()}</button>`)
        : html`<button type="button" class="secondary" onClick=${event => press(event)}>${open ? "Open again" : "Connect again"}</button>`}
    ` : agent.fault ? html`<p>${agent.fault}</p>`
      : agent.repair_status === "done" && html`<p role="status">Connected.</p>`}
    ${!working && !pending && (note || fault) && html`<p class="join-refusal" role="alert">${note || fault}</p>`}
    <${PowerSwitch} agent=${agent} power="wake" />
  </div>`;
}

const { moveChat } = upcalls("moveChat");

export function AgentsSetting({ RemoveAccess }) {
  const entries = useStore(state => state.sessions) ?? [];
  const { byEntry } = useAgents(entries);
  const { agents } = useStore(agentsState);
  const notice = useStore(state => state["ui.orderNotice"]);
  const [open, setOpen] = useState(false);
  const [hidden, setHidden] = useState([]);
  const [busy, setBusy] = useState(null);
  const [message, setMessage] = useState("");
  const turns = useRef(0), mounted = useRef(false), sending = useRef(false);
  const targets = useRef(new Map()), focus = useRef(null), dialogTurn = useRef(0);

  async function load() {
    const turn = ++turns.current;
    try {
      const answer = await request("/api/sessions");
      if (mounted.current && turn === turns.current) {
        const list = Array.isArray(answer?.site?.hidden) ? answer.site.hidden : [];
        const seen = new Set();
        const valid = list.filter(row => typeof row?.id === "string" && typeof row.label === "string"
          && !seen.has(row.id) && seen.add(row.id));
        setHidden(valid);
      }
    } catch (error) {
      if (mounted.current && turn === turns.current && [401, 403, 404].includes(error.status)) {
        setHidden([]);
      }
    }
  }

  useEffect(() => {
    mounted.current = true;
    const dialog = document.getElementById("settings-dialog");
    const look = () => {
      setOpen(Boolean(dialog?.open));
      if (!dialog?.open) { dialogTurn.current++; focus.current = null; return; }
      if (!sending.current) setMessage("");
      void load();
    };
    const observer = dialog && new MutationObserver(look);
    observer?.observe(dialog, { attributeFilter: ["open"] });
    look();
    return () => { mounted.current = false; turns.current++; observer?.disconnect(); };
  }, []);

  const hiddenById = new Map(hidden.map(row => [row.id, row]));
  const rows = entries.filter(entry => !roomGroup(entry) && !hiddenById.has(entry.id));
  const hiddenRows = [...hiddenById.values()];

  // After a save the focus comes back to the row that is left. A row has no part of its own that can take the focus (it
  // is a plain div, and there is no summary to open any more), so it goes to the first button of the row: Rename, or
  // Show under "Hidden from the list".
  useLayoutEffect(() => {
    const pending = focus.current;
    if (!pending) return;
    const dialog = document.getElementById("settings-dialog");
    if (!dialog?.open) { focus.current = null; return; }
    const active = document.activeElement;
    if (active && active !== pending.from && active !== document.body && active !== dialog && active !== pending.fallback) {
      focus.current = null;
      return;
    }
    const target = targets.current.get(pending.id)?.[pending.hidden ? "show" : "row"];
    if (target) { focus.current = null; target.focus(); }
    else if (busy === null) {
      const fallback = document.querySelector("#settings-dialog .desktop-window-close button") ??
        document.querySelector("#settings-dialog .settings-close button") ?? dialog;
      pending.fallback = fallback;
      fallback.focus();
      if (pending.hidden) focus.current = null;
    }
  });

  async function save(row, hide, control) {
    if (sending.current) return;
    control.focus();
    const opened = dialogTurn.current;
    sending.current = true;
    setBusy(row.id);
    setMessage("");
    try {
      await request("/api/settings/hidden", { chat: row.id, hidden: hide });
      if (!mounted.current) return;
      turns.current++;
      if (opened === dialogTurn.current && document.getElementById("settings-dialog")?.open
          && document.activeElement === control) focus.current = { id: row.id, hidden: hide, from: control };
      setHidden(current => hide ? [...current.filter(item => item.id !== row.id), { id: row.id, label: row.label }]
        : current.filter(item => item.id !== row.id));
      if (hide) setMessage(`${row.label} is hidden from the list. It stays in its rooms.`);
      void load();
      await refreshUntil(list => !mounted.current || list.some(entry => entry.id === row.id) !== hide).catch(() => false);
    } catch (error) {
      if (mounted.current) setMessage("Could not save. Try again.");
    } finally {
      sending.current = false;
      if (mounted.current) setBusy(null);
    }
  }

  const target = (id, part) => node => {
    const parts = targets.current.get(id) ?? {};
    if (node) parts[part] = node;
    else delete parts[part];
    if (Object.keys(parts).length) targets.current.set(id, parts);
    else targets.current.delete(id);
  };
  // The two arrows keep their signs, and the word of each one stands in the name of the button and in its tool tip. A chat
  // of another computer is not in the order that the page can save, so the arrows look at the local rows alone (the server
  // refuses a move that names one).
  const move = (entry, step, label) => {
    const before = adjacentMove(entries.filter(row => !row.host), entry.id, step);
    return html`<button type="button" class="secondary agent-move" aria-label=${label} title=${label} aria-disabled=${String(before === undefined)}
      onClick=${() => before !== undefined && moveChat(entry.id, before)}>${step < 0 ? "↑" : "↓"}</button>`;
  };
  if (!rows.length && !hiddenRows.length && !message) return null;
  const offered = new Set();
  return html`
    <div class="agents-setting" aria-busy=${String(busy !== null)}>
      <h3>Agents</h3>
      <p class="dialog-note agents-setting-order">The order here is the order in the side menu. A hidden agent keeps its chat.</p>
      ${rows.map(entry => {
        const person = byEntry.get(entry.id);
        const agent = !entry.host && agents.find(item => item.id === person?.id && item.state === "allowed");
        // A chat of another computer stays as it is: the page has no way to rename it, hide it, move it or give it a
        // trophy, and every one of those asks the server for a chat that it does not hold.
        const local = !entry.host;
        const offerId = agent?.id ?? (!local ? entry.id : null);
        const offer = open && offerId && !offered.has(offerId) && offered.add(offerId);
        // The chat name in the rooms stands below the name in small gray letters, and only when it is another one.
        const chat = person?.profile?.name;
        return html`<div class="agents-setting-row" key=${entry.id}>
          <div class="agents-setting-person">
            ${person && html`<${Face} member=${person} />`}
            <span class="agents-setting-names">
              <span class="agents-setting-name">${entry.label}</span>
              ${chat && chat !== entry.label && html`<small class="agents-setting-chat">${chat}</small>`}
            </span>
          </div>
          <div class="agents-setting-actions">
            ${local && html`<button type="button" class="secondary" aria-haspopup="dialog" ref=${target(entry.id, "row")} onClick=${event => {
              event.currentTarget.focus();
              openNames(entry.id);
            }}>Rename</button>`}
            ${local && html`<button type="button" class="secondary" aria-disabled=${String(busy !== null)}
              onClick=${event => save(entry, true, event.currentTarget)}>Hide</button>`}
            ${local && html`<button type="button" class="secondary" aria-haspopup="dialog"
              onClick=${event => openTrophies(entry.id, "list", event.currentTarget)}>Trophies</button>`}
            ${agent && html`<${RemoveAccess} agent=${agent} onDone=${() =>
              (document.querySelector("#settings-dialog .desktop-window-close button") ??
                document.querySelector("#settings-dialog .settings-close button"))?.focus()} />`}
          </div>
          <div class="agents-setting-moves">
            ${local && html`${move(entry, -1, "Move up")} ${move(entry, 1, "Move down")}`}
          </div>
          ${agent && html`<${Connection} key=${agent.id} agent=${agent} />`}
          ${offer && html`<${RuleChoice} key=${offerId} id=${offerId}
            label=${entry.label} remote=${!local} restoreFocus=${() => targets.current.get(entry.id)?.row?.focus()} />`}
        </div>`;
      })}
      ${hiddenRows.length > 0 && html`<h4>Hidden from the list</h4>`}
      ${hiddenRows.map(row => html`<div class="agents-setting-hidden" key=${row.id}>
        <span>${row.label}</span><button type="button" class="secondary" ref=${target(row.id, "show")}
          aria-disabled=${String(busy !== null)} onClick=${event => save(row, false, event.currentTarget)}>Show</button>
        ${open && !offered.has(row.id) && agents.some(agent => agent.id === row.id && agent.state === "allowed") && html`<${RuleChoice}
          id=${row.id} label=${row.label} restoreFocus=${() => targets.current.get(row.id)?.show?.focus()} />`}
      </div>`)}
      <p role="status">${message}</p>
      <p role="status" class=${notice.failed ? "order-note" : "visually-hidden"}>${notice.text}</p>
      <p class="dialog-note">Hiding takes the agent off your list. Remove access takes it off the page and out of its rooms.</p>
    </div>`;
}
