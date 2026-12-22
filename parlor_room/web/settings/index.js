// The settings of the page: the display settings of this device, the Settings dialog with the `settings` slot, and
// the fit of the page to a phone's visible area.
import { provide } from "../core/slots.js";
import { SettingsMenuItem, mountDisplayDialogs, mountSettings } from "./dialogs.js";
import { fitVisibleViewport, initDisplay } from "./ui-settings.js";

export function init() {
  initDisplay();
  mountDisplayDialogs();
  provide("menu:all", { id: "settings", order: 90, component: SettingsMenuItem });
  fitVisibleViewport();
  // This module starts first, and the later ones still have to fill the slot. app.js starts them all in one turn,
  // so a microtask runs after the last of them.
  queueMicrotask(mountSettings);
}
