// The owner-only Settings list, with invented hosts and no live server.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { fakeDocument, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
globalThis.cancelAnimationFrame = clearTimeout;
const load = name => import(pathToFileURL(path.join(web, name)).href);
const owner = { account: "kite", role: "owner", capabilities: ["read", "administer"] };

async function start(person, answer) {
  const doc = fakeDocument([["button", "open-settings"], ["div", "host"]]);
  doc.removeEventListener = (type, callback) => { doc.listeners[type] = doc.listeners[type].filter(item => item !== callback); };
  const asked = [];
  Object.assign(globalThis, { document: doc, fetch: async (url, options) => {
    asked.push([url, options.method ?? "GET"]);
    return answer();
  } });
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { HostsSetting } = await load("hosts/host-list.js");
  setMe(person);
  const host = doc.getElementById("host");
  render(html`<${HostsSetting} />`, host);
  await settle();
  return { host, asked, setMe, open: async () => { doc.getElementById("open-settings").fire("click"); await settle(); },
    end: async () => { render(null, host); await settle(); } };
}
const response = (status, body = {}) => ({ ok: status === 200, status, json: async () => body });

test("only a known owner requests hosts, on each Settings opening", async () => {
  for (const person of [
    { ...owner, account: null }, { ...owner, role: "viewer" },
    { ...owner, capabilities: ["read"] }, { ...owner, role: "operator" },
  ]) {
    const page = await start(person, () => response(200, { hosts: [] }));
    await page.open();
    assert.deepEqual(page.asked, []);
    assert.equal(page.host.textContent, "");
    await page.end();
  }
  const page = await start(owner, () => response(200, { hosts: [] }));
  assert.deepEqual(page.asked, []);
  await page.open();
  assert.match(page.host.textContent, /Hosts.*No remote hosts/s);
  await page.open();
  assert.deepEqual(page.asked, [["/api/hosts", "GET"], ["/api/hosts", "GET"]]);
  await page.end();
});

test("disabled has no heading; other errors offer a retry", async () => {
  let status = 404;
  const page = await start(owner, () => response(status, status === 503 ? { error: "remote_unavailable" } : {}));
  await page.open();
  assert.equal(page.host.textContent, "");
  status = 503;
  await page.open();
  assert.match(page.host.textContent, /Hosts.*Could not load/s);
  status = 200;
  await page.end();
});

test("shows trust, chats, contact and warnings as text, including removed records", async () => {
  const hosts = [
    { id: "h1", label: "<b>North</b>", trust: "connected", last_contact: 1760000000, release: "<i>1.0</i>", clock_differs: -121,
      chats: [{ id: "c1", label: "<img src=x>", state: "connected", provider: "codex" }, { id: "c2", label: "Quiet", state: "unavailable" }] },
    { id: "h2", label: "West", trust: "not_connected", chats: [] },
    { id: "h3", label: "East", trust: "never_connected", chats: [] },
    { id: "h4", trust: "removed", chats: [] },
    { id: "h5", label: "South", trust: "contested", chats: [] },
    { id: "h6", label: "Center", trust: "needs_update", release: "2.0", chats: [] },
  ];
  const page = await start(owner, () => response(200, { hosts }));
  await page.open();
  const words = page.host.textContent;
  for (const word of ["<b>North</b>", "<i>1.0</i>", "<img src=x>", "Connected", "Unavailable", "Not connected", "Never connected", "Removed", "Contested", "Needs update", "2.0", "h4", "Last contact", "121 seconds", "behind"]) assert.ok(words.includes(word), word);
  assert.equal(page.host.all(node => ["b", "i", "img"].includes(node.localName)).length, 0);
  assert.equal(page.host.all(node => node.localName === "button").length, 0);
  await page.end();
});

test("a late answer cannot reveal hosts after the owner changes", async () => {
  let finish;
  const page = await start(owner, () => new Promise(resolve => { finish = resolve; }));
  await page.open();
  page.setMe({ account: "moss", role: "viewer", capabilities: ["read"] });
  await settle();
  finish(response(200, { hosts: [{ id: "h1", label: "Secret", trust: "connected" }] }));
  await settle();
  assert.equal(page.host.textContent, "");
  await page.end();
});
