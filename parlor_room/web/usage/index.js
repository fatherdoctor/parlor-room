// The ring of a one-on-one chat, and the sheet "Limits" behind it. On a phone it stands at the top right of the chat, on a
// wide page in the foot of the side menu.
import { can } from "../core/me.js";
import { subscribe } from "../core/store.js";
import { PHONE } from "../shell/phone.js";
import { html, render } from "../vendor/preact-htm.js";
import { UsageRing, loadUsage } from "./ring.js";

const REFRESH_MS = 5 * 60 * 1000;

// There is one ring, and it changes its place with the layout of the page. An open sheet closes with that.
function placeRing() {
  const phone = window.matchMedia(PHONE);
  const bar = document.getElementById("usage");
  // A test of the modules alone has no side menu.
  const foot = document.getElementById("rail-usage") ?? bar;
  let host = null;
  const place = () => {
    const next = phone.matches ? bar : foot;
    if (next === host) return;
    if (host) render(null, host);
    host = next;
    render(html`<${UsageRing} />`, host);
  };
  phone.addEventListener("change", place);
  place();
}

export function init() {
  placeRing();
  // A new device is let in after the modules start, so the first read waits for the first list.
  const stop = subscribe(({ site }) => {
    if (!site) return;
    stop();
    // The server gives the numbers only to a user who may write.
    const read = () => { if (can("write")) void loadUsage(); };
    read();
    setInterval(() => { if (!document.hidden) read(); }, REFRESH_MS);
  });
}
