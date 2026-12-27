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
    asked.push([url, options.method ?? "GET", options.body]);
    return answer(url, options);
  } });
  const { answerUpcalls } = await load("core/legacy-dom.js");
  answerUpcalls({ refreshSessionSummaries: async () => {} });
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { HostsSetting } = await load("hosts/host-list.js");
  setMe(person);
  const host = doc.getElementById("host");
  render(html`<${HostsSetting} />`, host);
  await settle();
  return { host, doc, asked, setMe, open: async () => { doc.getElementById("open-settings").fire("click"); await settle(); },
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
  assert.match(page.host.textContent, /Computers.*No remote computers/s);
  await page.open();
  assert.deepEqual(page.asked, [["/api/hosts", "GET", undefined], ["/api/hosts", "GET", undefined]]);
  await page.end();
});

test("disabled has no heading; other errors offer a retry", async () => {
  let answer;
  const page = await start(owner, () => answer());
  for (const [name, next, shown] of [
    ["no remote access", () => response(404), false],
    ["a store that cannot be read", () => response(503, { error: "remote_unavailable" }), true],
    ["no remote access again", () => response(404), false],
    ["an error of a proxy", () => response(502), true],
    ["an error of the server", () => response(500, { error: "other" }), true],
    ["a network fault", () => Promise.reject(new TypeError("Failed to fetch")), true],
  ]) {
    answer = next;
    await page.open();
    if (shown) assert.match(page.host.textContent, /Computers.*Could not load/s, name);
    else assert.equal(page.host.textContent, "", name);
  }
  await page.end();
});

test("shows trust, chats, contact and warnings as text, including removed records", async () => {
  const today = new Date();
  today.setHours(17, 49, 32, 0);
  const previous = new Date(2020, 0, 2, 10, 38, 59);
  const hosts = [
    { id: "h1", label: "<b>North</b>", trust: "connected", last_contact: today.getTime() / 1000, release: "<i>1.0</i>", clock_differs: -121,
      chats: [{ id: "c1", label: "<img src=x>", state: "connected", provider: "codex" }, { id: "c2", label: "Quiet", state: "unavailable" }] },
    { id: "h2", label: "West", trust: "not_connected", last_contact: previous.getTime() / 1000, chats: [] },
    { id: "h3", label: "East", trust: "never_connected", chats: [] },
    { id: "h4", trust: "removed", chats: [] },
    { id: "h5", label: "South", trust: "contested", chats: [] },
    { id: "h6", label: "Center", trust: "needs_update", release: "2.0", chats: [] },
  ];
  const page = await start(owner, () => response(200, { hosts }));
  await page.open();
  const words = page.host.textContent;
  for (const word of ["<b>North</b>", "Version: <i>1.0</i>", "<img src=x>", "Connected · Codex", "Unavailable", "Not connected", "Never connected", "Removed", "Contested", "Needs update", "2.0", "h4", "121 seconds", "behind"]) assert.ok(words.includes(word), word);
  const contacts = page.host.all(node => node.localName === "p" && node.textContent.startsWith("Last contact:"));
  assert.deepEqual(contacts.map(node => node.textContent), [
    `Last contact: today, ${today.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}`,
    `Last contact: ${previous.toLocaleDateString()}`,
  ]);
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

const sampleHost = { id: "h123456789abc", label: "<b>North</b>", revision: 3, trust: "connected", chats: [] };
const otherHost = { id: "h123456789abd", label: "Other", revision: 1, trust: "connected", chats: [] };
const samplePreview = { id: sampleHost.id, label: sampleHost.label, revision: 3,
  chats: [{ id: "chat_one", label: "<i>Chat</i>" }],
  counts: { chats: 1, room_members: 2, open_triggers: 3, open_commands: 4 } };
const button = (host, label) => host.all(node => node.localName === "button" && node.textContent === label)[0];
const press = async (host, label) => { const node = button(host, label); assert.ok(node, label); node.fire("click"); await settle(); };

test("preview is scoped, literal, cancellable, and confirmation sends once", async () => {
  let finish;
  let removed = false;
  const page = await start(owner, (url) => {
    if (url === "/api/hosts") return response(200, { hosts: removed ? [otherHost] : [sampleHost, otherHost] });
    if (url.startsWith("/api/hosts/preview?")) return response(200, samplePreview);
    return new Promise(resolve => { finish = resolve; });
  });
  await page.open();
  await press(page.host, "Remove");
  assert.match(page.host.textContent, /<b>North<\/b>.*<i>Chat<\/i>/s);
  assert.match(page.host.textContent, /Its 1 chat leaves the list: <i>Chat<\/i>\. Also affected: 2 room members, 3 open triggers, 4 open commands\. It has to be connected again with a new code\./);
  assert.equal(page.host.all(node => ["b", "i"].includes(node.localName)).length, 0);
  await press(page.host, "Cancel");
  assert.equal(button(page.host, "Confirm removal"), undefined);
  await press(page.host, "Remove");
  const confirm = button(page.host, "Confirm removal");
  confirm.fire("click"); confirm.fire("click");
  await settle();
  const posts = page.asked.filter(([url]) => url === "/api/hosts/remove");
  assert.deepEqual(posts, [["/api/hosts/remove", "POST", JSON.stringify({ id: sampleHost.id, revision: 3 })]]);
  removed = true; finish(response(200, { ok: true })); await settle();
  assert.match(page.host.textContent, /Other/);
  assert.equal(page.host.textContent.includes("North"), false);
  assert.equal(page.asked[1][0], `/api/hosts/preview?id=${sampleHost.id}`);
  await page.end();
});

test("after a removal the focus is on the heading, which stays when the list is read again", async () => {
  let removed = false;
  const page = await start(owner, url => {
    if (url === "/api/hosts") return response(200, { hosts: removed ? [otherHost] : [sampleHost, otherHost] });
    if (url.startsWith("/api/hosts/preview?")) return response(200, samplePreview);
    removed = true;
    return response(200, { ok: true });
  });
  await page.open();
  const heading = () => page.host.all(node => node.localName === "h3")[0];
  let focused = null;
  heading().focus = function () { focused = this; };
  await press(page.host, "Remove");
  assert.equal(focused, null);
  await press(page.host, "Confirm removal");
  assert.equal(page.host.textContent.includes("North"), false);
  assert.ok(focused);
  assert.equal(focused, heading());
  // Without a tabindex a browser gives a heading no focus.
  assert.equal(String(focused.getAttribute("tabindex")), "-1");
  await page.end();
});

test("Cancel during a removal still reads the list again, after an answer and after a lost one", async () => {
  for (const lost of [false, true]) {
    let finish;
    let removed = false;
    const page = await start(owner, url => {
      if (url === "/api/hosts") return response(200, { hosts: removed ? [otherHost] : [sampleHost, otherHost] });
      if (url.startsWith("/api/hosts/preview?")) return response(200, samplePreview);
      return new Promise((resolve, reject) => { finish = lost ? () => reject(new Error("disconnected")) : resolve; });
    });
    await page.open();
    await press(page.host, "Remove");
    await press(page.host, "Confirm removal");
    await press(page.host, "Cancel");
    removed = true; finish(response(200, { ok: true })); await settle();
    assert.match(page.host.textContent, /Other/);
    assert.equal(page.host.textContent.includes("North"), false);
    await page.end();
  }
});

test("out of order previews, invalid revisions and conflicts require a fresh preview", async () => {
  const waiting = [];
  let preview = samplePreview;
  const page = await start(owner, url => {
    if (url === "/api/hosts") return response(200, { hosts: [sampleHost, otherHost] });
    if (url.startsWith("/api/hosts/preview?")) return new Promise(resolve => waiting.push(resolve));
    return response(409, { error: "stale_revision" });
  });
  await page.open();
  await press(page.host, "Remove");
  await press(page.host, "Cancel");
  await press(page.host, "Remove");
  waiting[0](response(200, preview)); await settle();
  assert.equal(button(page.host, "Confirm removal"), undefined);
  waiting[1](response(200, { ...preview, revision: 4 })); await settle();
  assert.equal(button(page.host, "Confirm removal"), undefined);
  await press(page.host, "Cancel"); await press(page.host, "Remove");
  waiting[2](response(200, preview)); await settle();
  await press(page.host, "Confirm removal");
  assert.match(page.host.textContent, /request a new preview/);
  assert.equal(button(page.host, "Confirm removal"), undefined);
  await page.end();
});

test("owner changes invalidate an outstanding preview even if the role changes back", async () => {
  let finish;
  const page = await start(owner, url => url === "/api/hosts" ? response(200, { hosts: [sampleHost] }) : new Promise(resolve => { finish = resolve; }));
  await page.open(); await press(page.host, "Remove");
  page.setMe({ ...owner, role: "viewer" }); page.setMe(owner);
  finish(response(200, samplePreview)); await settle();
  assert.equal(button(page.host, "Confirm removal"), undefined);
  await page.end();
});

test("a failed or malformed removal response never enables a retry without another preview", async () => {
  let attempts = 0;
  const page = await start(owner, url => {
    if (url === "/api/hosts") return response(200, { hosts: [sampleHost] });
    if (url.startsWith("/api/hosts/preview?")) return response(200,
      { ...samplePreview, counts: { chats: 1, room_members: 0, open_triggers: 0, open_commands: 0 } });
    attempts += 1;
    return attempts === 1 ? Promise.reject(new Error("disconnected")) : response(200, { ok: true, unexpected: true });
  });
  await page.open(); await press(page.host, "Remove");
  assert.match(page.host.textContent, /Its 1 chat leaves the list: <i>Chat<\/i>\. It has to be connected again with a new code\./);
  assert.doesNotMatch(page.host.textContent, /Also affected|room members|open triggers|open commands/);
  await press(page.host, "Confirm removal");
  assert.equal(button(page.host, "Confirm removal"), undefined);
  await press(page.host, "Cancel"); await press(page.host, "Remove"); await press(page.host, "Confirm removal");
  assert.equal(button(page.host, "Confirm removal"), undefined);
  assert.equal(attempts, 2);
  await page.end();
});

test("reopening Settings invalidates a late preview", async () => {
  let finish;
  const page = await start(owner, url => url === "/api/hosts" ? response(200, { hosts: [sampleHost] }) : new Promise(resolve => { finish = resolve; }));
  await page.open(); await press(page.host, "Remove");
  await page.open();
  finish(response(200, samplePreview)); await settle();
  assert.equal(button(page.host, "Confirm removal"), undefined);
  await page.end();
});
