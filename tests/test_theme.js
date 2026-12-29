const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { scripts, web } = require("./web_source.js");
const { blocked, memoryStorage, openTab, settle } = require("./test_device_prefs.js");

const key = "parlor-room-theme";

// One browser tab, with the theme it shows.
async function openPage(storage, prefersDark) {
  const tab = await openTab(storage, { dark: prefersDark });
  return {
    ...tab,
    scheme: () => tab.root.scheme,
    bar: () => tab.doc.meta.getAttribute("content"),
    chooser: tab.node("theme"),
    choose: value => tab.choose("theme", value),
  };
}

(async () => {
  const { BAR_COLORS, resolveScheme } = await import(pathToFileURL(path.join(web, "lib/theme.js")).href);

  assert.equal(resolveScheme("system", true), "dark");
  assert.equal(resolveScheme("system", false), "light");
  assert.equal(resolveScheme("light", true), "light");
  assert.equal(resolveScheme("dark", false), "dark");

  // A first visit follows the device, and so does every later device change in System mode.
  const phone = memoryStorage();
  const first = await openPage(phone, false);
  assert.equal(first.scheme(), "light");
  assert.deepEqual(first.chooser.childNodes.map(option => [option.value, option.textContent]),
    [["system", "System"], ["light", "Light"], ["dark", "Dark"]]);
  assert.equal(first.chooser.value, "system");
  assert.equal(first.bar(), BAR_COLORS.light);
  first.deviceChanges(true);
  assert.equal(first.scheme(), "dark");
  assert.equal(first.bar(), BAR_COLORS.dark);
  first.press("rail-settings");
  first.press("open-theme");
  assert.equal(first.node("theme-dialog").open, true);
  assert.equal(first.node("theme-dialog").firstChild.id, "theme-title", "the drawn dialog replaces the old markup");
  assert.match(first.node("theme-note").textContent, /^This device only\./);

  // Light and Dark ignore the device setting, and the choice is saved for the next page load.
  first.choose("light");
  assert.equal(phone.values.get(key), "light");
  assert.equal(first.scheme(), "light");
  first.deviceChanges(false);
  first.deviceChanges(true);
  assert.equal(first.scheme(), "light");
  const reloaded = await openPage(phone, true);
  assert.equal(reloaded.scheme(), "light");
  assert.equal(reloaded.chooser.value, "light");
  reloaded.choose("dark");
  reloaded.deviceChanges(false);
  assert.equal(reloaded.scheme(), "dark");

  // A second device keeps its own choice.
  const laptop = memoryStorage();
  const other = await openPage(laptop, false);
  assert.equal(other.scheme(), "light");
  assert.equal(laptop.values.has(key), false);
  assert.equal(phone.values.get(key), "dark");

  // A back to System choice follows the device again.
  reloaded.choose("system");
  assert.equal(reloaded.scheme(), "light");

  // The site default fills in only where this device has no choice of its own; a bad value is ignored.
  other.applySite({ display: { theme: "dark" } });
  assert.equal(other.scheme(), "dark");
  await settle();
  assert.equal(other.chooser.value, "dark");
  const chosen = await openPage(memoryStorage([[key, "light"]]), true);
  chosen.applySite({ display: { theme: "dark" } });
  assert.equal(chosen.scheme(), "light");
  const odd = await openPage(memoryStorage(), true);
  odd.applySite({ display: { theme: "neon" } });
  await settle();
  assert.equal(odd.chooser.value, "system");
  odd.applySite(undefined);
  assert.equal(odd.scheme(), "dark");

  // A value that is not a theme changes nothing; a blocked store keeps the choice for this page only.
  odd.choose("neon");
  assert.equal(odd.scheme(), "dark");
  const locked = await openPage(blocked, true);
  locked.choose("light");
  assert.equal(locked.scheme(), "light");

  // No script of a module folder names a color: each one uses a token of shell/app.css. The one pair a script needs,
  // the browser bar, is in web/theme.js, where tests/test_theme_contrast.py compares it with the tokens. The colors that a
  // person can choose are data in lib/colors.js, and tests/test_colors.js checks each of them.
  const folderScripts = scripts.filter(name => name.includes("/") && name !== "lib/colors.js");
  assert.ok(folderScripts.includes("messages/ui-messages.js") && folderScripts.includes("lib/theme.js"));
  for (const name of folderScripts) {
    const text = fs.readFileSync(path.join(web, name), "utf8");
    assert.doesNotMatch(text, /#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(/, name);
  }
  console.log("Theme follows the device in System mode, keeps Light and Dark, and stays local to the browser.");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
