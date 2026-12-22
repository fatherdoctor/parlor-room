const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { pathToFileURL } = require("node:url");

const web = path.join(__dirname, "../parlor_room/web");
const { css: pageCss, declarations } = require("./web_source.js");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
const css = pageCss();
const options = Array.from(html.matchAll(/<option value="([^"]+)"( selected)?/g));
const textSizeOptions = options.filter(([, value]) =>
  ["small", "standard", "large", "extra-large"].includes(value));
const standard = textSizeOptions.find(([, , selected]) => selected)[1];
const key = "parlor-room-text-size";
const code = declarations(["textSizeSource", "applyTextSize", "initTextSize", "applySiteDisplay"]);

function openPage(prefs, storage, site) {
  const root = { dataset: {} };
  const events = {};
  const chooser = {
    options: textSizeOptions.map(([, value]) => ({ value })),
    value: standard,
    addEventListener(name, callback) { events[name] = callback; },
  };
  const dialog = { open: false, showModal() { this.open = true; } };
  const elements = {
    "text-size": chooser,
    "text-size-dialog": dialog,
    "open-text-size": { addEventListener(name, callback) { events[name] = callback; } },
  };
  vm.runInNewContext(code + "\ninitTextSize();\nif (site) applySiteDisplay(site);", {
    ...prefs,
    site,
    document: { documentElement: root },
    element: id => elements[id],
    // browserStorage lives in device-prefs.js; the page under test reads this browser's storage through it.
    browserStorage: () => ({
      getItem(name) { return storage.get(name); },
      setItem(name, value) { storage.set(name, value); },
    }),
    theme: { applySite() {} },
  });
  return { chooser, dialog, root, events };
}

(async () => {
  const prefs = await import(pathToFileURL(path.join(web, "lib/device-prefs.js")).href);
  const phone = new Map();
  const laptop = new Map();
  const phonePage = openPage(prefs, phone);
  phonePage.events.click();
  assert.equal(phonePage.dialog.open, true);
  phonePage.chooser.value = "extra-large";
  phonePage.events.change();
  assert.equal(phone.get(key), "extra-large");
  assert.equal(phonePage.root.dataset.textSize, "extra-large");
  assert.equal(openPage(prefs, phone).chooser.value, "extra-large");
  assert.equal(openPage(prefs, laptop).root.dataset.textSize, standard);
  assert.equal(openPage(prefs, new Map([[key, "invalid"]])).root.dataset.textSize, standard);

  const blockedStorage = {
    get() { throw new Error("Storage blocked"); },
    set() { throw new Error("Storage blocked"); },
  };
  const blockedPage = openPage(prefs, blockedStorage);
  blockedPage.chooser.value = "large";
  blockedPage.events.change();
  assert.equal(blockedPage.root.dataset.textSize, "large");
  for (const [, value] of textSizeOptions) {
    if (value !== standard) assert(css.includes(`[data-text-size="${value}"]`));
  }
  // The site default fills in only where this device has no choice of its own.
  assert.equal(openPage(prefs, new Map(), { display: { textSize: "large" } }).root.dataset.textSize, "large");
  assert.equal(openPage(prefs, phone, { display: { textSize: "small" } }).root.dataset.textSize, "extra-large");
  assert.equal(openPage(prefs, new Map(), { display: { textSize: "huge" } }).root.dataset.textSize, standard);
  const sitePage = openPage(prefs, laptop, { display: { textSize: "large" } });
  sitePage.chooser.value = "small";
  sitePage.events.change();
  assert.equal(laptop.get(key), "small");
  console.log("Text size applies immediately, survives reload, and stays local to the browser.");
})();
