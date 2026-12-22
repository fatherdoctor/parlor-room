// The ring at the top right of a one-on-one chat, and the sheet "Limits" behind it.
import { subscribe } from "../core/store.js";
import { html, render } from "../vendor/preact-htm.js";
import { UsageRing, loadUsage } from "./ring.js";

const REFRESH_MS = 5 * 60 * 1000;

export function init() {
  render(html`<${UsageRing} />`, document.getElementById("usage"));
  // A new device is let in after the modules start, so the first read waits for the first list.
  const stop = subscribe(({ site }) => {
    if (!site) return;
    stop();
    void loadUsage();
    setInterval(() => { if (!document.hidden) void loadUsage(); }, REFRESH_MS);
  });
}
