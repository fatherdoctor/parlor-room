// The agent rows of Settings use the same names and order as the chat list.
import { request } from "../core/api.js";
import { upcalls } from "../core/legacy-dom.js";
import { useStore } from "../core/store.js";
import { refreshUntil } from "../rooms/new-room.js";
import { adjacentMove, roomGroup } from "../sessions/arrange.js";
import { openNames, useAgents } from "../sessions/names.js";
import { openTrophies } from "../trophies/window.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { agentsState } from "./join-card.js";

const { moveChat } = upcalls("moveChat");

export function AgentsSetting({ TakeBack }) {
  const entries = useStore(state => state.sessions) ?? [];
  const { byEntry } = useAgents(entries);
  const { agents } = useStore(agentsState);
  const notice = useStore(state => state["ui.orderNotice"]);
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
    const target = targets.current.get(pending.id)?.[pending.hidden ? "show" : "summary"];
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
  const move = (entry, step, label) => {
    const before = adjacentMove(entries, entry.id, step);
    return html`<button type="button" class="secondary agent-action" data-icon=${step < 0 ? "↑" : "↓"} aria-label=${label} title=${label} aria-disabled=${String(before === undefined)}
      onClick=${() => before !== undefined && moveChat(entry.id, before)}>${label}</button>`;
  };
  if (!rows.length && !hiddenRows.length && !message) return null;
  return html`
    <div class="agents-setting" aria-busy=${String(busy !== null)}>
      <h3>Agents</h3>
      ${rows.map(entry => {
        const agentId = byEntry.get(entry.id)?.id;
        const agent = agents.find(item => item.id === agentId && item.state === "allowed");
        return html`<details class="agents-setting-row" key=${entry.id}>
          <summary ref=${target(entry.id, "summary")}>${entry.label}</summary>
          <div class="agents-setting-actions">
            <button type="button" class="secondary agent-action" data-icon="✎" aria-label="Name and icon" title="Name and icon" aria-haspopup="dialog" onClick=${event => {
              event.currentTarget.focus();
              openNames(entry.id);
            }}>Name and icon</button>
            ${move(entry, -1, "Move up")} ${move(entry, 1, "Move down")}
            ${!entry.host && html`<button type="button" class="secondary agent-action" data-icon="★" aria-label="Trophies" title="Trophies" aria-haspopup="dialog"
              onClick=${event => openTrophies(entry.id, "give", event.currentTarget)}>Trophies</button>`}
            <button type="button" class="secondary agent-action" data-icon="−" aria-label="Hide from the list" title="Hide from the list" aria-disabled=${String(busy !== null)}
              onClick=${event => save(entry, true, event.currentTarget)}>Hide from the list</button>
          </div>
          ${agent && html`<${TakeBack} agent=${agent} onDone=${() =>
            (document.querySelector("#settings-dialog .desktop-window-close button") ??
              document.querySelector("#settings-dialog .settings-close button"))?.focus()} />`}
        </details>`;
      })}
      ${hiddenRows.length > 0 && html`<h4>Hidden from the list</h4>`}
      ${hiddenRows.map(row => html`<div class="agents-setting-hidden" key=${row.id}>
        <span>${row.label}</span><button type="button" class="secondary agent-action" data-icon="+" aria-label="Show in the list" title="Show in the list" ref=${target(row.id, "show")}
          aria-disabled=${String(busy !== null)} onClick=${event => save(row, false, event.currentTarget)}>Show in the list</button>
      </div>`)}
      <p role="status">${message}</p>
      <p role="status" class=${notice.failed ? "order-note" : "visually-hidden"}>${notice.text}</p>
      <p class="dialog-note">To permanently remove an agent, run parlor-room leave or parlor-room unlink, or edit the host configuration.</p>
    </div>`;
}
