import { request } from "../core/api.js";
import { html, useEffect, useRef } from "../vendor/preact-htm.js";

const hostId = /^h[0-9a-f]{12}$/;
const chatId = /^[A-Za-z0-9_-]{1,64}$/;
const countKeys = ["chats", "room_members", "open_triggers", "open_commands"];
const keys = (value, names) => Object.keys(value).length === names.length && names.every(name => Object.hasOwn(value, name));
const whole = n => Number.isSafeInteger(n) && n >= 0;
export const eligible = host => host?.trust !== "removed" && hostId.test(host?.id ?? "")
  && typeof host.label === "string" && host.label.length > 0 && whole(host.revision) && host.revision > 0;

export function validPreview(value, host) {
  if (!value || typeof value !== "object" || Array.isArray(value) || value.id !== host.id
      || !keys(value, ["id", "revision", "label", "chats", "counts"]) || value.label !== host.label || value.revision !== host.revision || !whole(value.revision)
      || !Array.isArray(value.chats) || !value.counts || typeof value.counts !== "object"
      || Array.isArray(value.counts) || !keys(value.counts, countKeys) || !countKeys.every(key => whole(value.counts[key]))
      || value.counts.chats !== value.chats.length) return false;
  const ids = new Set();
  return value.chats.every(chat => chat && typeof chat === "object" && !Array.isArray(chat) && keys(chat, ["id", "label"]) && chatId.test(chat.id ?? "")
    && typeof chat.label === "string" && chat.label.length > 0 && !ids.has(chat.id) && ids.add(chat.id));
}

export const previewHost = host => request(`/api/hosts/preview?${new URLSearchParams({ id: host.id })}`);
export const removeHost = preview => request("/api/hosts/remove", { id: preview.id, revision: preview.revision });
export const removedAnswer = value => value && typeof value === "object" && !Array.isArray(value)
  && Object.keys(value).length === 1 && value.ok === true;

function removalSummary({ label, chats, counts }) {
  const affected = counts.chats
    ? `Its ${counts.chats} ${counts.chats === 1 ? "chat leaves" : "chats leave"} the list: ${chats.map(chat => chat.label).join(", ")}. `
    : "";
  const other = [
    [counts.room_members, "room member"],
    [counts.open_triggers, "open trigger"],
    [counts.open_commands, "open command"],
  ].filter(([count]) => count > 0).map(([count, name]) => `${count} ${name}${count === 1 ? "" : "s"}`);
  const extra = other.length ? `Also affected: ${other.join(", ")}. ` : "";
  return `Remove ${label}? ${affected}${extra}It has to be connected again with a new code.`;
}

export function Removal({ state, onCancel, onConfirm }) {
  const cancel = useRef(null);
  useEffect(() => { cancel.current?.focus?.(); }, []);
  const keydown = event => {
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); onCancel(); }
  };
  return html`<div class="host-removal" role="group" aria-label="Remove computer confirmation" onKeyDown=${keydown}>
    ${state.preview ? html`<p>${removalSummary(state.preview)}</p>` : html`<p role="status">${state.error || "Loading removal preview…"}</p>`}
    <div class="device-actions">
      <button type="button" class="secondary" ref=${cancel} onClick=${onCancel}>Cancel</button>
      ${state.preview && html`<button type="button" class="primary" disabled=${state.busy} onClick=${onConfirm}>Confirm removal</button>`}
    </div>
  </div>`;
}
