// The part "Devices" of Settings, for everybody: where the person is signed in, and a way to end the access of a lost
// phone. An owner also sees the devices of the others. This device has no button here: settings/dialogs.js has it.
//
// A device is { id, issued, last_used_day, this_device }: `issued` in seconds, the day as "2026-12-20". The slice `me`
// holds the person's own. /api/accounts gives { accounts: [{ id, label }], devices: [{ …, account }] }.
//
// A site that knows passkeys also gives `mode` ("link" or "passkey"), `passkeys` ([{ id, label, syncs, made,
// last_used_day, this }]) and in link mode `passkey_status`, which says why they are off (docs/designs/sign-in.md,
// sections 5 and 11). POST /api/devices/link {} gives { link, seconds } after a touch.
import { answered, request } from "../core/api.js";
import { can, identityEnded, me } from "../core/me.js";
import { useStore } from "../core/store.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { qrCells } from "./qr.js";

const ANSWER_MS = 20000;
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

// The year is there only when it is not this one. A stored day has no time zone, so it is read and written in UTC.
function dayWords(date, timeZone) {
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
  return new Intl.DateTimeFormat(undefined, { day: "numeric", month: "long", year, timeZone }).format(date);
}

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

const failure = error => REFUSED[error.status] ?? (error.status === undefined
  ? "No answer came. The device may still be signed in. Try again."
  : "Could not sign out the device. Try again.");

// `turn` is not 0 when the row before or after this one went away and the focus comes here.
function Device({ device, turn, onGone }) {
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
      await answered(request("/api/devices/revoke", { device: device.id }), ANSWER_MS);
    } catch (error) {
      // 404: somebody else signed it out already.
      if (error.status !== 404) {
        sent.current = false;
        setBusy(false);
        setNote(failure(error));
        return;
      }
    }
    // The person can be somewhere else by now, and the focus then stays there. Some browsers give a pressed button no
    // focus: it is then on something around the row.
    const at = document.activeElement;
    onGone(device.id, !at || !row.current || row.current.contains(at) || at.contains(row.current));
  }

  return html`
    <li class="device" ref=${row}>
      <p id=${words}>${device.this_device ? html`<strong>This device</strong>` : null}${deviceWords(device)}</p>
      ${device.this_device ? null : asking ? html`
        <p class="device-line" key="question">Sign it out? It needs a new access link to sign in again.</p>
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

const QUIET = 4; // The light cells around a code, which a camera needs to find it.

// Dark on white whatever the look and the theme are, because not every camera reads a light code on a dark ground.
function Scan({ cells }) {
  const side = cells.length + 2 * QUIET;
  // One box for each run of dark cells in a row.
  const boxes = cells.flatMap((row, y) => [...row.join("").matchAll(/1+/g)].map(({ 0: { length }, index }) =>
    `M${index + QUIET} ${y + QUIET}h${length}v1h-${length}z`));
  return html`
    <svg class="device-scan" role="img" aria-label="Scan this with the new device" viewBox=${`0 0 ${side} ${side}`}
         shape-rendering="crispEdges">
      <rect width=${side} height=${side} fill="white" />
      <path d=${boxes.join("")} fill="black" />
    </svg>
  `;
}

// The link is a way in, so only the state of this component holds it, as text and as a code. DevicesSetting draws a new
// one, with a new `key`, when Settings closes and when the identity ends.
function AddDevice() {
  const [made, setMade] = useState(null); // {link, cells, seconds}, and `cells` is null for a link too long for a code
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
      const seconds = answer.seconds > 0 ? Math.min(answer.seconds, LINK_SECONDS) : LINK_SECONDS;
      setMade({ link: answer.link, cells: qrCells(answer.link), seconds });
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
          ${made.cells ? html`<${Scan} cells=${made.cells} />` : null}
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

function Passkeys({ passkeys, round }) {
  return html`
    <div class="device-person">
      <h4 id="passkeys-title">Your passkeys</h4>
      ${passkeys.length ? html`
        <ul class="device-list" role="list" aria-labelledby="passkeys-title">
          ${passkeys.map(passkey => html`
            <li class="device" key=${passkey.id}><p><strong>${passkey.label || "No name"}</strong>${passkeyWords(passkey)}</p></li>
          `)}
        </ul>
      ` : html`<p class="dialog-note">You have none yet.</p>`}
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
    if (focus) setNext(({ turn }) => ({ id: neighbor, turn: turn + 1 }));
  }

  // A server from before has no devices in its answer.
  if (!known) return null;
  const rows = devices => devices.map(device => html`
    <${Device} key=${device.id} device=${device} turn=${next.id === device.id ? next.turn : 0} onGone=${remove} />
  `);
  return html`
    <h3 id="devices-title" tabindex="-1" ref=${title}>Devices</h3>
    ${person.mode === "passkey" ? html`
      <${Passkeys} passkeys=${listOf(person.passkeys)} round=${JSON.stringify([person.account, person.role, person.revision, ends])} />
    ` : person.mode === "link" ? html`
      <p class="dialog-note device-mode">${PASSKEYS_OFF[person.passkey_status] ?? "Passkeys are off."}</p>
    ` : null}
    <p class="dialog-note">Where you are signed in.</p>
    <ul class="device-list" role="list" aria-labelledby="devices-title">${rows(own)}</ul>
    ${people.map(({ id, label, devices }) => html`
      <div class="device-person" key=${id}>
        <h4 id=${`devices-of-${id}`}>${label || "No name"}</h4>
        <ul class="device-list" role="list" aria-labelledby=${`devices-of-${id}`}>${rows(devices)}</ul>
      </div>
    `)}
    <p class="dialog-note" role="status">${ended ? "The device is signed out." : owner && failed ? LIST_FAILED : ""}</p>
  `;
}
