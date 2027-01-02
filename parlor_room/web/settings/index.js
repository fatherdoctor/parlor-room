// The settings of the page: the display settings of this device, the Settings dialog with the `settings` slot, the fit
// of the page to a phone's visible area, and the zoom of an iPhone or an iPad on the focus of a field.
import { provide } from "../core/slots.js";
import { ColorSetting, initColors } from "./colors.js";
import { mountDisplayDialogs, mountSettings } from "./dialogs.js";
import { fitScrollbars, fitVisibleViewport, initDisplay, stopZoomOnFocus } from "./ui-settings.js";

export function init() {
  initDisplay();
  initColors();
  mountDisplayDialogs();
  provide("settings", { id: "colors", order: 20, needs: "administer", component: ColorSetting });
  fitScrollbars();
  fitVisibleViewport();
  stopZoomOnFocus();
  // This module starts first, and the later ones still have to fill the slot. app.js starts them all in one turn,
  // so a microtask runs after the last of them.
  queueMicrotask(mountSettings);
}
