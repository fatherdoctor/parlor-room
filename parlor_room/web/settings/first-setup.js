// The page a signed-in browser shows while the site has no sessions. It names the site and offers Add an agent,
// which explains the owner's step on the host: the page itself never starts, links or registers an agent.
export function showFirstSetup(doc, container, site, setStatus) {
  const panel = doc.createElement("section");
  panel.className = "first-setup";
  panel.setAttribute("aria-labelledby", "first-setup-title");
  const title = doc.createElement("h2");
  title.id = "first-setup-title";
  title.textContent = typeof site?.name === "string" && site.name ? site.name : "Parlor Room";
  const intro = doc.createElement("p");
  intro.textContent = "No agents yet. Add an existing agent session to start a conversation.";
  const add = doc.createElement("button");
  add.type = "button";
  add.id = "add-agent";
  add.textContent = "Add an agent";
  add.setAttribute("aria-haspopup", "dialog");
  add.setAttribute("aria-controls", "add-agent-dialog");
  add.addEventListener("click", () => doc.getElementById("add-agent-dialog").showModal());
  panel.append(title, intro, add);
  container.replaceChildren(panel);
  setStatus("plain", "No agents yet");
  return panel;
}
