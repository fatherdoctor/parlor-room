const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument } = require("./test_device_prefs.js");

const web = path.join(__dirname, "../parlor_room/web");
const html = fs.readFileSync(path.join(web, "index.html"), "utf8");
const app = require("./web_source.js").appSource();

// The conversation area, with the hint the page starts with.
function container() {
  const node = new FakeNode("div");
  node.append(new FakeNode("p"));
  return node;
}

(async () => {
  const { showFirstSetup } = await import(pathToFileURL(path.join(web, "settings/first-setup.js")).href);

  const doc = fakeDocument([["dialog", "add-agent-dialog"]]);
  globalThis.document = doc;
  const events = container();
  const statuses = [];
  const show = () => showFirstSetup(doc, events, { name: "Back office" }, (...status) => statuses.push(status));
  const panel = show();
  assert.deepEqual(events.childNodes, [panel], "the empty page replaces the select-a-session hint");
  assert.equal(panel.localName, "section");
  assert.equal(panel.getAttribute("class"), "first-setup");
  assert.equal(panel.getAttribute("aria-labelledby"), "first-setup-title");
  const [title, intro, add] = panel.childNodes;
  assert.equal(title.id, "first-setup-title");
  assert.equal(title.textContent, "Back office");
  assert.match(intro.textContent, /^No agents yet\./);
  assert.equal(add.textContent, "Add an agent");
  assert.equal(add.getAttribute("aria-controls"), "add-agent-dialog");
  assert.deepEqual(statuses, [["plain", "No agents yet"]]);
  assert.equal(doc.getElementById("add-agent-dialog").open, false);
  add.fire("click");
  assert.equal(doc.getElementById("add-agent-dialog").open, true);

  // The messages module draws over the panel with its own nodes; the panel must come back after that.
  events.replaceChildren(new FakeNode("article"));
  const again = show();
  assert.deepEqual(events.childNodes, [again]);
  assert.equal(again.firstChild.textContent, "Back office");

  // A site with no usable name still gets a heading, and model or site text never becomes markup.
  for (const site of [undefined, {}, { name: "" }, { name: 7 }]) {
    const fallback = showFirstSetup(doc, container(), site, () => {});
    assert.equal(fallback.firstChild.textContent, "Parlor Room");
  }
  const marked = showFirstSetup(doc, container(), { name: "<b>x</b>" }, () => {});
  assert.deepEqual(marked.firstChild.childNodes.map(node => [node.nodeType, node.data]), [[3, "<b>x</b>"]]);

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
