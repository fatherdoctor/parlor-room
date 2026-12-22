const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

const web = path.join(__dirname, "../parlor_room/web");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
const app = require("./web_source.js").appSource();

// A small stand-in for the DOM: enough to read what the panel shows and to press its button.
function fakeDocument() {
  const dialog = { opened: 0, showModal() { this.opened += 1; } };
  const make = tag => ({
    tag, id: "", className: "", textContent: "", type: "", attributes: {}, children: [], listeners: {},
    setAttribute(name, value) { this.attributes[name] = value; },
    append(...nodes) { this.children.push(...nodes); },
    addEventListener(name, callback) { this.listeners[name] = callback; },
  });
  return {
    dialog,
    createElement: make,
    getElementById: id => (id === "add-agent-dialog" ? dialog : null),
  };
}

function container() {
  return { children: ["Select a session to view its conversation."], replaceChildren(...nodes) { this.children = nodes; } };
}

(async () => {
  const { showFirstSetup } = await import(pathToFileURL(path.join(web, "settings/first-setup.js")).href);

  const doc = fakeDocument();
  const events = container();
  const statuses = [];
  const panel = showFirstSetup(doc, events, { name: "Back office" }, (...status) => statuses.push(status));
  assert.deepEqual(events.children, [panel], "the empty page replaces the select-a-session hint");
  const [title, intro, add] = panel.children;
  assert.equal(title.textContent, "Back office");
  assert.match(intro.textContent, /^No agents yet\./);
  assert.equal(add.textContent, "Add an agent");
  assert.equal(add.attributes["aria-controls"], "add-agent-dialog");
  assert.deepEqual(statuses, [["plain", "No agents yet"]]);
  add.listeners.click();
  assert.equal(doc.dialog.opened, 1);

  // A site with no usable name still gets a heading, and model or site text never becomes markup.
  for (const site of [undefined, {}, { name: "" }, { name: 7 }]) {
    const fallback = showFirstSetup(fakeDocument(), container(), site, () => {});
    assert.equal(fallback.children[0].textContent, "Parlor Room");
  }
  const marked = showFirstSetup(fakeDocument(), container(), { name: "<b>x</b>" }, () => {});
  assert.equal(marked.children[0].textContent, "<b>x</b>");

  // The page names the dialog the button opens, and only an empty roster loads the module.
  assert.match(html, /<dialog id="add-agent-dialog"[^>]*aria-labelledby="add-agent-title"/);
  assert.match(html, /README section "Add an agent"/);
  assert.match(app, /\} else showNoSessions\(\);/);
  assert.match(app, /else if \(!sessions\.length\) showNoSessions\(\);/, "unlinking the last agent shows it too");
  assert.match(app, /import\("\.\.\/settings\/first-setup\.js"\)\.then\(setup => setup\.showFirstSetup\(document, events, site, setSessionStatus\)\);/);
  console.log("first setup: ok");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
