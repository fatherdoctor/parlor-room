// The part "Devices" of Settings, for everybody: one colored box per device, combining each passkey with the sign-ins
// that stand in it and holding the sign-out of the device in use. An owner also sees the devices of other people.
//
// A device is { id, issued, last_used_day, name, kind, passkey, this, this_device }: `issued` in seconds, the day as
// "2026-12-20", `kind` in ("computer", "phone", "tablet", null). The slice `me` holds the person's own. /api/accounts
// gives { accounts: [{ id, label }], devices: [{ …, account }] }.
//
// In passkey mode `me` also carries `passkeys` ([{ id, label, syncs, made, last_used_day, kind, this }]) and `lost`.
// In link mode `passkey_status` says why passkeys are off. POST /api/devices/link {} gives { link, seconds } after a
// touch. A passkey is named with /api/passkeys/label and removed with /api/passkeys/remove; lost-device.js has the
// lost-device clean-up list.
import { answered, request } from "../core/api.js";
import { can, me, refreshMe, setMe, signOut } from "../core/me.js";
import { getState, useStore } from "../core/store.js";
import { HISTORY_FULL, touchRefusal } from "../core/touch.js";
import { html, useEffect, useLayoutEffect, useMemo, useRef, useState } from "../vendor/preact-htm.js";
import { ConnectCards, followWaiting } from "./connect.js";
import { buildOtherBoxes, buildOwnBoxes, failure, isHere, joinNames, kindColor, listOf, near, passkeyName, stateWords } from "./devices_parts.js";
import { ANSWER_MS, LinkOnce } from "./link-once.js";
import { LostList, LostReport, refusal } from "./lost-device.js";
import { loadAccounts, ownerAccounts } from "./people.js";
import { qrCells } from "./qr.js";

const CONNECT_MS = 3000; // How often the requests of new devices are asked for while this part shows.
const PASSKEYS_OFF = {
  name_needed: "Passkeys are off: this site has no name that a passkey can use (HTTPS with a trusted certificate, or parlor.localhost).",
  openssl_needed: "Passkeys are off: they need the program openssl, version 1.1.1 or newer, at /usr/bin/openssl.",
  ready: "Passkeys are off. Turn them on: parlor-room passkeys on",
};

// A device that was not used for 30 days or more is a device that nobody uses now: its dot is gray, and no new word
// says so. The device in use is green whatever its last day; a box that is signed out already stands gray; and a box
// whose day is not known stays green, since nothing says that it is old. The clock is read where the box is drawn, as
// the state words of devices_parts.js read it.
const IDLE_DAYS = 30;
const DAY = /^\d{4}-\d\d-\d\d$/;
const atNoon = (year, month, day) => Date.UTC(year, month - 1, day, 12);

// The day the state line of a box shows: the newest day of its sign-ins.
const lastDay = box => box.sessions.map(item => item.last_used_day)
  .filter(day => typeof day === "string" && DAY.test(day)).sort().at(-1) ?? null;

// Whether the dot of the box is gray: a box that is signed in, is not the one in use, and whose last day is 30 days or
// more before today. Both days are read at noon, so the hour of the clock changes nothing.
function idle(box, now) {
  const day = lastDay(box);
  if (!day || box.here || !box.signedIn) return false;
  const then = atNoon(+day.slice(0, 4), +day.slice(5, 7), +day.slice(8, 10));
  return atNoon(now.getFullYear(), now.getMonth() + 1, now.getDate()) - then >= IDLE_DAYS * 86400000;
}

function Tile({ kind }) {
  const drawing = kind === "computer" ? html`
    <rect x="3" y="4" width="18" height="12" rx="2" />
    <path d="M8 20h8M12 16v4" />
  ` : kind === "phone" ? html`
    <rect x="6" y="2.5" width="12" height="19" rx="2.5" />
    <path d="M10.5 18h3" />
  ` : kind === "tablet" ? html`
    <rect x="4" y="3" width="16" height="18" rx="2" />
    <path d="M10.5 17.5h3" />
  ` : html`
    <rect x="5" y="6" width="14" height="12" rx="2.5" />
    <circle cx="12" cy="12" r="1.5" />
  `;
  return html`
    <div class="tile" data-kind=${kind ?? "unknown"} aria-hidden="true">
      <svg viewBox="0 0 24 24">${drawing}</svg>
    </div>
  `;
}

function linkRefusal({ status, error, message }) {
  if (error === "touch_cancelled") return "";
  // core/touch.js has the words for these two.
  if (error === "touch_failed" || error === "passkey_needed") return message;
  if (error === "link_mode") return "No link was made: passkeys are off on this site now.";
  if (error === "passkeys_full") return "No link was made: remove an unused device before adding another.";
  if (error === "history_full") return HISTORY_FULL;
  if (touchRefusal(error)) return touchRefusal(error);
  if (status === 401) return "No link was made: this device has no access now.";
  if (status === 403) return "No link was made: you may not add a device.";
  if (status === 429) return "Too many tries. Wait a little, then try again.";
  return status === undefined ? "No answer came. Try again." : "Could not make a link. Try again.";
}

const QUIET = 4; // The light cells around the code, which a reader needs.

// The link as a square code. It is dark on white in each look and theme: many readers cannot read the reverse. A link
// that is too long for a code has none, and stands there as text alone.
function ScanCode({ text }) {
  const cells = useMemo(() => qrCells(text), [text]);
  if (!cells) return null;
  const size = cells.length + 2 * QUIET;
  const dark = cells.flatMap((row, y) => row.map((cell, x) => (cell ? `M${x + QUIET} ${y + QUIET}h1v1h-1z` : ""))).join("");
  return html`
    <svg class="device-scan" viewBox=${`0 0 ${size} ${size}`} role="img" aria-label="Scan this with the new device"
         shape-rendering="crispEdges">
      <rect width=${size} height=${size} fill="white" />
      <path d=${dark} fill="black" />
    </svg>
  `;
}

// Puts the code above the text of the link, wherever LinkOnce draws that. So it comes and goes with the text.
function withCode(node) {
  if (Array.isArray(node)) return node.map(withCode);
  if (!node?.props) return node;
  if (node.type === "code") return html`<${ScanCode} text=${node.props.children} />${node}`;
  if (node.props.children) node.props.children = withCode(node.props.children);
  return node;
}

// A press on the line of an open fold closes it, but not while a link shows or is on its way: its window stands inside.
function keepLink(event) {
  const fold = event.currentTarget.parentNode;
  if (fold.open && fold.querySelector("code, .show-current-link, [aria-disabled]")) event.preventDefault();
}

// DevicesSetting draws a new one, with a new `key`, when Settings closes and when the identity ends. LinkOnce is called,
// not placed, because only what it gives back holds the link: its state is the state of this component. The browser
// opens and closes the fold, and a new one is closed.
function AddDevice() {
  const link = withCode(LinkOnce({
    className: "device-add", label: "Add a device", path: "/api/devices/link", body: {}, words: "add a device",
    ready: "The link is ready. Open it on the new device.", hint: "Works once, for ten minutes.",
    over: "The time of the link is over. Add a device again for a new one.", refused: linkRefusal,
  }));
  return html`
    <details class="dv-fold">
      <summary onClick=${keepLink}>Or make a one-time link instead</summary>
      ${link}
    </details>
  `;
}

// One device box: tile, bold name, state line, a small line under it (the passkey the box signs in with, or the
// command that removes the only passkey), buttons, and any open question or lost-device clean-up list inside it.
function DeviceBox({ box, of, passkeys, only, affected, mail, turn, onGone, onRenamed, onRemoved, onLost, onFound, onClose }) {
  const [asking, setAsking] = useState(null); // "sign-out", "rename" or "remove"
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const sent = useRef(false);
  const asked = useRef(null);
  const moveFocus = useRef(false);
  const drawn = useRef(false);
  const row = useRef(null);
  const signOutBtn = useRef(null);
  const removeBtn = useRef(null);
  const renameBtn = useRef(null);
  const firstControl = useRef(null);
  const words = `device-${box.key.replace(/[^A-Za-z0-9_-]/g, "-")}`;
  const listed = Boolean(box.found);
  const otherSessions = box.sessions.filter(item => !isHere(item));
  const selfSignOut = box.here && otherSessions.length === 0;
  const canRename = Boolean(passkeys && box.passkey && !listed);
  const canSignOut = box.signedIn && !listed;
  const canRemove = Boolean(passkeys && box.passkey && !box.here && !only && !listed);
  const soleNote = Boolean(passkeys && box.passkey && !box.here && only && !listed);
  // A green dot for a device that is in use or was used lately, a gray one for a device that was not used for 30 days
  // or more, and the hollow one of a device that is signed out.
  const dot = box.signedIn ? (idle(box, new Date()) ? "dot idle" : "dot") : "dot off";

  // The pressed button goes away with each change, so the focus moves to the one that took its place.
  useLayoutEffect(() => {
    if (drawn.current && (moveFocus.current || near(row.current))) {
      const opener = { "sign-out": signOutBtn.current, remove: removeBtn.current, rename: renameBtn.current }[asked.current];
      const target = asking
        ? firstControl.current
        : listed
          ? row.current?.querySelector?.("[data-first]")
          : (opener ?? signOutBtn.current ?? removeBtn.current ?? renameBtn.current);
      target?.focus();
    }
    moveFocus.current = false;
    drawn.current = true;
  }, [asking, listed]);
  useLayoutEffect(() => {
    if (turn) (firstControl.current ?? signOutBtn.current ?? removeBtn.current ?? renameBtn.current)?.focus();
  }, [turn]);

  function ask(value) {
    // A request on its way cannot be taken back, so the question stays until its answer.
    if (sent.current) return;
    moveFocus.current = near(row.current);
    if (value) asked.current = value;
    if (value === "rename") setText(box.passkey?.label ?? "");
    setAsking(value);
    setNote("");
  }

  async function confirmSignOut(event) {
    // The second press of a double click answers no question.
    if (event.detail > 1 || sent.current) return;
    sent.current = true;
    setBusy(true);
    setNote("Signing out…");
    if (selfSignOut) {
      try {
        await signOut();
      } catch {
        sent.current = false;
        setBusy(false);
        setNote("Could not sign out. This device may still be signed in. Try again.");
      }
      return;
    }
    const revoked = [];
    for (const item of otherSessions) {
      try {
        // Signing out another person's device takes a touch.
        await answered(request("/api/devices/revoke", { device: item.id },
          passkeys && of !== undefined ? `sign out a device of ${of}` : undefined), ANSWER_MS);
        revoked.push(item.id);
      } catch (error) {
        // 404: somebody else signed it out already.
        if (error.status === 404) {
          revoked.push(item.id);
        } else {
          sent.current = false;
          setBusy(false);
          if (revoked.length) onGone(revoked, box.key, false, "");
          setNote(failure(error));
          return;
        }
      }
    }
    sent.current = false;
    setBusy(false);
    const stays = Boolean(box.passkey || box.here);
    const focused = near(row.current);
    if (stays) {
      moveFocus.current = focused;
      setAsking(null);
      setNote("");
    }
    // In the box in use only the other sign-ins ended, so the device as a whole is not signed out.
    const others = revoked.length === 1 ? "The other sign-in" : `The ${revoked.length} other sign-ins`;
    onGone(revoked, box.key, !stays && focused, box.here
      ? `${others} of ${box.name} ended. This browser stays signed in.`
      : "The device is signed out.");
  }

  async function sendPasskey(event, path, body, touch, done) {
    event.preventDefault();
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
      if (error.error === "unknown_passkey") return onRemoved(box.passkey.id, box.key, near(row.current), `${box.name} is gone already.`);
      setNote(refusal(error));
      if (error.status === 401) void refreshMe();
    }
  }

  const rename = event => sendPasskey(event, "/api/passkeys/label", { passkey: box.passkey.id, label: text }, undefined, () => {
    setAsking(null);
    onRenamed(box.passkey.id, text);
  });
  const remove = event => sendPasskey(event, "/api/passkeys/remove", { passkey: box.passkey.id }, `remove the passkey "${box.name}"`,
    () => onRemoved(box.passkey.id, box.key, near(row.current), `${box.name} is removed.`));
  const lose = event => sendPasskey(event, "/api/passkeys/lost", { passkey: box.passkey.id }, `report "${box.name}" as lost`, answer => {
    setAsking(null);
    onLost(box.passkey, box.key, answer);
  });

  function signOutQuestion() {
    if (selfSignOut) {
      const again = passkeys ? "You sign in again with your passkey." : "You need a new access link to sign in again.";
      return `Sign out this device? ${again} Drafts on this page are lost.`;
    }
    if (box.here) {
      const count = otherSessions.length;
      const which = count === 1 ? "the other sign-in" : `the ${count} other sign-ins`;
      const again = passkeys ? "You sign in again with your passkey." : "It needs a new access link to sign in again.";
      return `Sign out ${which} of ${box.name}? This browser stays signed in. ${again}`;
    }
    const howMany = box.sessions.length > 1 ? ` (${box.sessions.length} sign-ins)` : "";
    const again = passkeys
      ? (of !== undefined ? "It can sign in again with its passkey." : "You sign in again with your passkey.")
      : "It needs a new access link to sign in again.";
    return `Sign out ${box.name}${howMany}? ${again}`;
  }

  function removeQuestion() {
    const base = `Remove ${box.name}? It is signed out now, and its passkey stops working. To use it again, you add it as a new device.`;
    const others = affected.map(item => (item.here ? `${item.name} (You are here)` : item.name));
    return others.length ? `${base} This also signs out ${joinNames(others)}.` : base;
  }

  const off = busy ? "true" : undefined;

  return html`
    <li class=${`dv${box.signedIn ? "" : " off"}`} data-color=${box.signedIn ? kindColor(box.kind) : undefined} ref=${row}>
      <${Tile} kind=${box.kind} />
      <div class="dv-body" id=${words}>
        <div class="nm">
          <span class="nm-name">${box.name}${box.here ? html`<span class="pill">You are here</span>` : null}</span>
          ${canRename && asking !== "rename" ? html`
            <button type="button" class="bt link" ref=${renameBtn} data-ask="rename" aria-describedby=${words}
                    onClick=${() => ask("rename")}>Rename</button>
          ` : null}
        </div>
        <div class="st">
          <span class=${dot} aria-hidden="true"></span>
          ${stateWords(box)}
        </div>
        ${box.viaPasskey ? html`
          <div class="st-via">Signs in with the passkey of ${passkeyName(box.viaPasskey)}. Rename or remove it there.</div>
        ` : null}
        ${soleNote ? html`<div class="st-via">Last passkey. Remove with <code>parlor-room key</code> command</div>` : null}
      </div>
      ${!asking && !listed ? html`
        <div class="act" key="openers">
          ${canSignOut ? html`
            <button type="button" class="bt" ref=${signOutBtn} data-ask="sign-out" aria-describedby=${words}
                    onClick=${() => ask("sign-out")}>Sign out</button>
          ` : null}
          ${canRemove ? html`
            <button type="button" class="bt red" ref=${removeBtn} data-ask="remove" aria-describedby=${words}
                    onClick=${() => ask("remove")}>Remove</button>
          ` : null}
        </div>
      ` : null}
      ${listed ? html`
        <div class="ask" key="lost">
          <${LostList} passkey=${box.passkey.id} name=${box.name} found=${box.found} mail=${mail}
                       onFound=${next => onFound(box.passkey.id, next)} onClose=${() => onClose(box.passkey.id, box.key)} />
        </div>
      ` : asking === "rename" ? html`
        <form class="ask passkey-name" key="rename" onSubmit=${rename}>
          <input ref=${firstControl} data-first aria-label="Name of the device" maxlength="60" autocomplete="off" value=${text}
                 onInput=${event => setText(event.currentTarget.value)} />
          <div class="act">
            <button type="button" class="bt" aria-disabled=${off} onClick=${() => ask(null)}>Cancel</button>
            <button type="submit" class="bt go" aria-disabled=${off}>Save</button>
          </div>
        </form>
      ` : asking === "sign-out" ? html`
        <div class="ask" key="sign-out" onKeyDown=${event => {
          if (event.key === "Escape" && selfSignOut && window.matchMedia("(min-width: 44.0625rem)").matches) {
            event.preventDefault();
            ask(null);
          }
        }}>
          <p>${signOutQuestion()}</p>
          <div class="act">
            <button type="button" class="bt" ref=${firstControl} data-first aria-disabled=${off} onClick=${() => ask(null)}>Cancel</button>
            <button type="button" class="bt go" aria-describedby=${words} aria-disabled=${off} onClick=${confirmSignOut}>Sign out</button>
          </div>
        </div>
      ` : asking === "remove" ? html`
        <div class="ask" key="remove">
          <p>${removeQuestion()}</p>
          <div class="act">
            <button type="button" class="bt" ref=${firstControl} data-first aria-disabled=${off} onClick=${() => ask(null)}>Cancel</button>
            <button type="button" class="bt red" aria-describedby=${words} aria-disabled=${off} onClick=${lose}>I lost it: remove, and show what it did</button>
            <button type="button" class="bt fullred" aria-describedby=${words} aria-disabled=${off} onClick=${remove}>Remove</button>
          </div>
        </div>
      ` : null}
      <p class="dv-note" role="status">${note}</p>
    </li>
  `;
}

export function DevicesSetting() {
  const person = useStore(me);
  const hasChats = useStore(state => state.sessions?.length > 0);
  // Counts what ends a link that is on the screen.
  const [ends, setEnds] = useState(0);
  const owner = useStore(state => can("administer", state));
  const opened = useRef(false);
  const { list: others, failed } = useStore(ownerAccounts);
  // An id is never used again, so an answer from before a sign-out cannot bring a session back.
  const [gone, setGone] = useState(() => new Set());
  // The lists of lost passkeys that are open, by ID: the passkey is gone from the person, and its box stays for the list.
  const [open, setOpen] = useState({});
  const [said, setSaid] = useState("");
  const [next, setNext] = useState({ key: null, turn: 0 });
  const title = useRef(null);
  const order = useRef([]);

  const left = value => listOf(value).filter(({ id }) => !gone.has(id));
  const passkeys = person.mode === "passkey";
  const connects = owner && passkeys;
  const ownPasskeys = listOf(person.passkeys);
  const known = listOf(person.devices).length > 0;
  const own = known ? left(person.devices) : [{ id: "current", this_device: true }];
  const ownBoxes = buildOwnBoxes(own, ownPasskeys, person.mode, open);
  const people = owner && others ? listOf(others.accounts).filter(({ id }) => id !== person.account)
    .map(({ id, label }) => ({ id, label, boxes: buildOtherBoxes(left(others.devices).filter(({ account }) => account === id), passkeys) }))
    .filter(({ boxes }) => boxes.length) : [];
  order.current = [...ownBoxes, ...people.flatMap(({ boxes }) => boxes)].map(({ key }) => key);

  // A lost passkey whose list is not open in a box. One that the person has again is not asked about: to ask would
  // remove it.
  const reports = Array.isArray(person.lost) ? person.lost : [];
  const reported = passkeys
    ? reports.filter(report => !open[report.passkey] && !ownPasskeys.some(({ id }) => id === report.passkey))
    : [];

  // The dialog is drawn once, when the page starts, and an old list is of no use. So each opening asks again.
  useLayoutEffect(() => {
    const look = () => {
      opened.current = true;
      setSaid("");
      // Asked in the event itself, so that People, which looks right after it, shares this one request.
      if (listOf(me(getState()).devices).length) void loadAccounts({ opening: true });
      // Another device can have made or removed a passkey since the page was loaded.
      if (me(getState()).mode === "passkey") void refreshMe();
    };
    document.addEventListener("settings-open", look);
    return () => document.removeEventListener?.("settings-open", look);
  }, []);
  useEffect(() => {
    const dialog = document.getElementById("settings-dialog");
    if (!dialog) return undefined;
    const close = () => setEnds(count => count + 1);
    dialog.addEventListener("close", close);
    return () => dialog.removeEventListener?.("close", close);
  }, []);
  // A refused request empties the list of chats, and the slice `me` keeps the person then.
  useEffect(() => {
    if (!hasChats) setEnds(count => count + 1);
  }, [hasChats]);
  useEffect(() => {
    // The person can become known, or another one, after the opening.
    if (opened.current && owner && known) void loadAccounts({ reusePending: true });
  }, [owner, known, person.account]);

  // The heading gets a size when Settings opens on this part, and loses it when Settings closes or shows another part.
  useEffect(() => {
    if (!connects || !globalThis.ResizeObserver) return undefined;
    const heading = title.current;
    let stop = null;
    const observer = new ResizeObserver(() => {
      const shown = heading.getClientRects().length > 0;
      if (shown && !stop) stop = followWaiting(CONNECT_MS);
      if (!shown && stop) {
        stop();
        stop = null;
      }
    });
    observer.observe(heading);
    return () => {
      observer.disconnect();
      stop?.();
    };
  }, [connects]);

  // With no box left to go to, the heading takes the focus.
  useLayoutEffect(() => {
    if (next.turn && next.key === null) title.current?.focus();
  }, [next]);

  const neighborOf = (boxKey, alsoGone = new Set()) => {
    const remaining = order.current.filter(key => key === boxKey || !alsoGone.has(key));
    const at = remaining.indexOf(boxKey);
    return at < 0 ? null : (remaining[at + 1] ?? remaining[at - 1] ?? null);
  };

  // Called after the server made the change. Shown at once; `refreshMe` then brings what the server has. `setMe` keeps out
  // the answer to a question from before the change, as the one of the opening: it still lists a removed passkey.
  const changePasskeys = edit => {
    const current = getState().me;
    setMe({ ...current, passkeys: edit(listOf(current.passkeys)) });
    void refreshMe();
  };

  const dropSessions = ids => {
    if (!ids.length) return;
    setGone(current => {
      const nextIds = new Set(current);
      for (const id of ids) nextIds.add(id);
      return nextIds;
    });
  };

  // `words` say what ended. They are empty after a failure in the middle: the box then says so itself.
  function signedOutSessions(ids, boxKey, focus, words) {
    const neighbor = focus ? neighborOf(boxKey) : null;
    dropSessions(ids);
    setSaid(words);
    if (passkeys) void refreshMe();
    if (focus) setNext(({ turn }) => ({ key: neighbor, turn: turn + 1 }));
  }

  const renamed = (id, label) => changePasskeys(list => list.map(item => (item.id === id ? { ...item, label } : item)));

  function removed(passkeyId, boxKey, focus, words) {
    const alsoGone = new Set(ownBoxes.filter(box => box.viaPasskey?.id === passkeyId).map(box => box.key));
    const neighbor = focus ? neighborOf(boxKey, alsoGone) : null;
    dropSessions(own.filter(item => item.passkey === passkeyId).map(item => item.id));
    setSaid(words);
    changePasskeys(list => list.filter(item => item.id !== passkeyId));
    if (focus) setNext(({ turn }) => ({ key: neighbor, turn: turn + 1 }));
  }

  function lost(passkey, boxKey, found) {
    const place = ownBoxes.findIndex(box => box.key === boxKey);
    dropSessions(own.filter(item => item.passkey === passkey.id).map(item => item.id));
    setOpen(all => ({ ...all, [passkey.id]: { passkey, place: Math.max(0, place), found } }));
    setSaid("");
    changePasskeys(list => list.filter(item => item.id !== passkey.id));
  }

  const listed = (id, found) => setOpen(all => ({ ...all, [id]: { ...all[id], found } }));

  function closeLost(passkeyId, boxKey) {
    const neighbor = neighborOf(boxKey);
    setNext(({ turn }) => ({ key: neighbor, turn: turn + 1 }));
    setOpen(({ [passkeyId]: closed, ...rest }) => rest);
  }

  // The names of the mailboxes, for what a lost passkey allowed: an owner has all of them, a person the own ones.
  const mail = new Map([...listOf(person.mail), ...listOf(others?.mail)].map(({ id, label }) => [id, label || id]));
  const round = JSON.stringify([person.account, person.role, person.revision, ends]);
  const affected = target => (target.passkey
    ? ownBoxes.filter(other => other.key !== target.key && other.viaPasskey?.id === target.passkey.id)
    : []);

  // The cards stand after the heading: Settings takes the first heading of a part for its name in the list of parts.
  return html`
    <h3 id="devices-title" tabindex="-1" ref=${title}>Devices</h3>
    <${ConnectCards} />
    <p class="dv-top">
      ${passkeys ? "The devices that can open Parlor as you." : "Where you are signed in."}
      ${connects ? " To connect another computer, open Parlor there and choose Connect from another device." : null}
    </p>
    ${person.mode === "link" ? html`
      <p class="dialog-note device-mode">${PASSKEYS_OFF[person.passkey_status] ?? "Passkeys are off."}</p>
    ` : null}
    ${passkeys ? html`
      <p class="dialog-note device-keeps">Sign out keeps the passkey. Remove deletes it.</p>
    ` : null}
    <ul class="dv-list" role="list" aria-labelledby="devices-title">
      ${ownBoxes.map(box => html`
        <${DeviceBox} key=${box.key} box=${box} passkeys=${passkeys} only=${passkeys && ownPasskeys.length === 1}
                      affected=${affected(box)} mail=${mail} turn=${next.key === box.key ? next.turn : 0}
                      onGone=${signedOutSessions} onRenamed=${renamed} onRemoved=${removed}
                      onLost=${lost} onFound=${listed} onClose=${closeLost} />
      `)}
    </ul>
    ${reported.length ? html`
      <ul class="dv-list dv-lost-list" role="list" aria-label="Lost passkeys">
        ${reported.map(report => html`<${LostReport} key=${report.passkey} report=${report} mail=${mail} />`)}
      </ul>
    ` : null}
    ${passkeys ? html`<${AddDevice} key=${round} />` : null}
    ${people.map(({ id, label, boxes }) => html`
      <div class="device-person" key=${id}>
        <h4 id=${`devices-of-${id}`}>${label || "No name"}</h4>
        <ul class="dv-list" role="list" aria-labelledby=${`devices-of-${id}`}>
          ${boxes.map(box => html`
            <${DeviceBox} key=${box.key} box=${box} of=${label || "No name"} passkeys=${passkeys}
                          only=${false} affected=${[]} mail=${mail} turn=${next.key === box.key ? next.turn : 0}
                          onGone=${signedOutSessions} />
          `)}
        </ul>
      </div>
    `)}
    ${owner && failed ? html`
      <p class="dialog-note" role="status">${others ? "The other devices list is out of date." : "Could not load the devices of the other people."}</p>
      <button type="button" class="secondary" onClick=${() => loadAccounts({ reusePending: true })}>Try again</button>
    ` : null}
    <p class="dialog-note" role="status">${said}</p>
  `;
}
