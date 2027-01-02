// Preferences that belong to one browser. Each one falls back to the site default, then to a built-in value,
// so a device reset never touches site settings or another device. The text size key predates this model and
// is kept so a saved choice survives the upgrade.
export const DEVICE_PREFS = Object.freeze({
  textSize: Object.freeze({ key: "parlor-room-text-size", values: ["small", "standard", "large", "extra-large"], fallback: "standard" }),
  density: Object.freeze({ key: "parlor-room-density", values: ["comfortable", "compact"], fallback: "comfortable" }),
  sidebar: Object.freeze({ key: "parlor-room-sidebar", values: ["open", "closed"], fallback: "open" }),
  theme: Object.freeze({ key: "parlor-room-theme", values: ["system", "light", "dark"], fallback: "system" }),
});

// Returns this browser's storage, or null when site data is blocked; every reader treats null as no saved choice.
export function browserStorage() {
  try {
    return localStorage;
  } catch {
    // Some browsers throw on the property itself when site data is blocked.
    return null;
  }
}

// The storage of this tab. It outlives a reload.
export function browserSession() {
  try {
    return sessionStorage;
  } catch {
    return null; // As above.
  }
}

function definition(name) {
  const pref = DEVICE_PREFS[name];
  if (!pref) throw new Error(`Unknown device preference: ${name}`);
  return pref;
}

// Returns the effective value and where it came from: "device", "site" or "default".
export function readDevicePref(storage, name, siteDefault) {
  const pref = definition(name);
  let saved;
  try {
    saved = storage.getItem(pref.key);
  } catch {
    // Blocked storage reads as no saved choice; the page still works.
  }
  if (pref.values.includes(saved)) return { value: saved, source: "device" };
  if (pref.values.includes(siteDefault)) return { value: siteDefault, source: "site" };
  return { value: pref.fallback, source: "default" };
}

// Returns true when the choice was saved; false when storage refused it, so the caller can keep it for this page.
export function saveDevicePref(storage, name, value) {
  const pref = definition(name);
  if (!pref.values.includes(value)) throw new Error(`Invalid ${name}: ${value}`);
  try {
    storage.setItem(pref.key, value);
    return true;
  } catch {
    return false;
  }
}

// Clears one named preference, or every device preference when no name is given. Other keys stay.
export function resetDevicePrefs(storage, names = Object.keys(DEVICE_PREFS)) {
  for (const { key } of names.map(definition)) {
    try {
      storage.removeItem(key);
    } catch {
      // Nothing was stored, or storage is blocked; either way the default applies on the next read.
    }
  }
}

const DRAFT_PREFIX = "parlor-room:draft:";
const ROOM_DRAFT_PREFIX = "parlor-room:room-draft:";

const draftSlot = (id, room = false) => `${room ? ROOM_DRAFT_PREFIX : DRAFT_PREFIX}${id}`;

// Collect names before removing anything, since removal can change the order.
function draftNames(storage, includeRooms) {
  const names = [];
  try {
    for (let index = 0; index < storage?.length; index += 1) {
      const name = storage.key(index);
      if (name?.startsWith(DRAFT_PREFIX) || (includeRooms && name?.startsWith(ROOM_DRAFT_PREFIX))) names.push(name);
    }
  } catch {
    return [];
  }
  return names;
}

// Older pages saved chat drafts in the tab. Once both stores belong to the same person, a browser edit wins.
export function moveChatDrafts(session, storage) {
  for (const name of draftNames(session, false)) {
    try {
      const text = session.getItem(name);
      if (text && storage.getItem(name) === null) storage.setItem(name, text);
      session.removeItem(name);
    } catch {
      // Keep the tab copy for another reload if storage refused the move.
    }
  }
}

// Older chat drafts are plain text, including text that happens to be JSON.
const CHAT_RECORD = "\0draft:1:";

export function readChatDraft(id, storage = browserStorage()) {
  let saved;
  try {
    saved = id && storage?.getItem(draftSlot(id));
  } catch {
    return null;
  }
  if (!saved) return null;
  if (!saved.startsWith(CHAT_RECORD)) return { text: saved, saved };
  try {
    const { text, generation } = JSON.parse(saved.slice(CHAT_RECORD.length));
    if (typeof text === "string") return { text, generation: typeof generation === "string" ? generation : undefined, saved };
  } catch {
    // A broken record must never put its metadata in the message box.
  }
  return null;
}

// Only an edit can replace another tab's work. Clearing or confirming must still own the
// exact write, even if someone typed the same words again in the meantime.
export function saveChatDraft(id, text, generation, expected, storage = browserStorage()) {
  if (!id || !storage) return null;
  const slot = draftSlot(id);
  try {
    if (expected !== undefined && storage.getItem(slot) !== expected) return null;
    if (text) {
      const revision = crypto.getRandomValues(new Uint32Array(4)).join("-");
      const saved = CHAT_RECORD + JSON.stringify({ revision, text, generation });
      storage.setItem(slot, saved);
      return saved;
    }
    storage.removeItem(slot);
  } catch {
    // Keep the draft on the page when storage is blocked or full.
  }
  return null;
}

// Reads a typed draft from this browser's storage, or "" when none is saved or storage is blocked.
export function readDraft(id, room = false, storage = browserStorage()) {
  if (!room) return readChatDraft(id, storage)?.text ?? "";
  if (!id) return "";
  try {
    return storage?.getItem(draftSlot(id, room)) ?? "";
  } catch {
    // Storage can be turned off or full. The text then lives as long as the page.
    return "";
  }
}

// Saves a typed draft in this browser's storage, or removes it when empty.
export function saveDraft(id, text, room = false, storage = browserStorage()) {
  if (!room) return saveChatDraft(id, text, null, undefined, storage);
  if (!id || !storage) return false;
  try {
    if (text) storage.setItem(draftSlot(id, room), text);
    else storage.removeItem(draftSlot(id, room));
    return true;
  } catch {
    return false;
  }
}

// Removes every saved chat and room draft from this browser, leaving device preferences and other keys alone.
export function clearDrafts(storage = browserStorage()) {
  for (const name of draftNames(storage, true)) {
    try {
      storage.removeItem(name);
    } catch {
      // Nothing was stored, or storage is blocked.
    }
  }
}

// The IDs of the rooms that have a saved draft in this browser.
export function savedRoomDrafts(storage = browserStorage()) {
  const ids = [];
  try {
    for (let index = 0; index < storage?.length; index += 1) {
      const name = storage.key(index);
      if (name?.startsWith(ROOM_DRAFT_PREFIX)) ids.push(name.slice(ROOM_DRAFT_PREFIX.length));
    }
  } catch {
    return [];
  }
  return ids;
}
