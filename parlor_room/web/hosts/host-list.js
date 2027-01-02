import { request } from "../core/api.js";
import { me } from "../core/me.js";
import { getState, subscribe, useStore } from "../core/store.js";
import { upcalls } from "../core/legacy-dom.js";
import { eligible, previewHost, removeHost, removedAnswer, Removal, validPreview } from "./removal.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const TRUST = {
  connected: "Connected",
  not_connected: "Not connected",
  never_connected: "Never connected",
  removed: "Removed",
  contested: "Contested",
  needs_update: "Needs update",
};
const text = value => typeof value === "string" ? value : "";

export function contactTime(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds)) return "";
  const date = new Date(seconds * 1000);
  if (!Number.isFinite(date.getTime())) return "";
  if (date.toDateString() === new Date().toDateString()) {
    return `today, ${date.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}`;
  }
  return date.toLocaleDateString();
}

export function HostList({ hosts, removal, onRemove, onCancel, onConfirm }) {
  return hosts.length ? html`
    <ul class="host-list">
      ${hosts.map(host => {
        const removed = host.trust === "removed";
        const time = contactTime(host.last_contact);
        const chats = Array.isArray(host.chats) ? host.chats : [];
        return html`<li class="host-row" key=${host.id}>
          <div class="host-row-header">
            <h4>${removed ? text(host.id) : text(host.label) || text(host.id)}</h4>
            ${eligible(host) ? html`<button type="button" class="secondary" onClick=${event => onRemove(host, event.currentTarget)}>Remove</button>` : null}
          </div>
          <p>${TRUST[host.trust] ?? "Unknown status"}</p>
          ${!removed && time ? html`<p>Last contact: ${time}</p>` : null}
          ${!removed && text(host.release) ? html`<p>Version: ${host.release}</p>` : null}
          ${!removed && typeof host.clock_differs === "number" && Number.isFinite(host.clock_differs)
            ? html`<p class="host-warning">Clock differs by ${Math.abs(host.clock_differs)} seconds (${host.clock_differs < 0 ? "behind" : "ahead"}).</p>` : null}
          ${!removed && chats.length ? html`<ul class="host-chats" aria-label="Chats">
            ${chats.map(chat => {
              const provider = text(chat.provider);
              return html`<li key=${chat.id}><span>${text(chat.label) || text(chat.id)}</span> — ${chat.state === "connected" ? "Connected" : "Unavailable"}${provider ? ` · ${provider[0].toUpperCase()}${provider.slice(1)}` : ""}</li>`;
            })}
          </ul>` : null}
          ${removal?.id === host.id ? html`<${Removal} state=${removal} onCancel=${onCancel} onConfirm=${onConfirm} />` : null}
        </li>`;
      })}
    </ul>` : html`<p class="dialog-note">No remote computers.</p>`;
}

export function HostsSetting() {
  const person = useStore(me);
  const owner = typeof person.account === "string" && person.account.length > 0 && person.role === "owner"
    && Array.isArray(person.capabilities) && person.capabilities.includes("administer");
  const [opened, setOpened] = useState(0);
  const [result, setResult] = useState(null);
  const revision = person.revision;
  const [removal, setRemoval] = useState(null);
  const flow = useRef({ token: 0, active: null, opener: null, pending: false, loads: 0 });
  const heading = useRef(null);
  const invalidate = (focus = false) => {
    const old = flow.current;
    old.token += 1;
    old.active = null;
    setRemoval(null);
    if (focus) old.opener?.focus?.();
    old.opener = null;
  };
  const current = (token, account, rev) => {
    const now = me(getState());
    return flow.current.token === token && now.account === account && now.role === "owner"
      && now.revision === rev && Array.isArray(now.capabilities) && now.capabilities.includes("administer")
      && (!document.getElementById("settings-dialog") || document.getElementById("settings-dialog").open);
  };
  const begin = (host, opener) => {
    if (flow.current.pending || result.load !== flow.current.loads) return;
    invalidate();
    const token = flow.current.token;
    flow.current.opener = opener;
    setRemoval({ id: host.id });
    previewHost(host).then(answer => {
      if (!current(token, person.account, revision)) return;
      if (!validPreview(answer, host)) {
        setRemoval({ id: host.id, error: "Preview changed or was invalid. Reopen Settings and try again." });
        return;
      }
      flow.current.active = answer;
      setRemoval({ id: host.id, preview: answer });
    }, () => {
      if (current(token, person.account, revision)) { flow.current.active = null; setRemoval({ id: host.id, error: "Could not load preview. Cancel and try again." }); }
    });
  };
  const confirm = () => {
    const preview = flow.current.active;
    const token = flow.current.token;
    if (!preview?.counts || !current(token, person.account, revision)) return;
    flow.current.active = null;
    flow.current.pending = true;
    setRemoval({ id: preview.id, preview, busy: true });
    removeHost(preview).then(answer => {
      flow.current.pending = false;
      // Cancel or another section takes the question away, but not the removal. So the list is read again for the same owner.
      if (!current(flow.current.token, person.account, revision)) return;
      if (!removedAnswer(answer)) throw new Error("Invalid removal response");
      // The buttons of the row go away. After a Cancel the focus moves only from within this section.
      const asks = token === flow.current.token || heading.current?.parentNode.contains?.(document.activeElement);
      invalidate();
      if (asks) heading.current?.focus?.();
      refresh();
      void upcalls("refreshSessionSummaries").refreshSessionSummaries();
    }).catch(() => {
      flow.current.pending = false;
      if (current(token, person.account, revision)) setRemoval({ id: preview.id, error: "Removal could not be confirmed. Cancel and request a new preview." });
      else if (current(flow.current.token, person.account, revision)) refresh();
    });
  };
  const refresh = () => {
    flow.current.loads += 1;
    setOpened(count => count + 1);
  };

  useLayoutEffect(() => {
    const open = () => { invalidate(); refresh(); };
    const navigate = event => {
      if (event.target.closest?.(".settings-nav")) invalidate();
    };
    const dialog = document.getElementById("settings-dialog");
    const close = () => { flow.current.loads += 1; invalidate(); };
    dialog?.addEventListener("close", close);
    let identity = JSON.stringify([me(getState()).account, me(getState()).role, me(getState()).revision, me(getState()).capabilities]);
    const unsubscribe = subscribe(state => {
      const next = JSON.stringify([state.me.account, state.me.role, state.me.revision, state.me.capabilities]);
      if (next !== identity) { identity = next; flow.current.loads += 1; invalidate(); setResult(null); }
    });
    document.addEventListener("settings-open", open);
    document.addEventListener("click", navigate);
    return () => {
      document.removeEventListener("settings-open", open);
      document.removeEventListener("click", navigate);
      dialog?.removeEventListener("close", close);
      unsubscribe();
      flow.current.token += 1;
    };
  }, []);
  useEffect(() => {
    if (!owner || !opened) return undefined;
    let current = true;
    const load = ++flow.current.loads;
    request("/api/hosts").then(answer => {
      if (current && load === flow.current.loads) { invalidate(); setResult({ account: person.account, revision, load, hosts: answer?.hosts }); }
    }, error => {
      if (current && load === flow.current.loads) { invalidate(); setResult(error?.status === 404 ? null : { account: person.account, revision }); }
    });
    return () => { current = false; };
  }, [owner, person.account, revision, opened]);

  if (!owner || !result || result.account !== person.account || result.revision !== revision) return null;
  return html`<div class="hosts-setting">
    <h3 tabindex="-1" ref=${heading}>Computers</h3>
    ${!Array.isArray(result.hosts) ? html`<p role="status">Could not load remote computers. Open Settings again to try again.</p>`
      : html`<${HostList} hosts=${result.hosts} removal=${removal} onRemove=${begin} onCancel=${() => invalidate(true)} onConfirm=${confirm} />`}
  </div>`;
}
