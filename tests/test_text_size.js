const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { css: pageCss, web } = require("./web_source.js");
const { blocked, memoryStorage, openTab, settle } = require("./test_device_prefs.js");

const css = pageCss();
const key = "parlor-room-text-size";

(async () => {
  const { DEVICE_PREFS } = await import(pathToFileURL(path.join(web, "lib/device-prefs.js")).href);
  const { values: sizes, fallback: standard } = DEVICE_PREFS.textSize;
  const phone = memoryStorage();
  const laptop = memoryStorage();
  const phonePage = await openTab(phone);

  // The dialog offers every size, and the choice of this device is the selected one.
  const chooser = phonePage.node("text-size");
  assert.deepEqual(chooser.childNodes.map(option => option.value), sizes);
  assert.deepEqual(chooser.childNodes.map(option => option.textContent), ["Small", "Standard", "Large", "Extra large"]);
  assert.equal(chooser.value, standard);
  assert.equal(chooser.getAttribute("aria-labelledby"), "text-size-title");
  assert.equal(phonePage.node("text-size-title").textContent, "Text size");

  phonePage.press("rail-settings");
  phonePage.press("open-text-size");
  assert.equal(phonePage.node("text-size-dialog").open, true);
  assert.equal(phonePage.node("theme-dialog").open, false);
  phonePage.choose("text-size", "extra-large");
  assert.equal(phone.values.get(key), "extra-large");
  assert.equal(phonePage.root.textSize, "extra-large");
  assert.equal((await openTab(phone)).node("text-size").value, "extra-large");
  assert.equal((await openTab(laptop)).root.textSize, standard);
  assert.equal((await openTab(memoryStorage([[key, "invalid"]]))).root.textSize, standard);

  // A value that is not a size changes nothing; a blocked store keeps the choice for this page only.
  phonePage.choose("text-size", "huge");
  assert.equal(phonePage.root.textSize, "extra-large");
  assert.equal(phone.values.get(key), "extra-large");
  const blockedPage = await openTab(blocked);
  blockedPage.choose("text-size", "large");
  assert.equal(blockedPage.root.textSize, "large");
  blockedPage.applySite({ display: { textSize: "small" } });
  assert.equal(blockedPage.root.textSize, "large");
  for (const value of sizes) {
    if (value !== standard) assert(css.includes(`[data-text-size="${value}"]`));
  }

  // The site default fills in only where this device has no choice of its own.
  const sized = async (storage, textSize) => {
    const page = await openTab(storage);
    page.applySite({ display: { textSize } });
    await settle();
    assert.equal(page.node("text-size").value, page.root.textSize, "the dialog shows the size of the page");
    return page;
  };
  assert.equal((await sized(memoryStorage(), "large")).root.textSize, "large");
  assert.equal((await sized(phone, "small")).root.textSize, "extra-large");
  assert.equal((await sized(memoryStorage(), "huge")).root.textSize, standard);
  const sitePage = await sized(laptop, "large");
  assert.equal(laptop.values.has(key), false);
  sitePage.choose("text-size", "small");
  assert.equal(laptop.values.get(key), "small");
  console.log("Text size applies immediately, survives reload, and stays local to the browser.");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
