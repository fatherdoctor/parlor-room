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
