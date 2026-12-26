import { request } from "../core/api.js";
import { me } from "../core/me.js";
import { useStore } from "../core/store.js";
import { html, useEffect, useState } from "../vendor/preact-htm.js";

const TRUST = {
  connected: "Connected",
  not_connected: "Not connected",
  never_connected: "Never connected",
  removed: "Removed",
  contested: "Contested",
  needs_update: "Needs update",
};
const text = value => typeof value === "string" ? value : "";

function contactTime(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds)) return "";
  const date = new Date(seconds * 1000);
  return Number.isFinite(date.getTime()) ? date.toLocaleString() : "";
}

export function HostList({ hosts }) {
  return hosts.length ? html`
    <ul class="host-list">
      ${hosts.map(host => {
        const removed = host.trust === "removed";
        const time = contactTime(host.last_contact);
        const chats = Array.isArray(host.chats) ? host.chats : [];
        return html`<li class="host-row" key=${host.id}>
          <h4>${removed ? text(host.id) : text(host.label) || text(host.id)}</h4>
          <p>${TRUST[host.trust] ?? "Unknown status"}</p>
          ${!removed && time ? html`<p>Last contact: ${time}</p>` : null}
          ${!removed && text(host.release) ? html`<p>Release: ${host.release}</p>` : null}
          ${!removed && typeof host.clock_differs === "number" && Number.isFinite(host.clock_differs)
            ? html`<p class="host-warning">Clock differs by ${Math.abs(host.clock_differs)} seconds (${host.clock_differs < 0 ? "behind" : "ahead"}).</p>` : null}
          ${!removed && chats.length ? html`<ul class="host-chats" aria-label="Chats">
            ${chats.map(chat => html`<li key=${chat.id}><span>${text(chat.label) || text(chat.id)}</span> — ${chat.state === "connected" ? "Connected" : "Unavailable"}${text(chat.provider) ? html` (${chat.provider})` : null}</li>`)}
          </ul>` : null}
        </li>`;
      })}
    </ul>` : html`<p class="dialog-note">No remote hosts.</p>`;
}

export function HostsSetting() {
  const person = useStore(me);
  const owner = typeof person.account === "string" && person.account.length > 0 && person.role === "owner"
    && Array.isArray(person.capabilities) && person.capabilities.includes("administer");
  const [opened, setOpened] = useState(0);
  const [result, setResult] = useState(null);
  const revision = person.revision;
  const refresh = () => setOpened(count => count + 1);

  useEffect(() => {
    const open = event => { if (event.target.closest?.("#open-settings")) refresh(); };
    document.addEventListener("click", open);
    return () => document.removeEventListener("click", open);
  }, []);
  useEffect(() => {
    if (!owner || !opened) return undefined;
    let current = true;
    setResult(null);
    request("/api/hosts").then(answer => {
      if (current) setResult({ account: person.account, revision, hosts: answer?.hosts });
    }, error => {
      if (current && error.error === "remote_unavailable") setResult({ account: person.account, revision });
    });
    return () => { current = false; };
  }, [owner, person.account, revision, opened]);

  if (!owner || !result || result.account !== person.account || result.revision !== revision) return null;
  return html`<div class="hosts-setting">
    <h3>Hosts</h3>
    ${!Array.isArray(result.hosts) ? html`<p role="status">Could not load remote hosts. Open Settings again to try again.</p>`
      : html`<${HostList} hosts=${result.hosts} />`}
  </div>`;
}
