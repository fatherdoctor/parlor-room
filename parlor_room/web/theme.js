import { DEVICE_PREFS, browserStorage, readDevicePref, saveDevicePref } from "./device-prefs.js";

// The browser bar takes the header color of each scheme (--panel in app.css).
export const BAR_COLORS = Object.freeze({ light: "#ffffff", dark: "#1b1d24" });

// System follows the device setting; Light and Dark keep their scheme whatever the device says.
export function resolveScheme(theme, prefersDark) {
  if (theme === "light" || theme === "dark") return theme;
  return prefersDark ? "dark" : "light";
}

// Wires the Theme dialog and keeps the page's scheme current. Returns the hook for the site default.
export function initTheme(doc, win) {
  const chooser = doc.getElementById("theme");
  const media = win.matchMedia("(prefers-color-scheme: dark)");
  let current = readDevicePref(browserStorage(), "theme");
  const render = () => {
    const scheme = resolveScheme(current.value, media.matches);
    doc.documentElement.dataset.scheme = scheme;
    doc.querySelector('meta[name="theme-color"]')?.setAttribute("content", BAR_COLORS[scheme]);
    chooser.value = current.value;
  };
  // A device change reaches the page only in System mode: resolveScheme ignores it for Light and Dark.
  media.addEventListener("change", render);
  chooser.addEventListener("change", () => {
    if (!DEVICE_PREFS.theme.values.includes(chooser.value)) return;
    // A refused save keeps the theme for this page.
    saveDevicePref(browserStorage(), "theme", chooser.value);
    current = { value: chooser.value, source: "device" };
    render();
  });
  doc.getElementById("open-theme").addEventListener("click", () => doc.getElementById("theme-dialog").showModal());
  render();
  return {
    // The site default applies only where this device has made no choice of its own.
    applySite(site) {
      if (current.source === "device") return;
      current = readDevicePref(browserStorage(), "theme", site?.display?.theme);
      render();
    },
  };
}
