// The box-building helpers and the words of the "Devices" part of Settings: how the sign-ins and passkeys combine
// into one box per device, the names, state and failure words, and the focus check around a box. It was split out of
// access/devices.js so that each file stays at most 600 working lines; devices.js imports this module, and this
// module never imports devices.js back.
import { touchRefusal } from "../core/touch.js";
import { dayWords, refusal } from "./lost-device.js";

const REFUSED = {
  401: "Not signed out: this device has no access now. Open a new sign-in link.",
  403: "Not signed out: your role may not sign out the selected device.",
};
const KIND_COLOR = { computer: "blue", phone: "violet", tablet: "teal" };

export const listOf = value => (Array.isArray(value) ? value.filter(item => typeof item?.id === "string") : []);
export const isHere = device => Boolean(device.this_device || device.this);
const normalizeKind = kind => (Object.hasOwn(KIND_COLOR, kind) ? kind : null);
export const kindColor = kind => KIND_COLOR[normalizeKind(kind)] ?? "slate";
export const passkeyName = passkey => passkey.label || "Passkey";

function sessionName(device) {
  if (device.name) return device.name;
  return Number.isFinite(device.issued) ? `Signed in on ${dayWords(new Date(device.issued * 1000))}` : "Signed in";
}

function usedWhen(day) {
  const parts = /^(\d{4})-(\d\d)-(\d\d)$/.exec(day);
  if (!parts) return "";
  const now = new Date();
  const today = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map(part => String(part).padStart(2, "0")).join("-");
  // The day of the server can be ahead of the day here.
  if (day >= today) return "today";
  return dayWords(new Date(Date.UTC(parts[1], parts[2] - 1, parts[3], 12)), "UTC");
}

function latestDay(sessions) {
  const days = sessions.map(item => item.last_used_day).filter(day => typeof day === "string" && /^\d{4}-\d\d-\d\d$/.test(day));
  return days.sort().at(-1) ?? null;
}

export function stateWords(box) {
  if (box.found) return "Signed out. Its passkey was removed.";
  const count = box.sessions.length;
  if (box.here) return count > 1 ? `Signed in now · Signed in ${count} times` : "Signed in now";
  if (box.signedIn) {
    const when = usedWhen(latestDay(box.sessions));
    const head = count > 1 ? `Signed in ${count} times` : "Signed in";
    return when ? `${head}, used ${when}` : head;
  }
  const when = usedWhen(box.passkey?.last_used_day);
  return when ? `Signed out. Its passkey still works. Last used ${when}` : "Signed out. Its passkey still works.";
}

export function joinNames(items) {
  if (items.length <= 1) return items[0] ?? "";
  return `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`;
}

// Combines the person's sign-ins and passkeys into one box per device. A sign-in joins its passkey's box, unless its
// own known kind differs from a known kind of the passkey: it then gets a box of its own that names the passkey. A
// passkey of no known kind holds its sign-ins only while all of them are of one kind. Link-mode or unlinked sign-ins
// stay separate.
export function buildOwnBoxes(devices, passkeys, mode, open) {
  const sortHere = list => [...list].sort((a, b) => Number(isHere(b)) - Number(isHere(a)));
  if (mode !== "passkey") {
    return sortHere(devices).map(device => ({
      key: `session:${device.id}`,
      kind: normalizeKind(device.kind),
      name: sessionName(device),
      here: isHere(device),
      signedIn: true,
      sessions: [device],
      passkey: null,
      viaPasskey: null,
      found: null,
    }));
  }

  const activePasskeys = passkeys.filter(({ id }) => !open[id]);
  const byId = new Map(activePasskeys.map(item => [item.id, item]));
  const inBox = new Map(activePasskeys.map(item => [item.id, []]));  // passkey ID -> the sign-ins of its own box
  const heldKinds = new Map(activePasskeys.map(item => [item.id, new Set()]));  // passkey ID -> kinds of its sign-ins
  const crossKind = new Map();
  const unlinked = [];
  const held = [];

  for (const device of devices) {
    // A sign-in of a link names no passkey, and then no passkey marks `this`. An answer that names no passkey for the
    // sign-in in use, while a passkey marks `this`, lets that passkey stand in for it, and its kind counts for it.
    const passkey = typeof device.passkey === "string"
      ? (byId.get(device.passkey) ?? null)
      : (isHere(device) ? (activePasskeys.find(item => item.this) ?? null) : null);
    if (!passkey) {
      unlinked.push(device);
      continue;
    }
    held.push([device, passkey]);
    heldKinds.get(passkey.id).add(normalizeKind(device.kind));
  }

  // A sign-in of no known kind always stays in the box of the passkey, as one from before the kinds did. A sign-in of
  // a known kind stays there while the passkey holds that kind, or while the passkey is of no known kind and all of
  // its sign-ins are of one kind. Else it stands in a box of its own, of its own kind, that names the passkey.
  const oneKind = id => heldKinds.get(id).size === 1;
  for (const [device, passkey] of held) {
    const kind = normalizeKind(device.kind);
    const theirs = normalizeKind(passkey.kind);
    if (kind === null || kind === theirs || (theirs === null && oneKind(passkey.id))) {
      inBox.get(passkey.id).push(device);
    } else {
      const bucket = `${passkey.id}\0${kind}`;
      if (!crossKind.has(bucket)) crossKind.set(bucket, { passkey, kind, sessions: [] });
      crossKind.get(bucket).sessions.push(device);
    }
  }

  const boxes = [
    ...activePasskeys.map(passkey => {
      const sessions = sortHere(inBox.get(passkey.id));
      // A passkey of no known kind takes the one kind that all of its sign-ins have.
      const kinds = [...new Set(sessions.map(item => normalizeKind(item.kind)))];
      return {
        key: `passkey:${passkey.id}`,
        kind: normalizeKind(passkey.kind) ?? (kinds.length === 1 ? kinds[0] : null),
        name: passkeyName(passkey),
        here: sessions.some(isHere),
        signedIn: sessions.length > 0,
        sessions,
        passkey,
        viaPasskey: null,
        found: null,
      };
    }),
    ...[...crossKind.values()].map(({ passkey, kind, sessions }) => {
      const ordered = sortHere(sessions);
      return {
        // Not the ID of a sign-in: the box stays the same one when only some of its sign-ins end.
        key: `via:${passkey.id}:${kind}`,
        kind,
        name: sessionName(ordered[0]),
        here: ordered.some(isHere),
        signedIn: true,
        sessions: ordered,
        passkey: null,
        viaPasskey: passkey,
        found: null,
      };
    }),
    ...unlinked.map(device => ({
      key: `session:${device.id}`,
      kind: normalizeKind(device.kind),
      name: sessionName(device),
      here: isHere(device),
      signedIn: true,
      sessions: [device],
      passkey: null,
      viaPasskey: null,
      found: null,
    })),
  ];

  const rank = box => (box.here ? 0 : box.signedIn ? 1 : 2);
  boxes.sort((a, b) => rank(a) - rank(b));

  for (const { passkey, place, found } of Object.values(open).sort((a, b) => a.place - b.place)) {
    boxes.splice(Math.min(place, boxes.length), 0, {
      key: `passkey:${passkey.id}`,
      kind: normalizeKind(passkey.kind),
      name: passkeyName(passkey),
      here: false,
      signedIn: false,
      sessions: [],
      passkey,
      viaPasskey: null,
      found,
    });
  }
  return boxes;
}

export function buildOtherBoxes(devices, passkeys) {
  // The owner sees sign-ins and their public passkey IDs, without the other person's passkey labels.
  const groups = new Map();
  for (const device of devices) {
    const kind = normalizeKind(device.kind);
    const key = passkeys && kind && device.passkey ? `via:${kind}:${device.passkey}` : `session:${device.id}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(device);
  }
  return [...groups].map(([key, sessions]) => ({
    key,
    kind: normalizeKind(sessions[0].kind),
    name: sessionName(sessions[0]),
    here: false,
    signedIn: true,
    sessions,
    passkey: null,
    viaPasskey: null,
    found: null,
  }));
}

export function failure(error) {
  if (touchRefusal(error.error)) return touchRefusal(error.error);
  // A touch that was not given or not taken, and too many tries, have the words of every passkey act.
  if (error.error?.startsWith("touch_") || error.error === "passkey_needed" || error.status === 429) return refusal(error);
  return REFUSED[error.status] ?? (error.status === undefined
    ? "No answer came. The device may still be signed in. Try again."
    : "Could not sign out the device. Try again.");
}

// The focus can follow a box that changed: it is still inside it, or on something around it (some browsers give a
// pressed button no focus). Else the person is somewhere else by now, and the focus stays there.
export function near(row) {
  const at = document.activeElement;
  if (!at || !row) return true;
  if (typeof row.contains !== "function") return true;
  return row.contains(at) || Boolean(at.contains?.(row));
}
