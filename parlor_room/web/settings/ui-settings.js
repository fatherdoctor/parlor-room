// The display settings of this device (text size, theme): their slice and how they reach the page. Also the phone
// viewport fit and the zoom of an iPhone or an iPad. The dialogs that show and change the settings are in dialogs.js.
import { conversationHistory, message } from "../core/legacy-dom.js";
import { createSlice, getState } from "../core/store.js";
import { DEVICE_PREFS, browserStorage, readDevicePref, saveDevicePref } from "../lib/device-prefs.js";
import { BAR_COLORS, resolveScheme } from "../lib/theme.js";

function showField(node) {
  if (node?.matches?.("dialog[open] :is(input, textarea, select)")) node.scrollIntoView({ block: "nearest" });
}

// A phone keyboard can shrink and pan the visible area without resizing the layout viewport.
export function fitVisibleViewport() {
  const viewport = window.visualViewport;
  if (!viewport) return;
  let previousHeight = viewport.height;
  function update() {
    // Pinch zoom magnifies and pans the layout and does not change it. The height without the zoom says whether the keyboard
    // is open, also while the page is zoomed.
    const zoomed = viewport.scale !== 1;
    const height = zoomed ? Math.round(viewport.height * viewport.scale) : viewport.height;
    if (zoomed && Math.abs(height - previousHeight) <= 2) return;
    const keepNewestVisible = height < previousHeight && document.activeElement === message;
    const style = document.documentElement.style;
    style.setProperty("--visible-height", height + "px");
    if (!zoomed) style.setProperty("--visible-top", viewport.offsetTop + "px");
    previousHeight = height;
    if (keepNewestVisible) conversationHistory.scrollTop = conversationHistory.scrollHeight;
    // The keyboard comes after the focus, and the dialog is lower from now on.
    showField(document.activeElement);
  }
  update();
  // The next field of a dialog, while the keyboard stays open.
  document.addEventListener?.("focusin", event => showField(event.target));
  viewport.addEventListener("resize", update);
  viewport.addEventListener("scroll", update);
}

// Safari on an iPhone or an iPad zooms into a field whose text is under 16 px, so the message box keeps the size of a
// message (`.875rem`) and this leaves the page as it is on the focus; two fingers still zoom. An iPad can name itself a
// Mac, so a Mac with more than one touch point counts as one. Elsewhere the tag stays exactly as it is, because
// `maximum-scale` would stop the two-finger zoom of Android.
export function stopZoomOnFocus() {
  const { userAgent = "", maxTouchPoints = 0 } = globalThis.navigator ?? {};
  const apple = /iPhone|iPad|iPod/.test(userAgent) || (/Macintosh/.test(userAgent) && maxTouchPoints > 1);
  const tag = document.querySelector('meta[name="viewport"]');
  if (!apple || !tag) return;
  const parts = (tag.getAttribute("content") ?? "").split(",").map(part => part.trim()).filter(Boolean);
  // A second call adds nothing twice, and keeps the order of the rest.
  if (parts.some(part => part.startsWith("maximum-scale"))) return;
  tag.setAttribute("content", [...parts, "maximum-scale=1"].join(", "));
}

// The place that the browser keeps for a scrollbar (scrollbar-gutter), and 0 where a scrollbar lies over the page. The
// conversation scrolls and the message box below it does not, so only with this width can both have the same edges.
export function fitScrollbars() {
  // As below: nothing to fit without a layout.
  if (!window.visualViewport) return;
  const probe = document.createElement("div");
  probe.className = "scrollbar-probe";
  const measure = () => {
    document.body.append(probe);
    document.documentElement.style.setProperty("--scrollbar", `${probe.offsetWidth - probe.clientWidth}px`);
    probe.remove();
  };
  measure();
  // The zoom of the browser changes it.
  window.addEventListener("resize", measure);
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
