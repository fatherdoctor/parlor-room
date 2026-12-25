// The part "Devices" of Settings, for everybody: where the person is signed in, and a way to end the access of a lost
// phone. An owner also sees the devices of the others. This device has no button here: settings/dialogs.js has it.
//
// A device is { id, issued, last_used_day, this_device }: `issued` in seconds, the day as "2026-12-20". The slice `me`
// holds the person's own. /api/accounts gives { accounts: [{ id, label }], devices: [{ …, account }] }.
//
// A site that knows passkeys also gives `mode` ("link" or "passkey"), `passkeys` ([{ id, label, syncs, made,
// last_used_day, this }]) and in link mode `passkey_status`, which says why they are off (docs/designs/sign-in.md,
// sections 5 and 11). POST /api/devices/link {} gives { link, seconds } after a touch. A passkey is named with
// /api/passkeys/label and removed with /api/passkeys/remove; lost-device.js has the lost one.
import { answered, request } from "../core/api.js";
import { can, identityEnded, me, refreshMe, setMe } from "../core/me.js";
import { getState, useStore } from "../core/store.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { ANSWER_MS, LostList, LostReport, dayWords, refusal } from "./lost-device.js";

const LIST_FAILED = "Could not load the devices of the other people. Open Settings again to try again.";
const REFUSED = {
  401: "Not signed out: this device has no access now. Open a new sign-in link.",
  403: "Not signed out: your role may not sign out this device.",
};
const LINK_SECONDS = 600;
const PASSKEYS_OFF = {
  name_needed: "Passkeys are off: this site has no name that a passkey can use (HTTPS with a trusted certificate, or parlor.localhost).",
  openssl_needed: "Passkeys are off: they need the program openssl, version 1.1.1 or newer, at /usr/bin/openssl.",
  ready: "Passkeys are off. Turn them on: parlor-room passkeys on",
};

const listOf = value => (Array.isArray(value) ? value.filter(item => typeof item?.id === "string") : []);

function lastUse({ last_used_day: day, this_device: here }) {
  if (here) return "today";
  const parts = /^(\d{4})-(\d\d)-(\d\d)$/.exec(day);
  if (!parts) return "";
  const now = new Date();
  const today = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map(part => String(part).padStart(2, "0")).join("-");
  // The day of the server can be ahead of the day here.
  if (day >= today) return "today";
  return `on ${dayWords(new Date(Date.UTC(parts[1], parts[2] - 1, parts[3], 12)), "UTC")}`;
}

function deviceWords(device) {
  const signedIn = Number.isFinite(device.issued) ? `Signed in on ${dayWords(new Date(device.issued * 1000))}` : "Signed in";
  const used = lastUse(device);
  return used ? `${signedIn}, last used ${used}` : signedIn;
}

function failure(error) {
  // A touch that was not given or not taken, and too many tries, have the words of every passkey act.
  if (error.error?.startsWith("touch_") || error.error === "passkey_needed" || error.status === 429) return refusal(error);
  return REFUSED[error.status] ?? (error.status === undefined
    ? "No answer came. The device may still be signed in. Try again."
    : "Could not sign out the device. Try again.");
}

// The focus can follow a row that changed: it is still on the row, or on something around it (some browsers give a
// pressed button no focus). Else the person is somewhere else by now, and the focus stays there.
function near(row) {
  const at = document.activeElement;
  return !at || !row || row.contains(at) || at.contains(row);
}

// `turn` is not 0 when the row before or after this one went away and the focus comes here. `of` is the name of the
// other person whose device it is, and `passkeys` says that the site signs in with them.
function Device({ device, of, passkeys, turn, onGone }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const sent = useRef(false);
  const drawn = useRef(false);
  const row = useRef(null);
  const opener = useRef(null);
  const cancel = useRef(null);
  const words = `device-${device.id}`;

  // The pressed button goes away with each change, so the focus moves to the one that took its place.
  useLayoutEffect(() => {
    if (drawn.current) (asking ? cancel : opener).current?.focus();
    drawn.current = true;
  }, [asking]);
  useLayoutEffect(() => {
    if (turn) (cancel.current ?? opener.current)?.focus();
  }, [turn]);

  function ask(value) {
    // A request on its way cannot be taken back, so the question stays until its answer.
    if (sent.current) return;
    setAsking(value);
    setNote("");
  }

  async function confirm(event) {
    // The second press of a double click answers no question.
    if (event.detail > 1 || sent.current) return;
    sent.current = true;
    setBusy(true);
    setNote("Signing out…");
    try {
      // Signing out another person's device takes a touch.
      await answered(request("/api/devices/revoke", { device: device.id },
        passkeys && of !== undefined ? `sign out a device of ${of}` : undefined), ANSWER_MS);
    } catch (error) {
      // 404: somebody else signed it out already.
      if (error.status !== 404) {
        sent.current = false;
        setBusy(false);
        setNote(failure(error));
        return;
      }
    }
    onGone(device.id, near(row.current));
  }

  return html`
    <li class="device" ref=${row}>
      <p id=${words}>${device.this_device ? html`<strong>This device</strong>` : null}${deviceWords(device)}</p>
      ${device.this_device ? null : asking ? html`
        <p class="device-line" key="question">Sign it out? ${passkeys ? "It can sign in again with its passkey."
          : "It needs a new access link to sign in again."}</p>
        <div class="device-actions" key="answers">
          <button type="button" class="secondary" ref=${cancel} aria-disabled=${busy ? "true" : undefined}
                  onClick=${() => ask(false)}>Cancel</button>
          <button type="button" class="secondary" aria-describedby=${words} aria-disabled=${busy ? "true" : undefined}
                  onClick=${confirm}>Sign out</button>
        </div>
      ` : html`
        <button type="button" key="ask" class="secondary" ref=${opener} aria-describedby=${words}
                onClick=${() => ask(true)}>Sign out</button>
      `}
      <p class="device-line dialog-note" key="note" role="status">${note}</p>
    </li>
  `;
}

function linkRefusal({ status, error, message }) {
  // core/touch.js has the words for these two.
  if (error === "touch_failed" || error === "passkey_needed") return message;
  if (error === "link_mode") return "No link was made: passkeys are off on this site now.";
  if (error === "touch_needed") return "No link was made: your passkey was not accepted. Try again.";
  if (status === 401) return "No link was made: this device has no access now.";
  if (status === 403) return "No link was made: you may not add a device.";
  if (status === 429) return "Too many tries. Wait a little, then try again.";
  return status === undefined ? "No answer came. Try again." : "Could not make a link. Try again.";
}

// The link is a way in, so only the state of this component holds it. DevicesSetting draws a new one, with a new `key`,
// when Settings closes and when the identity ends.
function AddDevice() {
  const [made, setMade] = useState(null); // {link, seconds}
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const sent = useRef(false);
  const here = useRef(true);
  const opener = useRef(null);
  const box = useRef(null);
  const code = useRef(null);

  useEffect(() => {
    here.current = true;
    return () => { here.current = false; };
  }, []);
  useEffect(() => {
    if (!made) return undefined;
    const timer = setTimeout(() => {
      // The button "Copy" goes away with the link.
      if (box.current?.contains(document.activeElement)) opener.current?.focus();
      setMade(null);
      setNote("The time of the link is over. Add a device again for a new one.");
    }, made.seconds * 1000);
    return () => clearTimeout(timer);
  }, [made]);

  async function add() {
    if (sent.current) return;
    sent.current = true;
    setBusy(true);
    setNote("");
    let words = "";
    let answer = null;
    try {
      answer = await answered(request("/api/devices/link", {}, "add a device"), ANSWER_MS);
      if (typeof answer?.link !== "string" || !answer.link) {
        answer = null;
        words = "Could not make a link. Try again.";
      }
    } catch (error) {
      if (error.error !== "touch_cancelled") words = linkRefusal(error);
    }
    sent.current = false;
    // Settings closed, or the identity ended, while the answer was on its way.
    if (!here.current || identityEnded()) return;
    setBusy(false);
    if (answer) {
      setMade({ link: answer.link, seconds: answer.seconds > 0 ? answer.seconds : LINK_SECONDS });
      words = "The link is ready. Open it on the new device.";
    }
    setNote(words);
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(made.link);
      setNote("Copied.");
    } catch {
      // A page on plain HTTP has no clipboard, and a browser can refuse it. The link can be gone by now.
      if (!code.current) return;
      window.getSelection().selectAllChildren(code.current);
      setNote("The link is selected. Copy it from here.");
    }
  }

  return html`
    <div class="device-add">
      <button type="button" class="secondary" ref=${opener} aria-disabled=${busy ? "true" : undefined}
              onClick=${add}>Add a device</button>
      ${made ? html`
        <div ref=${box}>
          <code ref=${code}>${made.link}</code>
          <button type="button" class="secondary" onClick=${copy}>Copy</button>
          <p class="dialog-note">Works once, for ten minutes.</p>
        </div>
      ` : null}
      <p class="dialog-note" role="status">${note}</p>
    </div>
  `;
}

function passkeyWords({ syncs, last_used_day }) {
  const used = lastUse({ last_used_day });
  return `${syncs ? "syncs" : "this device only"}${used ? `, last used ${used}` : ""}`;
}

// The question of each act on a passkey, in the row. `only` is the one passkey of the person, and `found` is the report
// of this one after it was lost.
function Passkey({ passkey, only, found, mail, turn, onRenamed, onRemoved, onLost, onFound, onClose }) {
  const [asking, setAsking] = useState(null); // "rename", "remove" or "lost"
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const sent = useRef(false);
  const asked = useRef(null);
  const drawn = useRef(false);
  const row = useRef(null);
  const words = `passkey-${passkey.id}`;
  const name = passkey.label || "No name";
  const listed = Boolean(found);

  // The pressed button goes away with each change, so the focus moves to the one that took its place.
  useLayoutEffect(() => {
    if (drawn.current && near(row.current)) {
      row.current.querySelector(asking || listed ? "[data-first]" : `[data-ask="${asked.current}"]`)?.focus();
    }
    drawn.current = true;
  }, [asking, listed]);
  useLayoutEffect(() => {
    if (turn) row.current.querySelector("button")?.focus();
  }, [turn]);

  function ask(value) {
    if (sent.current) return;
    if (value) asked.current = value;
    if (value === "rename") setText(passkey.label ?? "");
    setAsking(value);
    setNote("");
  }

  async function send(event, path, body, touch, done) {
    event.preventDefault();
    // The second press of a double click answers no question.
    if (event.detail > 1 || sent.current) return;
    sent.current = true;
    setBusy(true);
    setNote("");
    try {
      const answer = await answered(request(path, body, touch), ANSWER_MS);
      sent.current = false;
      setBusy(false);
      done(answer);
    } catch (error) {
      sent.current = false;
      setBusy(false);
      if (error.error === "unknown_passkey") return onRemoved(passkey.id, near(row.current), `${name} is gone already.`);
      setNote(refusal(error));
      if (error.status === 401) void refreshMe();
    }
  }

  const rename = event => send(event, "/api/passkeys/label", { passkey: passkey.id, label: text }, undefined, () => {
    setAsking(null);
    onRenamed(passkey.id, text);
  });
  const remove = event => send(event, "/api/passkeys/remove", { passkey: passkey.id }, `remove the passkey "${name}"`,
    () => onRemoved(passkey.id, near(row.current), `${name} is removed.`));
  const lose = event => send(event, "/api/passkeys/lost", { passkey: passkey.id }, `report "${name}" as lost`, answer => {
    setAsking(null);
    onLost(passkey, answer);
  });
  const off = busy ? "true" : undefined;
  const opener = (kind, label) => html`
    <button type="button" class="secondary" data-ask=${kind} aria-describedby=${words} onClick=${() => ask(kind)}>${label}</button>
  `;
  const answers = (label, confirm) => html`
    <div class="device-actions">
      <button type="button" class="secondary" data-first aria-disabled=${off} onClick=${() => ask(null)}>Cancel</button>
      <button type="button" class="secondary" aria-describedby=${words} aria-disabled=${off} onClick=${confirm}>${label}</button>
    </div>
  `;

  return html`
    <li class="device" ref=${row}>
      <p id=${words}><strong>${name}</strong>${passkeyWords(passkey)}</p>
      ${found ? html`
        <${LostList} passkey=${passkey.id} name=${name} found=${found} mail=${mail}
                     onFound=${next => onFound(passkey.id, next)} onClose=${() => onClose(passkey.id)} />
      ` : asking === "rename" ? html`
        <form class="passkey-name" key="rename" onSubmit=${rename}>
          <input data-first aria-label="Name of the passkey" maxlength="60" autocomplete="off" value=${text}
                 onInput=${event => setText(event.currentTarget.value)} />
          <div class="device-actions">
            <button type="button" class="secondary" aria-disabled=${off} onClick=${() => ask(null)}>Cancel</button>
            <button type="submit" class="secondary" aria-disabled=${off}>Save</button>
          </div>
        </form>
      ` : asking === "remove" ? html`
        <p class="device-line" key="remove">Remove it?${passkey.syncs
          ? " It is one passkey on many devices: removing it ends every copy at once." : ""}${passkey.this
          ? " This device is signed out then." : ""}</p>
        ${answers("Remove", remove)}
      ` : asking === "lost" ? html`
        <p class="device-line" key="lost">This ends its sign-ins at once.</p>
        ${answers("Report as lost", lose)}
      ` : html`
        <div class="device-actions" key="openers">
          ${opener("rename", "Rename")}
          ${only ? html`<span class="dialog-note">Removed with <code>parlor-room key</code></span>` : html`
            ${opener("remove", "Remove")}
            ${passkey.this ? null : opener("lost", "This device is lost")}
          `}
        </div>
      `}
      <p class="device-line dialog-note" role="status">${note}</p>
    </li>
  `;
}

function Passkeys({ passkeys, reports, mail, round }) {
  // The lists of lost passkeys that are open, by ID: the passkey is gone from the person, and its row stays for the list.
  const [open, setOpen] = useState({});
  const [said, setSaid] = useState("");
  const [next, setNext] = useState({ id: null, turn: 0 });
  const title = useRef(null);
  const rows = passkeys.filter(({ id }) => !open[id]);
  for (const { passkey, place } of Object.values(open).sort((a, b) => a.place - b.place)) rows.splice(place, 0, passkey);
  // A lost passkey whose list is not open in a row. One that the person has again is not asked about: to ask would
  // remove it.
  const reported = reports.filter(report => !open[report.passkey] && !passkeys.some(({ id }) => id === report.passkey));

  // With no row left to go to, the heading takes the focus.
  useLayoutEffect(() => {
    if (next.turn && next.id === null) title.current?.focus();
  }, [next]);

  // Shown at once; `refreshMe` then brings what the server has.
  const change = edit => {
    const person = getState().me;
    setMe({ ...person, passkeys: edit(listOf(person.passkeys)) });
    void refreshMe();
  };
  const without = id => list => list.filter(item => item.id !== id);
  const goneFocus = id => {
    const at = rows.findIndex(row => row.id === id);
    const neighbor = (rows[at + 1] ?? rows[at - 1])?.id ?? null;
    setNext(({ turn }) => ({ id: neighbor, turn: turn + 1 }));
  };
  const renamed = (id, label) => change(list => list.map(item => (item.id === id ? { ...item, label } : item)));
  const removed = (id, focus, words) => {
    if (focus) goneFocus(id);
    setSaid(words);
    change(without(id));
  };
  const lost = (passkey, found) => {
    const place = rows.findIndex(row => row.id === passkey.id);
    setOpen(all => ({ ...all, [passkey.id]: { passkey, place, found } }));
    setSaid("");
    change(without(passkey.id));
  };
  const listed = (id, found) => setOpen(all => ({ ...all, [id]: { ...all[id], found } }));
  const close = id => {
    goneFocus(id);
    setOpen(({ [id]: closed, ...rest }) => rest);
  };

  return html`
    <div class="device-person">
      <h4 id="passkeys-title" tabindex="-1" ref=${title}>Your passkeys</h4>
      <p class="dialog-note">New phone? Add the new device first, then remove the old passkey.</p>
      ${rows.length ? html`
        <ul class="device-list" role="list" aria-labelledby="passkeys-title">
          ${rows.map(passkey => html`
            <${Passkey} key=${passkey.id} passkey=${passkey} only=${passkeys.length === 1} found=${open[passkey.id]?.found}
                        mail=${mail} turn=${next.id === passkey.id ? next.turn : 0} onRenamed=${renamed} onRemoved=${removed}
                        onLost=${lost} onFound=${listed} onClose=${close} />
          `)}
        </ul>
      ` : html`<p class="dialog-note">You have none yet.</p>`}
      ${reported.length ? html`
        <ul class="device-list" role="list" aria-label="Lost passkeys">
          ${reported.map(report => html`<${LostReport} key=${report.passkey} report=${report} mail=${mail} />`)}
        </ul>
      ` : null}
      <p class="dialog-note" role="status">${said}</p>
      <${AddDevice} key=${round} />
    </div>
  `;
}

export function DevicesSetting() {
  const person = useStore(me);
  const hasChats = useStore(state => state.sessions?.length > 0);
  // Counts what ends a link that is on the screen.
  const [ends, setEnds] = useState(0);
  const owner = useStore(state => can("administer", state));
  const [opened, setOpened] = useState(0);
  const [others, setOthers] = useState(null);
  const [failed, setFailed] = useState(false);
  // An id is never used again, so an answer from before a sign-out cannot bring a row back.
  const [gone, setGone] = useState(() => new Set());
  const [ended, setEnded] = useState(false);
  const [next, setNext] = useState({ id: null, turn: 0 });
  const title = useRef(null);
  const order = useRef([]);

  const left = value => listOf(value).filter(({ id }) => !gone.has(id));
  const known = listOf(person.devices).length > 0;
  const own = left(person.devices).sort((a, b) => Boolean(b.this_device) - Boolean(a.this_device));
  const people = owner && others ? listOf(others.accounts).filter(({ id }) => id !== person.account)
    .map(({ id, label }) => ({ id, label, devices: left(others.devices).filter(({ account }) => account === id) }))
    .filter(({ devices }) => devices.length) : [];
  order.current = [own, ...people.map(({ devices }) => devices)].flat().filter(device => !device.this_device).map(({ id }) => id);

  // The dialog is drawn once, when the page starts, and an old list is of no use. So each opening asks again.
  useEffect(() => {
    const look = event => {
      if (!event.target.closest?.("#open-settings")) return;
      setOpened(count => count + 1);
      setEnded(false);
    };
    document.addEventListener("click", look);
    return () => document.removeEventListener("click", look);
  }, []);
  useEffect(() => {
    const dialog = document.getElementById("settings-dialog");
    if (!dialog) return undefined;
    const close = () => setEnds(count => count + 1);
    dialog.addEventListener("close", close);
    return () => dialog.removeEventListener("close", close);
  }, []);
  // A refused request empties the list of chats, and the slice `me` keeps the person then.
  useEffect(() => {
    if (!hasChats) setEnds(count => count + 1);
  }, [hasChats]);
  useEffect(() => {
    if (!opened || !owner || !known) return undefined;
    let current = true;
    setFailed(false);
    answered(request("/api/accounts"), ANSWER_MS).then(
      answer => { if (current) setOthers(answer); },
      () => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [opened, owner, known, person.account]);

  // With no button left, the heading takes the focus.
  useLayoutEffect(() => {
    if (next.turn && next.id === null) title.current?.focus();
  }, [next]);

  function remove(id, focus) {
    const at = order.current.indexOf(id);
    const neighbor = order.current[at + 1] ?? order.current[at - 1] ?? null;
    setGone(ids => new Set(ids).add(id));
    setEnded(true);
    if (person.mode === "passkey") void refreshMe();
    if (focus) setNext(({ turn }) => ({ id: neighbor, turn: turn + 1 }));
  }

  // A server from before has no devices in its answer.
  if (!known) return null;
  const rows = (devices, of) => devices.map(device => html`
    <${Device} key=${device.id} device=${device} of=${of} passkeys=${person.mode === "passkey"}
               turn=${next.id === device.id ? next.turn : 0} onGone=${remove} />
  `);
  // The names of the mailboxes, for what a lost passkey allowed: an owner has all of them, a person the own ones.
  const mail = new Map([...listOf(person.mail), ...listOf(others?.mail)].map(({ id, label }) => [id, label || id]));
  return html`
    <h3 id="devices-title" tabindex="-1" ref=${title}>Devices</h3>
    ${person.mode === "passkey" ? html`
      <${Passkeys} passkeys=${listOf(person.passkeys)} reports=${person.lost ?? []} mail=${mail} round=${JSON.stringify([person.account, person.role, person.revision, ends])} />
    ` : person.mode === "link" ? html`
      <p class="dialog-note device-mode">${PASSKEYS_OFF[person.passkey_status] ?? "Passkeys are off."}</p>
    ` : null}
    <p class="dialog-note">Where you are signed in.</p>
    <ul class="device-list" role="list" aria-labelledby="devices-title">${rows(own)}</ul>
    ${people.map(({ id, label, devices }) => html`
      <div class="device-person" key=${id}>
        <h4 id=${`devices-of-${id}`}>${label || "No name"}</h4>
        <ul class="device-list" role="list" aria-labelledby=${`devices-of-${id}`}>${rows(devices, label || "No name")}</ul>
      </div>
    `)}
    <p class="dialog-note" role="status">${ended ? "The device is signed out." : owner && failed ? LIST_FAILED : ""}</p>
  `;
}
