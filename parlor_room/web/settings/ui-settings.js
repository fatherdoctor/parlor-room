// The display settings of this device (text size, theme) and the phone viewport fit.
import { conversationHistory, element, message } from "../core/legacy-dom.js";
import { DEVICE_PREFS, browserStorage, readDevicePref, saveDevicePref } from "../lib/device-prefs.js";
import { initTheme } from "../lib/theme.js";

let theme;

// A phone keyboard can shrink and pan the visible area without resizing the layout viewport.
export function fitVisibleViewport() {
  const viewport = window.visualViewport;
  if (!viewport) return;
  let previousHeight = viewport.height;
  function update() {
    if (viewport.scale !== 1) return; // Let pinch zoom magnify and pan the existing layout.
    const height = viewport.height;
    const keepNewestVisible = height < previousHeight && document.activeElement === message;
    const style = document.documentElement.style;
    style.setProperty("--visible-height", height + "px");
    style.setProperty("--visible-top", viewport.offsetTop + "px");
    previousHeight = height;
    if (keepNewestVisible) conversationHistory.scrollTop = conversationHistory.scrollHeight;
  }
  update();
  viewport.addEventListener("resize", update);
  viewport.addEventListener("scroll", update);
}

let textSizeSource = "default";

function applyTextSize({ value, source }) {
  element("text-size").value = value;
  document.documentElement.dataset.textSize = value;
  textSizeSource = source;
}

function initTextSize() {
  const chooser = element("text-size");
  const dialog = element("text-size-dialog");
  applyTextSize(readDevicePref(browserStorage(), "textSize"));
  chooser.addEventListener("change", () => {
    if (!DEVICE_PREFS.textSize.values.includes(chooser.value)) return;
    // A refused save keeps the new size for this page.
    saveDevicePref(browserStorage(), "textSize", chooser.value);
    applyTextSize({ value: chooser.value, source: "device" });
  });
  element("open-text-size").addEventListener("click", () => dialog.showModal());
}

// The site default applies only where this device has made no choice of its own.
export function applySiteDisplay(site) {
  if (textSizeSource !== "device") applyTextSize(readDevicePref(browserStorage(), "textSize", site?.display?.textSize));
  theme.applySite(site);
}

export function initDisplay() {
  initTextSize();
  theme = initTheme(document, window);
}
