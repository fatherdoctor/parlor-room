// The display settings of this device (text size, theme): their slice and how they reach the page. Also the phone
// viewport fit. The dialogs that show and change the settings are in dialogs.js.
import { conversationHistory, message } from "../core/legacy-dom.js";
import { createSlice, getState } from "../core/store.js";
import { DEVICE_PREFS, browserStorage, readDevicePref, saveDevicePref } from "../lib/device-prefs.js";
import { BAR_COLORS, resolveScheme } from "../lib/theme.js";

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
    // The keyboard comes after the focus, and the dialog is lower from now on.
    const field = document.activeElement;
    if (field?.matches?.("dialog[open] :is(input, textarea, select)")) field.scrollIntoView({ block: "nearest" });
  }
  update();
  viewport.addEventListener("resize", update);
  viewport.addEventListener("scroll", update);
}

// For each display setting its `value` and its `source`: "device", "site" or "default".
const displaySlice = createSlice("ui.settings", { textSize: {}, theme: {} });
let deviceIsDark;

export const displaySettings = state => state["ui.settings"];

// These attributes sit on the root element, outside every component, and the first paint needs them. So a write
// sets them at once and does not wait for a component to draw.
function applyDisplay() {
  const { textSize, theme } = displaySettings(getState());
  const root = document.documentElement;
  // A device change shows only in System mode: resolveScheme ignores it for Light and Dark.
  const scheme = resolveScheme(theme.value, deviceIsDark.matches);
  root.dataset.textSize = textSize.value;
  root.dataset.scheme = scheme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", BAR_COLORS[scheme]);
}

function setDisplay(changes) {
  displaySlice.update(current => ({ ...current, ...changes }));
  applyDisplay();
}

// A choice made on this device, by the reader.
export function chooseDisplay(name, value) {
  if (!DEVICE_PREFS[name].values.includes(value)) return;
  // A refused save keeps the choice for this page.
  saveDevicePref(browserStorage(), name, value);
  setDisplay({ [name]: { value, source: "device" } });
}

// The site default applies only where this device has made no choice of its own.
export function applySiteDisplay(site) {
  const current = displaySettings(getState());
  const open = Object.keys(current).filter(name => current[name].source !== "device");
  setDisplay(Object.fromEntries(open.map(name =>
    [name, readDevicePref(browserStorage(), name, site?.display?.[name])])));
}

export function initDisplay() {
  deviceIsDark = window.matchMedia("(prefers-color-scheme: dark)");
  deviceIsDark.addEventListener("change", applyDisplay);
  applySiteDisplay();
}
