// The page a signed-in browser shows while the site has no sessions: "Add your first agent" (onboard/first-agent.js), in the
// place of the conversation.
import { FirstAgent } from "../onboard/first-agent.js";
import { html, render } from "../vendor/preact-htm.js";

let shown = null;

// Called again with each refresh of an empty list. The view then stays as it is, with what the person typed and the focus.
export function showFirstSetup(doc, container, site, setStatus) {
  if (shown?.parentNode !== container) {
    const host = shown = doc.createElement("div");
    container.replaceChildren(host);
    // The messages module replaces the children of `container` itself. The view must end then, because it asks the server.
    const watch = new MutationObserver(() => {
      if (host.parentNode === container) return;
      watch.disconnect();
      render(null, host);
    });
    watch.observe(container, { childList: true });
  }
  render(html`<${FirstAgent} site=${site} />`, shown);
  setStatus("plain", "No agents yet");
  return shown;
}
