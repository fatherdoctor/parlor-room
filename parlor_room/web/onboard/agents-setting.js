// The agent rows of Settings use the same names and order as the chat list.
import { upcalls } from "../core/legacy-dom.js";
import { useStore } from "../core/store.js";
import { adjacentMove, roomGroup } from "../sessions/arrange.js";
import { openNames, useAgents } from "../sessions/names.js";
import { html } from "../vendor/preact-htm.js";
import { agentsState } from "./join-card.js";

const { moveChat } = upcalls("moveChat");

export function AgentsSetting({ TakeBack }) {
  const entries = useStore(state => state.sessions) ?? [];
  const { byEntry } = useAgents(entries);
  const { agents } = useStore(agentsState);
  const notice = useStore(state => state["ui.orderNotice"]);
  const rows = entries.filter(entry => !roomGroup(entry));
  if (!rows.length) return null;
  const move = (entry, step, label) => {
    const before = adjacentMove(entries, entry.id, step);
    return html`<button type="button" class="secondary" aria-disabled=${String(before === undefined)}
      onClick=${() => before !== undefined && moveChat(entry.id, before)}>${label}</button>`;
  };
  return html`
    <div class="agents-setting">
      <h3>Agents</h3>
      ${rows.map(entry => {
        const agentId = byEntry.get(entry.id)?.id;
        const agent = agents.find(item => item.id === agentId && item.state === "allowed");
        return html`<details class="agents-setting-row" key=${entry.id}>
          <summary>${entry.label}</summary>
          <div class="agents-setting-actions">
            <button type="button" class="secondary" aria-haspopup="dialog" onClick=${event => {
              event.currentTarget.focus();
              openNames(entry.id);
            }}>Name and icon</button>
            ${move(entry, -1, "Move up")} ${move(entry, 1, "Move down")}
          </div>
          ${agent && html`<${TakeBack} agent=${agent} onDone=${() =>
            document.querySelector("#settings-dialog .settings-close button")?.focus()} />`}
        </details>`;
      })}
      <p role="status" class=${notice.failed ? "order-note" : "visually-hidden"}>${notice.text}</p>
      <p class="dialog-note">To permanently remove an agent, leave from its own link, unlink it if available, or edit the host configuration.</p>
    </div>`;
}
