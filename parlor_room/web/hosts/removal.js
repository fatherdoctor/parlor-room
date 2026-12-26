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

export function Removal({ state, onCancel, onConfirm }) {
  const cancel = useRef(null);
  useEffect(() => { cancel.current?.focus?.(); }, []);
  const keydown = event => {
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); onCancel(); }
  };
  return html`<div class="host-removal" role="group" aria-label="Remove host confirmation" onKeyDown=${keydown}>
    ${state.preview ? html`<p>Remove ${state.preview.label}?</p>
      <p>Affected chats:</p>
      ${state.preview.chats.length ? html`<ul>${state.preview.chats.map(chat => html`<li key=${chat.id}>${chat.label}</li>`)}</ul>` : html`<p>None</p>`}
      <dl class="host-removal-counts">
        <dt>Chats</dt><dd>${state.preview.counts.chats}</dd>
        <dt>Room members</dt><dd>${state.preview.counts.room_members}</dd>
        <dt>Open triggers</dt><dd>${state.preview.counts.open_triggers}</dd>
        <dt>Open commands</dt><dd>${state.preview.counts.open_commands}</dd>
      </dl>
      <button type="button" disabled=${state.busy} onClick=${onConfirm}>Confirm removal</button>` : html`<p role="status">${state.error || "Loading removal preview…"}</p>`}
    <button type="button" ref=${cancel} onClick=${onCancel}>Cancel</button>
  </div>`;
}
