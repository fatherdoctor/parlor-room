// The display settings of this device, and the fit of the page to a phone's visible area.
import { fitVisibleViewport, initDisplay } from "./ui-settings.js";

export function init() {
  initDisplay();
  fitVisibleViewport();
}
