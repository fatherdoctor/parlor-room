const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { scripts, web } = require("./web_source.js");

const key = "parlor-room-theme";

function memoryStorage(entries = []) {
  const values = new Map(entries);
  return {
    values,
    getItem(name) { return values.has(name) ? values.get(name) : null; },
    setItem(name, value) { values.set(name, String(value)); },
    removeItem(name) { values.delete(name); },
  };
}

// One browser tab: a fake document, a device setting that can change, and this device's storage. The module reads
// the global storage at each call, so every action first points it at this tab's device.
function openPage(initTheme, storage, prefersDark) {
  const onDevice = action => (...args) => {
    globalThis.localStorage = storage;
    return action(...args);
  };
  const listeners = {};
  const on = name => (event, callback) => { listeners[`${name}:${event}`] = callback; };
  const media = { matches: prefersDark, addEventListener: on("media") };
  const dialog = { open: false, showModal() { this.open = true; } };
  const meta = { content: "", setAttribute(name, value) { this[name] = value; } };
  const elements = {
    theme: { value: "system", addEventListener: on("chooser") },
    "open-theme": { addEventListener: on("opener") },
    "theme-dialog": dialog,
  };
  const doc = {
    documentElement: { dataset: {} },
    getElementById: id => elements[id],
    querySelector: selector => (selector === 'meta[name="theme-color"]' ? meta : null),
  };
  const hook = onDevice(initTheme)(doc, { matchMedia: () => media });
  return {
    dialog, meta,
    chooser: elements.theme,
    scheme: () => doc.documentElement.dataset.scheme,
    applySite: onDevice(site => hook.applySite(site)),
    choose: onDevice(value => { elements.theme.value = value; listeners["chooser:change"](); }),
    deviceChanges: onDevice(dark => { media.matches = dark; listeners["media:change"](); }),
    openDialog() { listeners["opener:click"](); },
  };
}

(async () => {
  const { BAR_COLORS, initTheme, resolveScheme } =
    await import(pathToFileURL(path.join(__dirname, "../parlor_room/web/lib/theme.js")).href);

  assert.equal(resolveScheme("system", true), "dark");
  assert.equal(resolveScheme("system", false), "light");
  assert.equal(resolveScheme("light", true), "light");
  assert.equal(resolveScheme("dark", false), "dark");

  // A first visit follows the device, and so does every later device change in System mode.
  const phone = memoryStorage();
  const first = openPage(initTheme, phone, false);
  assert.equal(first.scheme(), "light");
  assert.equal(first.chooser.value, "system");
  assert.equal(first.meta.content, BAR_COLORS.light);
  first.deviceChanges(true);
  assert.equal(first.scheme(), "dark");
  assert.equal(first.meta.content, BAR_COLORS.dark);
  first.openDialog();
  assert.equal(first.dialog.open, true);

  // Light and Dark ignore the device setting, and the choice is saved for the next page load.
  first.choose("light");
  assert.equal(phone.values.get(key), "light");
  assert.equal(first.scheme(), "light");
  first.deviceChanges(false);
  first.deviceChanges(true);
  assert.equal(first.scheme(), "light");
  const reloaded = openPage(initTheme, phone, true);
  assert.equal(reloaded.scheme(), "light");
  assert.equal(reloaded.chooser.value, "light");
  reloaded.choose("dark");
  reloaded.deviceChanges(false);
  assert.equal(reloaded.scheme(), "dark");

  // A second device keeps its own choice.
  const laptop = memoryStorage();
  const other = openPage(initTheme, laptop, false);
  assert.equal(other.scheme(), "light");
  assert.equal(laptop.values.has(key), false);
  assert.equal(phone.values.get(key), "dark");

  // A back to System choice follows the device again.
  reloaded.choose("system");
  assert.equal(reloaded.scheme(), "light");

  // The site default fills in only where this device has no choice of its own; a bad value is ignored.
  other.applySite({ display: { theme: "dark" } });
  assert.equal(other.scheme(), "dark");
  assert.equal(other.chooser.value, "dark");
  const chosen = openPage(initTheme, memoryStorage([[key, "light"]]), true);
  chosen.applySite({ display: { theme: "dark" } });
  assert.equal(chosen.scheme(), "light");
  const odd = openPage(initTheme, memoryStorage(), true);
  odd.applySite({ display: { theme: "neon" } });
  assert.equal(odd.chooser.value, "system");
  odd.applySite(undefined);
  assert.equal(odd.scheme(), "dark");

  // A value that is not a theme changes nothing; a blocked store keeps the choice for this page only.
  odd.choose("neon");
  assert.equal(odd.scheme(), "dark");
  const blocked = {
    getItem() { throw new Error("Storage blocked"); },
    setItem() { throw new Error("Storage blocked"); },
  };
  const locked = openPage(initTheme, blocked, true);
  locked.choose("light");
  assert.equal(locked.scheme(), "light");

  // No script of a module folder names a color: each one uses a token of shell/app.css. The one pair a script needs,
  // the browser bar, is in web/theme.js, where tests/test_theme_contrast.py compares it with the tokens.
  const folderScripts = scripts.filter(name => name.includes("/"));
  assert.ok(folderScripts.includes("messages/ui-messages.js") && folderScripts.includes("lib/theme.js"));
  for (const name of folderScripts) {
    const text = fs.readFileSync(path.join(web, name), "utf8");
    assert.doesNotMatch(text, /#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(/, name);
  }
  console.log("Theme follows the device in System mode, keeps Light and Dark, and stays local to the browser.");
})();
