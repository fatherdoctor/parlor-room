const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

function memoryStorage(entries = []) {
  const values = new Map(entries);
  return {
    values,
    getItem(name) { return values.has(name) ? values.get(name) : null; },
    setItem(name, value) { values.set(name, String(value)); },
    removeItem(name) { values.delete(name); },
  };
}

const blocked = {
  getItem() { throw new Error("Storage blocked"); },
  setItem() { throw new Error("Storage blocked"); },
  removeItem() { throw new Error("Storage blocked"); },
};

(async () => {
  const { DEVICE_PREFS, readDevicePref, saveDevicePref, resetDevicePrefs } =
    await import(pathToFileURL(path.join(__dirname, "../parlor_room/web/lib/device-prefs.js")).href);

  // The text size key predates the model; a saved choice must survive the upgrade.
  assert.equal(DEVICE_PREFS.textSize.key, "parlor-room-text-size");
  const keys = Object.values(DEVICE_PREFS).map(pref => pref.key);
  assert.equal(new Set(keys).size, keys.length);
  for (const pref of Object.values(DEVICE_PREFS)) assert(pref.values.includes(pref.fallback));

  const phone = memoryStorage([["parlor-room-text-size", "large"]]);
  assert.deepEqual(readDevicePref(phone, "textSize", "small"), { value: "large", source: "device" });
  assert.deepEqual(readDevicePref(phone, "theme", "dark"), { value: "dark", source: "site" });
  assert.deepEqual(readDevicePref(phone, "theme", "neon"), { value: "system", source: "default" });
  assert.deepEqual(readDevicePref(phone, "density"), { value: "comfortable", source: "default" });
  phone.setItem("parlor-room-sidebar", "sideways");
  assert.deepEqual(readDevicePref(phone, "sidebar"), { value: "open", source: "default" });
  assert.deepEqual(readDevicePref(blocked, "textSize", "large"), { value: "large", source: "site" });
  assert.deepEqual(readDevicePref(null, "textSize"), { value: "standard", source: "default" });

  // Two devices keep independent choices.
  const laptop = memoryStorage();
  assert.equal(saveDevicePref(phone, "density", "compact"), true);
  assert.equal(readDevicePref(laptop, "density").value, "comfortable");
  assert.equal(saveDevicePref(blocked, "theme", "dark"), false);
  assert.throws(() => saveDevicePref(phone, "theme", "neon"));
  assert.throws(() => readDevicePref(phone, "fontFamily"));

  // A reset clears one preference or all of them and leaves other keys alone.
  phone.setItem("parlor-room-draft-demo", "kept");
  saveDevicePref(phone, "theme", "light");
  resetDevicePrefs(phone, ["theme"]);
  assert.equal(readDevicePref(phone, "theme").source, "default");
  assert.equal(readDevicePref(phone, "textSize").source, "device");
  resetDevicePrefs(phone);
  assert.deepEqual([...phone.values.keys()], ["parlor-room-draft-demo"]);
  assert.throws(() => resetDevicePrefs(phone, ["fontFamily"]));
  resetDevicePrefs(blocked);
  console.log("Device preferences fall back to the site, then the default, and reset one or all.");
})();
