// The part "People" of Settings, for an owner: who has access, and what each person may do
// (docs/designs/card-172.md, sections 2, 4.4 and 6). The server decides every change. This page shows what it answered.
//
// GET /api/accounts          {accounts: [{id, label, role, enabled, mail: [pair ID], revision, devices}], mail: [{id, label}], can_add}
// POST /api/accounts/update  {account, revision} and one of role, enabled and mail
// POST /api/accounts         {label}
// POST /api/accounts/link    {account}, in passkey mode: {link, seconds}
import { answered, request } from "../core/api.js";
import { me } from "../core/me.js";
import { useStore } from "../core/store.js";
import { HISTORY_FULL, touchRefusal } from "../core/touch.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { LinkOnce } from "./link-once.js";

const WAIT_MS = 20000;
const ROLES = [
  ["owner", "Owner", "All that an operator may do. Also accounts, roles, mail grants, any device, settings and room members."],
  ["operator", "Operator", "All that a viewer may read. Also sends to sessions, stops a turn, answers prompts and posts to the room."],
  ["viewer", "Viewer", "Reads sessions, history, room posts and granted mail. Sends nothing."],
];
export const roleName = role => ROLES.find(([word]) => word === role)?.[1] ?? role;

// For an act elsewhere in Settings that changed people: the drawn list is loaded again, and a question in it stays.
let loadAgain = () => {};
export const reloadPeople = () => void loadAgain();
const nameOf = account => account.label || account.id;
const grants = account => account.mail ?? [];

// The list can hold the devices or only their number. Without either, the row says nothing about them.
function deviceWords({ devices }) {
  const count = Array.isArray(devices) ? devices.length : devices;
  return Number.isInteger(count) ? `${count} ${count === 1 ? "device" : "devices"}` : null;
}

// Every mailbox that can be granted, and also a granted one that the site no longer names, so that it can be taken away.
function pairsFor(account, pairs) {
  const known = new Set(pairs.map(pair => pair.id));
  return [...pairs, ...grants(account).filter(id => !known.has(id)).map(id => ({ id, label: id }))];
}

function facts(account, pairs) {
  const boxes = pairsFor(account, pairs).filter(pair => grants(account).includes(pair.id)).map(pair => pair.label || pair.id);
  return [roleName(account.role), account.enabled ? "On" : "Off", boxes.join(", ") || "No mailboxes", deviceWords(account)]
    .filter(Boolean).join(" · ");
}

function linkRefusal(error) {
  // core/touch.js has the words for these three.
  if (["touch_cancelled", "touch_failed", "passkey_needed"].includes(error.error)) return error.message;
  if (touchRefusal(error.error)) return touchRefusal(error.error);
  if (error.error === "link_mode") return "No link was made: passkeys are off on this site now.";
  if (error.error === "account_off") return "No link was made: access is off for this account.";
  if (error.error === "history_full") return HISTORY_FULL;
  if (error.status === 401) return "No link was made: you are signed out.";
  if (error.status === 403) return "No link was made: only an owner may do this.";
  if (error.status === 429) return "Too many tries. Wait a little, then try again.";
  return error.status === undefined ? "No answer came. Try again." : "Could not make a link. Try again.";
}

// The command for the terminal. In passkey mode it stands second, behind the link that the page makes itself.
function NewLink({ account, title }) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const code = useRef(null);
  const command = `parlor-room enroll-device CONFIG ${window.location.origin} --account ${account.id}`;

  async function copy() {
    try {
      await navigator.clipboard.writeText(command);
      setNote("Copied.");
    } catch {
      // A page on plain HTTP has no clipboard, and a browser can refuse it.
      if (code.current) window.getSelection().selectAllChildren(code.current);
      setNote("The command is selected. Copy it from here.");
    }
  }

  function toggle() {
    setOpen(!open);
    setNote("");
  }

  return html`
    <div class="account-link">
      <button type="button" class="secondary" aria-expanded=${String(open)} onClick=${toggle}>${title}</button>
      ${!open ? null : !account.enabled ? html`
        <p class="dialog-note">${OFF}</p>
      ` : html`
        <p class="dialog-note">Run this in the terminal of the computer of Parlor Room, with the path of your configuration
          in place of CONFIG. It prints a link that works once. Give it to this person privately.</p>
        <code ref=${code}>${command}</code>
        <button type="button" class="secondary" onClick=${copy}>Copy the command</button>
      `}
      <p class="dialog-note" role="status">${note}</p>
    </div>
  `;
}

const OFF = "Turn access on first. There is no link for an account that is off.";

// The ways to a new sign-in link for one account.
function Links({ account, passkeys, round }) {
  if (!passkeys) return html`<${NewLink} account=${account} title="New link" />`;
  if (!account.enabled) return html`<div class="account-link"><p class="dialog-note">${OFF}</p></div>`;
  return html`
    <${LinkOnce} key=${round} className="account-link" label="Make a sign-in link" path="/api/accounts/link"
                 body=${{ account: account.id }} words=${`make a sign-in link for ${nameOf(account)}`} ready="The link is ready."
                 hint="Works once, for ten minutes. Give it to this person privately."
                 over="The time of the link is over. Make a sign-in link again for a new one." refused=${linkRefusal} />
    <${NewLink} account=${account} title="Use the terminal" />
  `;
}

// What a choice does, before it is sent. It stands right after the choice, so the next Tab reaches it.
function Question({ account, own, passkeys, off, busy, onCancel, onSave }) {
  const id = `ends-${account.id}`;
  // With a passkey nobody needs a new link. While access is off, the passkey does not help either.
  const again = `sign in again with ${own ? "your" : "the"} passkey${off ? " once access is on again" : ""}.`;
  return html`
    <div class="account-question">
      <p id=${id}>${own
        ? `This ends all your own sign-ins, also on this device. ${passkeys ? `You can ${again}` : "You then need a new link from the terminal."}`
        : `This ends all sign-ins of ${nameOf(account)}. ${passkeys ? `This person can ${again}` : "This person then needs a new link."}`}</p>
      <button type="button" class="secondary" onClick=${onCancel}>Cancel</button>
      <button type="button" class="primary" aria-describedby=${id} onClick=${onSave}>${busy ? "Saving…" : "Save"}</button>
    </div>
  `;
}

function Account({ account, pairs, own, passkeys, ends, draft, busy, note, onPick, onCancel, onSave }) {
  const mine = draft?.account.id === account.id ? draft : null;
  const shown = { role: account.role, enabled: account.enabled, mail: grants(account), ...(mine && { [mine.field]: mine.value }) };
  // One change at a time: an open choice keeps every other one closed until it is saved or taken back.
  const closed = field => busy || Boolean(draft && mine?.field !== field);
  const question = field => mine?.field === field
    ? html`<${Question} account=${account} own=${own} passkeys=${passkeys} off=${!shown.enabled} busy=${busy}
                        onCancel=${onCancel} onSave=${onSave} />` : null;
  const boxes = pairsFor(account, pairs);
  const pickBox = (id, on) => onPick(account, "mail", on ? [...shown.mail, id] : shown.mail.filter(item => item !== id));
  return html`
    <details class="account" data-account=${account.id}>
      <summary>
        <span class="account-head">
          <span><span class="account-name">${nameOf(account)}</span>${own ? html` <span class="account-own">You</span>` : null}</span>
          <span class="account-facts">${facts(account, pairs)}</span>
        </span>
      </summary>
      <p class="dialog-note" role="status">${note}</p>
      <fieldset data-field="role" disabled=${closed("role")}>
        <legend>Role</legend>
        ${ROLES.map(([role, label, words]) => html`
          <label class="account-choice" key=${role}>
            <input type="radio" name=${`role-${account.id}`} value=${role} checked=${shown.role === role}
                   onChange=${() => onPick(account, "role", role)} />
            <span>${label} <small>${words}</small></span>
          </label>
        `)}
      </fieldset>
      ${question("role")}
      <fieldset data-field="mail" disabled=${closed("mail")}>
        <legend>Mailboxes</legend>
        ${boxes.map(pair => html`
          <label class="account-choice" key=${pair.id}>
            <input type="checkbox" value=${pair.id} checked=${shown.mail.includes(pair.id)}
                   onChange=${event => pickBox(pair.id, event.target.checked)} />
            <span>${pair.label || pair.id}</span>
          </label>
        `)}
        ${boxes.length ? null : html`<p class="dialog-note">This site has no mailboxes.</p>`}
      </fieldset>
      ${question("mail")}
      <fieldset data-field="enabled" disabled=${closed("enabled")}>
        <legend>Access</legend>
        <label class="account-choice">
          <input type="checkbox" checked=${shown.enabled}
                 onChange=${event => onPick(account, "enabled", event.target.checked)} />
          <span>May sign in</span>
        </label>
      </fieldset>
      ${question("enabled")}
      <${Links} account=${account} passkeys=${passkeys} round=${JSON.stringify([account.revision, ends])} />
    </details>
  `;
}

function same(field, account, value) {
  if (field !== "mail") return account[field] === value;
  return value.length === grants(account).length && value.every(id => grants(account).includes(id));
}

// What a change gives, in the words of the dialog of the touch. A change that only takes away has none. A role is always
// named: the server asks a touch for each change of it.
function givesWords(account, pairs, field, value) {
  const name = nameOf(account);
  if (field === "role") return `make ${name} ${value === "viewer" ? "a" : "an"} ${roleName(value)}`;
  if (field === "enabled") return value ? `turn on access for ${name}` : undefined;
  const added = pairsFor(account, pairs).filter(pair => value.includes(pair.id) && !grants(account).includes(pair.id));
  return added.length ? `give ${name} the mailbox ${added.map(pair => pair.label || pair.id).join(", ")}` : undefined;
}

export function PeopleSetting() {
  const ownId = useStore(state => me(state).account);
  const passkeys = useStore(state => me(state).mode === "passkey");
  const hasChats = useStore(state => state.sessions?.length > 0);
  // Counts what ends a link that is on the screen, beside a change of its account.
  const [ends, setEnds] = useState(0);
  const endLinks = () => setEnds(count => count + 1);
  const [list, setList] = useState(null);
  const [failed, setFailed] = useState(false);
  const [draft, setDraft] = useState(null); // {account, field, value}: the choice that is not saved, on the account it was made on.
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null); // {id, words}: what the last change came to, and at which account.
  const [name, setName] = useState("");
  const root = useRef(null);
  const turns = useRef(0);
  const sending = useRef(false);
  const goBack = useRef(null);

  // "loaded", "absent" when the server has no list for this person, or "failed". Only the newest answer is shown.
  async function load() {
    const turn = ++turns.current;
    try {
      const answer = await answered(request("/api/accounts"), WAIT_MS);
      if (!Array.isArray(answer?.accounts)) throw new Error("The answer holds no accounts");
      if (turn === turns.current) {
        setList(answer);
        setFailed(false);
      }
      return "loaded";
    } catch (error) {
      const absent = [401, 403, 404].includes(error.status) || error.error === "not_built";
      if (turn === turns.current) {
        if (absent) setList(null);
        setFailed(!absent);
      }
      return absent ? "absent" : "failed";
    }
  }

  useEffect(() => {
    loadAgain = load;
    return () => { loadAgain = () => {}; };
  }, []);

  // The page draws Settings before anybody opens it, and perhaps before anybody signed in. So the list is asked for each
  // time the dialog opens, which also brings what another device changed.
  useEffect(() => {
    const dialog = document.getElementById("settings-dialog");
    if (!dialog) return undefined;
    const look = () => {
      if (!dialog.open) return;
      if (!sending.current) {
        setDraft(null);
        setNote(null);
      }
      void load();
    };
    const observer = new MutationObserver(look);
    observer.observe(dialog, { attributeFilter: ["open"] });
    look();
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const dialog = document.getElementById("settings-dialog");
    if (!dialog) return undefined;
    dialog.addEventListener("close", endLinks);
    return () => dialog.removeEventListener("close", endLinks);
  }, []);
  // A refused request empties the list of chats, and the slice `me` keeps the person then.
  useEffect(() => {
    if (!hasChats) endLinks();
  }, [hasChats]);

  // The pressed button went away with its question. The focus goes to the choice, unless the person moved on.
  useLayoutEffect(() => {
    if (busy || draft || !goBack.current) return;
    const { id, field } = goBack.current;
    goBack.current = null;
    if (document.activeElement && document.activeElement !== document.body
        && document.activeElement.id !== "settings-dialog") return;
    const row = [...root.current?.querySelectorAll("[data-account]") ?? []].find(node => node.dataset.account === id);
    const choice = row?.querySelector(`[data-field="${field}"]`);
    (choice?.querySelector("input:checked") ?? choice?.querySelector("input"))?.focus();
  }, [busy, draft]);

  function pick(account, field, value) {
    setNote(null);
    // A new object also when the choice is the saved one again: the browser moved the mark, and this draws it anew.
    setDraft(same(field, account, value) ? null : { account: draft?.account ?? account, field, value });
  }

  function cancel() {
    if (sending.current) return;
    goBack.current = { id: draft.account.id, field: draft.field };
    setDraft(null);
  }

  async function refusal(error) {
    // core/touch.js has the words for these three.
    if (["touch_cancelled", "touch_failed", "passkey_needed"].includes(error.error)) return error.message;
    if (touchRefusal(error.error)) return touchRefusal(error.error);
    if (error.error === "last_owner") return "One owner must stay.";
    if (error.error === "history_full") return HISTORY_FULL;
    if (error.error === "stale") {
      await load();
      return "Changed on another device.";
    }
    if (error.status === 401) return "You are signed out. Nothing was changed.";
    if (error.status === 403) return "Only an owner may do this. Nothing was changed.";
    if (error.status === undefined) {
      // The change can have been made although its answer was lost.
      await load();
      return "No answer came. Look at the list before you try again.";
    }
    return "Could not save. Try again.";
  }

  // One request at a time for the whole part. `id` is the account whose row says what came of it.
  async function send(id, path, body, given, done) {
    if (sending.current) return false;
    sending.current = true;
    setBusy(true);
    setNote(null);
    let words;
    let accepted = false;
    try {
      await answered(request(path, body, given), WAIT_MS);
      accepted = true;
    } catch (error) {
      words = await refusal(error);
    }
    if (accepted) {
      const loaded = await load();
      // Without the new list the revision does not say that the account changed.
      if (loaded !== "loaded") endLinks();
      words = {
        loaded: done,
        absent: "Saved. You are signed out here, or no longer an owner.",
        failed: "Saved. The list could not be loaded again, so it still shows the state before.",
      }[loaded];
    }
    sending.current = false;
    setBusy(false);
    setDraft(null);
    setNote({ id, words });
    return accepted;
  }

  function save(event) {
    // The second press of a double click saves nothing.
    if (event.detail > 1 || sending.current) return;
    const { account, field, value } = draft;
    goBack.current = { id: account.id, field };
    const body = { account: account.id, revision: account.revision, [field]: value };
    void send(account.id, "/api/accounts/update", body, givesWords(account, list?.mail ?? [], field, value), "Saved.");
  }

  async function add(event) {
    event.preventDefault();
    const label = name.trim();
    if (!label || draft) return;
    const added = `Added as a viewer. ${passkeys ? "Make a sign-in link" : "New link"} in the new row ${
      passkeys ? "makes their link." : "has the command for a link."}`;
    if (await send(null, "/api/accounts", { label }, `add ${label}`, added)) setName("");
  }

  if (!list && !failed && !note) return null;
  const accounts = list?.accounts ?? [];
  const pairs = Array.isArray(list?.mail) ? list.mail : [];
  const noteIn = account => note?.id === account.id ? note.words : "";
  return html`
    <div class="people" ref=${root}>
      <h3>People</h3>
      <p class="dialog-note" role="status">${note && !accounts.some(account => account.id === note.id) ? note.words : ""}</p>
      ${failed && !list ? html`
        <p>Could not load the people of this site.</p>
        <button type="button" class="secondary" onClick=${load}>Try again</button>
      ` : null}
      ${accounts.map(account => html`
        <${Account} key=${account.id} account=${account} pairs=${pairs} own=${account.id === ownId} passkeys=${passkeys} ends=${ends} draft=${draft} busy=${busy}
                    note=${noteIn(account)} onPick=${pick} onCancel=${cancel} onSave=${save} />
      `)}
      ${list?.can_add === true ? html`
        <form class="account-add" onSubmit=${add}>
          <label for="account-add-name">Name of a new person</label>
          <input type="text" id="account-add-name" autocomplete="off" required value=${name}
                 onInput=${event => setName(event.target.value)} />
          <button type="submit" class="secondary">Add a person</button>
        </form>
      ` : null}
    </div>
  `;
}
