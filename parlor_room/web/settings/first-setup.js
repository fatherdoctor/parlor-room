// The page a signed-in browser shows while the site has no sessions. It names the site and offers Add an agent,
// which explains the owner's step on the host: the page itself never starts, links or registers an agent.
import { html, render } from "../vendor/preact-htm.js";

function FirstSetup({ site, onAdd }) {
  const name = typeof site?.name === "string" && site.name ? site.name : "Parlor Room";
  return html`
    <section class="first-setup" aria-labelledby="first-setup-title">
      <h2 id="first-setup-title">${name}</h2>
      <p>No agents yet. Add an existing agent session to start a conversation.</p>
      <button type="button" id="add-agent" aria-haspopup="dialog" aria-controls="add-agent-dialog"
              onClick=${onAdd}>Add an agent</button>
    </section>
  `;
}

export function showFirstSetup(doc, container, site, setStatus) {
  // The messages module replaces the children of `container` itself, so Preact must not keep a tree there. The panel
  // is drawn once in a host of its own and then moved.
  const host = doc.createElement("div");
  render(html`<${FirstSetup} site=${site} onAdd=${() => doc.getElementById("add-agent-dialog").showModal()} />`, host);
  const panel = host.firstChild;
  container.replaceChildren(panel);
  setStatus("plain", "No agents yet");
  return panel;
}
