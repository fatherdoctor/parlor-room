// Remote host management in Settings and read-only host context in the chat menu.
import { provide } from "../core/slots.js";
import { getState, useStore } from "../core/store.js";
import { html, useEffect, useState } from "../vendor/preact-htm.js";
import { contactTime, HostsSetting } from "./host-list.js";

export function HostContext({ entry, entries = [], connection, streamStatus }) {
  const host = entry?.host;
  if (!host) return null;
  const name = typeof host.label === "string" && host.label || "Remote computer";
  // A connected computer can still have no usable snapshot of this chat (parlor_room/remote/adapter.py).
  const status = host.state === "connected" && connection === "connecting" ? "Connecting…"
    : host.state === "connected" && connection === "connected" && streamStatus === "Waiting for remote session"
    ? streamStatus : host.state === "connected" && connection === "connected" && streamStatus !== "Remote host disconnected"
    ? "Connected" : host.state === "never_connected" ? "Never connected" : "Not connected";
  const siblings = typeof host.id === "string" && host.id
    ? entries.filter(row => row.id !== entry.id && row.host?.id === host.id) : [];
  const contact = contactTime(host.last_contact);
  const drift = typeof host.clock_differs === "number" && Number.isFinite(host.clock_differs) ? host.clock_differs : null;
  return html`<section class="host-context" role="group" aria-label="Remote host context">
    <p>Computer: ${name}</p><p>Status: ${status}</p><p>Read-only</p>
    ${contact && html`<p>Last contact: ${contact}</p>`}
    ${drift !== null && html`<p>Clock differs by ${Math.abs(drift)} seconds (${drift < 0 ? "behind" : "ahead"}).</p>`}
    ${siblings.length > 0 && html`<p>Other visible chats:</p><ul>${siblings.map(row => html`<li key=${row.id}>${row.label}</li>`)}</ul>`}
  </section>`;
}

function SelectedHostContext() {
  const entries = useStore(state => state.sessions) ?? [];
  const activeId = useStore(state => state.activeId);
  const entry = entries.find(row => row.id === activeId);
  const [, redraw] = useState(0);
  // Session stream state is mutated in place, so store notifications alone cannot follow it.
  useEffect(() => {
    const dot = document.getElementById("status-dot");
    const status = document.getElementById("session-status-text");
    if (!entry?.host || !dot || !status) return;
    const current = () => {
      const chat = getState().chats?.[activeId];
      return JSON.stringify([chat?.connection, chat?.status]);
    };
    let previous = current();
    const observer = new MutationObserver(() => {
      const next = current();
      if (previous !== next) {
        previous = next;
        redraw(value => value + 1);
      }
    });
    observer.observe(dot, { attributes: true });
    observer.observe(status, { childList: true, characterData: true, subtree: true });
    return () => observer.disconnect();
  }, [entry, activeId]);
  const stream = getState().chats?.[activeId];
  return html`<${HostContext} entry=${entry} entries=${entries}
    connection=${stream?.connection} streamStatus=${stream?.status} />`;
}

export function init() {
  provide("settings", { id: "hosts", order: 60, needs: "administer", component: HostsSetting });
  provide("menu:session", { id: "host-context", order: 10, component: SelectedHostContext });
}
