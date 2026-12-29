// Settings, "Devices": one colored box per device, how passkeys and sign-ins combine, focus after each action, QR
// codes at phone and desktop widths, and phone + desktop browser checks. The browser tests need Playwright and
// Chromium (CHROMIUM_PATH for a system browser) and are skipped without them. All people and devices are invented.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { serveApp, web } = require("./web_source.js");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // The other tests need no browser.
}

// Preact can look for these once, when it is imported, so they are here before any page module.
globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
globalThis.cancelAnimationFrame = clearTimeout;
const load = name => import(pathToFileURL(path.join(web, name)).href);

const ROLES = { viewer: ["read"], operator: ["read", "write"], owner: ["read", "write", "administer"] };
const seconds = (year, month, day) => new Date(year, month - 1, day, 12).getTime() / 1000;
const device = (id, more = {}) => ({ id, issued: seconds(2025, 12, 3), last_used_day: "2025-12-20", name: null, kind: null, passkey: null, ...more });
const passkey = (id, label, more = {}) => ({ id, label, syncs: false, last_used_day: "2025-12-12", kind: null, this: false, ...more });
const own = () => [device("own-old"), device("own-here", { this_device: true })];
const person = (role, devices) => ({ account: "kite", label: "Kite", role, capabilities: ROLES[role], mail: [], devices });
const everybody = {
  accounts: [{ id: "kite", label: "Kite" }, { id: "moss", label: "<b>Moss</b>" }, { id: "scout", label: "Scout" }, { id: "juniper", label: "Juniper" }],
  devices: [...own().map(item => ({ ...item, account: "kite" })), device("moss-one", { account: "moss", name: "iPhone", kind: "phone" }),
    device("moss-two", { account: "moss", name: "iPad", kind: "tablet" }), device("scout-one", { account: "scout", name: "Mac", kind: "computer" })],
};

// The section in a document of its own, after the person opened Settings. `answers` holds the status of each sign-out.
// `more` is added to the person, and `link` is the answer to "Add a device".
async function start(role, { devices = own(), answers = [], list = everybody, more = {}, link } = {}) {
  const doc = fakeDocument([["button", "open-settings"], ["button", "elsewhere"], ["div", "host"]]);
  doc.createElementNS = (_space, tag) => new FakeNode(tag);
  doc.removeEventListener = (type, callback) => { doc.listeners[type] = doc.listeners[type].filter(item => item !== callback); };
  doc.activeElement = doc.body;
  FakeNode.prototype.focus = function focus() { doc.activeElement = this; };
  FakeNode.prototype.close = function close() { this.open = false; };
  FakeNode.prototype.contains = function contains(node) {
    for (let at = node; at; at = at.parentNode) if (at === this) return true;
    return false;
  };
  const asked = [];
  Object.assign(globalThis, {
    document: doc, localStorage: memoryStorage(),
    fetch: async (url, options) => {
      if (url === "/api/me") return { ok: false, status: 503, json: async () => ({}) };
      asked.push(options.body ? [url, JSON.parse(options.body)] : [url]);
      if (url === "/api/accounts") return { ok: Boolean(list), status: list ? 200 : 503, json: async () => list ?? {} };
      if (url === "/api/devices/link") return { ok: true, status: 200, json: async () => link };
      const status = answers.length ? await answers.shift() : 200;
      if (!status) throw new TypeError("No connection");
      return { ok: status === 200, status, json: async () => ({}) };
    },
  });
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { DevicesSetting } = await load("access/devices.js");
  setMe({ ...person(role, devices), ...more });
  const host = doc.getElementById("host");
  render(html`<${DevicesSetting} />`, host);
  await settle();
  assert.deepEqual(asked, [], "nothing is asked for before Settings is open");
  doc.getElementById("open-settings").fire("click");
  await settle();
  const rows = () => host.all(node => node.localName === "li");
  const buttons = row => row.all(node => node.localName === "button");
  return {
    doc, host, asked, rows, buttons,
    press: async (row, words) => {
      const button = buttons(row).find(node => node.textContent === words);
      assert.ok(button, `no button "${words}"`);
      button.focus();
      for (const callback of button.listeners.click) callback.call(button, { type: "click", target: button, detail: 1 });
      await settle();
    },
    end: async () => {
      render(null, host);
      await settle();
    },
  };
}

test("each role sees its own devices, and only an owner asks for those of the others", async () => {
  for (const [role, options, count, people] of [
    ["viewer", {}, 2, []],
    ["operator", {}, 2, []],
    ["owner", {}, 5, ["<b>Moss</b>", "Scout"]],
    ["owner", { list: null }, 2, []],
    ["owner", { devices: [] }, 1, []],
    ["viewer", { devices: null }, 1, []],
  ]) {
    const page = await start(role, options);
    const name = `${role} ${JSON.stringify(Object.keys(options))}`;
    assert.equal(page.rows().length, count, name);
    assert.deepEqual(page.host.all(node => node.localName === "h4").map(node => node.textContent), people, name);
    assert.deepEqual(page.asked, role === "owner" && options.devices !== undefined ? [] : role === "owner" ? [["/api/accounts"]] : [], name);
    if (count > 1) {
      const [here, old] = page.rows();
      assert.match(here.textContent, /You are here.*Signed in now/);
      assert.deepEqual(page.buttons(here).map(node => node.textContent), ["Sign out"]);
      assert.deepEqual(page.buttons(old).map(node => node.textContent), ["Sign out"]);
      assert.doesNotMatch(old.textContent, /You are here|this device|\d:\d/i);
    } else {
      assert.match(page.rows()[0].textContent, /You are here/);
      assert.deepEqual(page.buttons(page.rows()[0]).map(node => node.textContent), ["Sign out"]);
    }
    if (options.list === null) assert.match(page.host.textContent, /Could not load/);
    await page.end();
  }
});

test("an owner can sign out another person's grouped sessions without changing their passkey", async () => {
  const other = { account: "moss", kind: "computer", passkey: "p2" };
  const list = { ...everybody, devices: [device("one", { ...other, name: "Mac" }),
    device("two", { ...other, name: "Windows PC" }), device("three", { ...other, kind: "phone" })] };
  const page = await start("owner", { list, more: { mode: "passkey" } });
  const row = page.rows()[2];
  assert.match(row.textContent, /Signed in 2 times/);
  assert.deepEqual(page.buttons(row).map(button => button.textContent), ["Sign out"]);
  await page.press(row, "Sign out");
  await page.press(row, "Sign out");
  assert.deepEqual(page.asked.slice(1), [["/api/devices/revoke", { device: "one" }], ["/api/devices/revoke", { device: "two" }]]);
  assert.equal(page.rows().length, 3);
  await page.end();
});

test("the last use is a day, and today has its word", async () => {
  const now = new Date();
  const today = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map(part => String(part).padStart(2, "0")).join("-");
  const words = (options, date, timeZone) => new Intl.DateTimeFormat(undefined, { ...options, timeZone }).format(date);
  const full = { day: "numeric", month: "long", year: "numeric" };
  const page = await start("viewer", { devices: [device("now", { last_used_day: today }), device("old", { issued: seconds(2020, 12, 3), last_used_day: "2020-12-20" }),
    device("bare", { issued: null, last_used_day: null })] });
  const [first, second, third] = page.rows().map(row => row.textContent);
  assert.match(first, /Signed in, used today/);
  assert.ok(second.includes(words(full, new Date(2020, 11, 3))), second);
  assert.ok(second.includes(words(full, new Date(Date.UTC(2020, 11, 20)), "UTC")), second);
  assert.doesNotMatch(third, /used|Invalid|1970/);
  await page.end();
});

test("how passkeys and sign-ins combine into one box per device", async () => {
  const cases = [
    [
      "same-kind merge, signed-out passkey, and colors by kind",
      [
        device("d1", { name: "Mac", kind: "computer", passkey: "p1", this_device: true }),
        device("d2", { name: "iPhone", kind: "phone", passkey: "p2", last_used_day: "2020-12-12" }),
      ],
      [
        passkey("p1", "Office PC", { kind: "computer", this: true }),
        passkey("p2", "My phone", { kind: "phone" }),
        passkey("p3", "My tablet", { kind: "tablet", last_used_day: "2020-12-12" }),
      ],
      [
        { color: "blue", kind: "computer", buttons: ["Rename", "Sign out"], text: /Office PC.*You are here.*Signed in now/ },
        { color: "violet", kind: "phone", buttons: ["Rename", "Sign out", "Remove"], text: /My phone.*Signed in, used / },
        { color: null, kind: "tablet", buttons: ["Rename", "Remove"], text: /My tablet.*Signed out\. Its passkey still works\. Last used / },
      ],
    ],
    [
      "cross-kind synced sign-in gets its own box, and Remove on the passkey names it",
      [device("d1", { name: "Windows PC", kind: "computer", passkey: "p1", this_device: true })],
      [passkey("p1", "My phone", { kind: "phone", syncs: true, this: true }), passkey("p2", "Laptop", { kind: "computer" })],
      [
        { color: "blue", kind: "computer", buttons: ["Sign out"], text: /Windows PC.*You are here.*Signed in now.*Signs in with the passkey of My phone/ },
        { color: null, kind: "phone", buttons: ["Rename", "Remove"], text: /My phone.*Signed out\. Its passkey still works\./ },
        { color: null, kind: "computer", buttons: ["Rename", "Remove"], text: /Laptop.*Signed out\. Its passkey still works\./ },
      ],
      { at: 1, words: /Remove My phone\?.*Windows PC \(You are here\)/ },
    ],
    [
      "old entries without name or kind keep fallback names and plain tiles",
      [device("d-here", { this_device: true }), device("d-old", { issued: seconds(2020, 12, 27), last_used_day: "2020-12-27" })],
      [passkey("p-old", "")],
      [
        { color: "slate", kind: "unknown", buttons: ["Sign out"], text: /You are here.*Signed in now/ },
        { color: "slate", kind: "unknown", buttons: ["Sign out"], text: /Signed in on .*27.*2020/ },
        { color: null, kind: "unknown", buttons: ["Rename"], text: /Passkey.*Signed out\. Its passkey still works\./ },
      ],
    ],
    [
      "a sign-in that the answer names no passkey for stands in the passkey the tab marks as this",
      [device("d-here", { name: "Windows PC", kind: "computer", this_device: true })],
      [passkey("p1", "Office PC", { kind: "computer", this: true })],
      [
        { color: "blue", kind: "computer", buttons: ["Rename", "Sign out"], text: /Office PC.*You are here.*Signed in now/ },
      ],
    ],
    [
      "a sign-in of an older version stands in the box of its passkey, and says Signed in",
      [device("d-old", { passkey: "p-old", last_used_day: "2020-12-27" })],
      [passkey("p-old", "Office PC", { last_used_day: "2020-12-11" })],
      [
        { color: "slate", kind: "unknown", buttons: ["Rename", "Sign out"], text: /Office PC.*Signed in, used / },
      ],
    ],
    [
      "a sign-in of a known kind with an older passkey stands in one box, which takes that kind",
      [device("d-new", { name: "Windows PC", kind: "computer", passkey: "p-old" })],
      [passkey("p-old", "Office PC")],
      [
        { color: "blue", kind: "computer", buttons: ["Rename", "Sign out"], text: /Office PC.*Signed in/ },
      ],
    ],
    [
      "a sign-in of no known kind stands in the box of a passkey of a known kind",
      [device("d-old", { passkey: "p-new" })],
      [passkey("p-new", "Office PC", { kind: "computer" })],
      [
        { color: "blue", kind: "computer", buttons: ["Rename", "Sign out"], text: /Office PC.*Signed in/ },
      ],
    ],
    [
      "an older passkey with sign-ins of two known kinds gives each kind its own box, and keeps one of its own",
      [device("d-one", { name: "Mac", kind: "computer", passkey: "p-old" }),
       device("d-two", { name: "iPhone", kind: "phone", passkey: "p-old" })],
      [passkey("p-old", "Office PC")],
      // The box of the passkey holds no sign-in then, and stands last: it is signed out.
      [
        { color: "blue", kind: "computer", buttons: ["Sign out"], text: /Mac.*Signed in.*Signs in with the passkey of Office PC/ },
        { color: "violet", kind: "phone", buttons: ["Sign out"], text: /iPhone.*Signed in.*Signs in with the passkey of Office PC/ },
        { color: null, kind: "unknown", buttons: ["Rename"], text: /Office PC.*Signed out\. Its passkey still works\./ },
      ],
    ],
    [
      "an older passkey holds a sign-in of no kind, and a sign-in of one known kind gets its own box",
      [device("d-old", { passkey: "p-old" }),
       device("d-pc", { name: "Windows PC", kind: "computer", passkey: "p-old", this_device: true })],
      [passkey("p-old", "Office PC")],
      [
        { color: "blue", kind: "computer", buttons: ["Sign out"], text: /Windows PC.*You are here.*Signed in now.*Signs in with the passkey of Office PC/ },
        { color: "slate", kind: "unknown", buttons: ["Rename", "Sign out"], text: /Office PC.*Signed in/ },
      ],
    ],
    [
      "an older passkey whose sign-ins are all of one known kind keeps one box, which takes that kind",
      [device("d-mac", { name: "Mac", kind: "computer", passkey: "p-old" }),
       device("d-pc", { name: "Windows PC", kind: "computer", passkey: "p-old", this_device: true })],
      [passkey("p-old", "Office PC")],
      [
        { color: "blue", kind: "computer", buttons: ["Rename", "Sign out"], text: /Office PC.*You are here.*Signed in now.*Signed in 2 times/ },
      ],
    ],
    [
      "the sign-in in use that names no passkey counts for the passkey that stands in for it",
      [device("d-here", { name: "Windows PC", kind: "computer", this_device: true }),
       device("d-old", { passkey: "p-old" })],
      [passkey("p-old", "Office PC", { this: true })],
      [
        { color: "blue", kind: "computer", buttons: ["Sign out"], text: /Windows PC.*You are here.*Signed in now.*Signs in with the passkey of Office PC/ },
        { color: "slate", kind: "unknown", buttons: ["Rename", "Sign out"], text: /Office PC.*Signed in/ },
      ],
    ],
    [
      "two sign-ins of one known kind under a passkey of another kind are one box, named after the device in use",
      [device("d-mac", { name: "Mac", kind: "computer", passkey: "p1" }),
       device("d-here", { name: "Windows PC", kind: "computer", passkey: "p1", this_device: true })],
      [passkey("p1", "Office PC", { kind: "phone" }), passkey("p2", "Laptop", { kind: "computer" })],
      // The box in use comes first, and the two passkeys that hold no sign-in of their own follow it.
      [
        { color: "blue", kind: "computer", buttons: ["Sign out"], text: /Windows PC.*You are here.*Signed in now.*Signed in 2 times.*Signs in with the passkey of Office PC/ },
        { color: null, kind: "phone", buttons: ["Rename", "Remove"], text: /Office PC.*Signed out\. Its passkey still works\./ },
        { color: null, kind: "computer", buttons: ["Rename", "Remove"], text: /Laptop.*Signed out\. Its passkey still works\./ },
      ],
      { at: 1, words: /Remove Office PC\?.*This also signs out Windows PC \(You are here\)\./, absent: /Laptop/ },
    ],
    [
      "Remove on a passkey names every other box that it signs out, and not the sign-ins in its own box",
      [device("d-pc", { name: "Windows PC", kind: "computer", passkey: "p1" }),
       device("d-phone", { name: "iPhone", kind: "phone", passkey: "p1" }),
       device("d-tab", { name: "iPad", kind: "tablet", passkey: "p1" }),
       device("d-old", { passkey: "p1" })],
      [passkey("p1", "Office PC", { kind: "computer" }), passkey("p2", "Laptop")],
      [
        { color: "blue", kind: "computer", buttons: ["Rename", "Sign out", "Remove"], text: /Office PC.*Signed in 2 times/ },
        { color: "violet", kind: "phone", buttons: ["Sign out"], text: /iPhone.*Signed in.*Signs in with the passkey of Office PC/ },
        { color: "teal", kind: "tablet", buttons: ["Sign out"], text: /iPad.*Signed in.*Signs in with the passkey of Office PC/ },
        { color: null, kind: "unknown", buttons: ["Rename", "Remove"], text: /Laptop.*Signed out\. Its passkey still works\./ },
      ],
      // Removing the passkey ends every sign-in that holds it: both boxes of another kind are named, the sign-ins
      // inside the box of the passkey are covered by its own words, and no other passkey is named.
      { at: 0, words: /Remove Office PC\?.*This also signs out iPhone and iPad\./, absent: /Laptop/ },
    ],
  ];

  for (const [name, devices, passkeys, expected, named] of cases) {
    const page = await start("viewer", { devices, more: { mode: "passkey", passkeys } });
    const list = page.rows();
    assert.equal(list.length, expected.length, name);
    for (const [index, want] of expected.entries()) {
      const row = list[index];
      const tile = row.all(node => node.getAttribute("class") === "tile")[0];
      assert.equal(row.getAttribute("data-color"), want.color, `${name} [${index}] color`);
      assert.equal(tile.getAttribute("data-kind"), want.kind, `${name} [${index}] kind`);
      assert.deepEqual(page.buttons(row).map(node => node.textContent), want.buttons, `${name} [${index}] buttons`);
      assert.match(row.textContent, want.text, `${name} [${index}] text`);
      assert.doesNotMatch(row.textContent, /this device/i, `${name} [${index}] no stray this device`);
    }
    if (named) {
      await page.press(list[named.at], "Remove");
      assert.match(list[named.at].textContent, named.words, name);
      if (named.absent) assert.doesNotMatch(list[named.at].textContent, named.absent, name);
    }
    await page.end();
  }
});

test("the box of the only passkey says how to remove it, as a line of the box", async () => {
  const words = "Last passkey. Remove with parlor-room key command";
  // One passkey only, and the device in use of another kind: the box of the passkey holds the other sign-in, has no
  // Remove, and names the command under its state.
  const page = await start("viewer", {
    devices: [device("d-here", { name: "Windows PC", kind: "computer", passkey: "p1", this_device: true }),
      device("d-old", { passkey: "p1" })],
    more: { mode: "passkey", passkeys: [passkey("p1", "Office PC", { kind: "phone" })] },
  });
  const [via, box] = page.rows();
  assert.match(via.textContent, /Windows PC.*You are here.*Signs in with the passkey of Office PC/);
  assert.deepEqual(page.buttons(box).map(node => node.textContent), ["Rename", "Sign out"], "the only passkey has no Remove");
  assert.deepEqual(box.all(node => node.getAttribute("class") === "st-via").map(node => node.textContent), [words]);
  // The line stands inside the body of the box, after its state, and not beside the buttons.
  const body = box.all(node => node.getAttribute("class") === "dv-body")[0];
  const act = box.all(node => node.getAttribute("class") === "act")[0];
  assert.equal(body.all(node => node.getAttribute("class") === "st-via").length, 1, "the line is in the body of the box");
  assert.match(body.textContent, /Signed in/, "the state stands above the line");
  assert.ok(!act.textContent.includes("parlor-room"), "the words are not beside the buttons");
  await page.end();

  // The box in use is not a box of the only passkey: no such line stands there.
  const here = await start("viewer", {
    devices: [device("d-here", { name: "Windows PC", kind: "computer", this_device: true })],
    more: { mode: "passkey", passkeys: [passkey("p1", "Office PC", { this: true })] },
  });
  assert.ok(!here.rows()[0].textContent.includes("parlor-room"), "the box in use has no such line");
  await here.end();
});

test("two sign-ins of the same kind with one passkey sign out both, except the one in use", async () => {
  // Neither in use: Sign out revokes both, box turns signed out and focus moves to Remove.
  const both = await start("viewer", {
    devices: [
      device("d-here", { name: "iPhone", kind: "phone", passkey: "p-phone", this_device: true }),
      device("d-pc-1", { name: "Windows PC", kind: "computer", passkey: "p-pc" }),
      device("d-pc-2", { name: "Windows PC", kind: "computer", passkey: "p-pc" }),
    ],
    answers: [200, 200],
    more: {
      mode: "passkey",
      passkeys: [
        passkey("p-phone", "My phone", { kind: "phone", this: true }),
        passkey("p-pc", "Office PC", { kind: "computer" }),
      ],
    },
  });
  const pc = () => both.rows()[1];
  assert.match(pc().textContent, /Signed in 2 times/);
  await both.press(pc(), "Sign out");
  await both.press(pc(), "Sign out");
  assert.deepEqual(
    both.asked.filter(([url]) => url === "/api/devices/revoke"),
    [["/api/devices/revoke", { device: "d-pc-1" }], ["/api/devices/revoke", { device: "d-pc-2" }]],
  );
  assert.match(pc().textContent, /Signed out\. Its passkey still works\./);
  assert.equal(both.doc.activeElement.textContent, "Remove");
  await both.end();

  const cross = await start("viewer", {
    devices: [device("here", { this_device: true }),
      device("one", { name: "Mac", kind: "computer", passkey: "phone" }),
      device("two", { name: "Windows PC", kind: "computer", passkey: "phone" })],
    more: { mode: "passkey", passkeys: [passkey("phone", "My phone", { kind: "phone" })] },
  });
  const shared = cross.rows().find(row => /Signed in 2 times/.test(row.textContent));
  assert.ok(shared);
  await cross.press(shared, "Sign out");
  await cross.press(shared, "Sign out");
  assert.deepEqual(cross.asked.filter(([url]) => url === "/api/devices/revoke"),
    [["/api/devices/revoke", { device: "one" }], ["/api/devices/revoke", { device: "two" }]]);
  await cross.end();

  // The second of the two fails: the box keeps its question and says why, and nothing says that the device is signed out.
  const partly = await start("viewer", {
    devices: [device("here", { this_device: true }),
      device("one", { name: "Mac", kind: "computer", passkey: "phone" }),
      device("two", { name: "Windows PC", kind: "computer", passkey: "phone" })],
    answers: [200, 503],
    more: { mode: "passkey", passkeys: [passkey("phone", "My phone", { kind: "phone" })] },
  });
  const rest = () => partly.rows().find(row => /Signs in with the passkey of My phone/.test(row.textContent));
  await partly.press(rest(), "Sign out");
  await partly.press(rest(), "Sign out");
  assert.match(rest().textContent, /Could not sign out the device/);
  assert.deepEqual(partly.buttons(rest()).map(node => node.textContent), ["Cancel", "Sign out"]);
  assert.doesNotMatch(partly.host.textContent, /The device is signed out\./);
  await partly.press(rest(), "Sign out");
  assert.equal(rest(), undefined);
  assert.deepEqual(partly.asked.filter(([url]) => url === "/api/devices/revoke").map(([, body]) => body.device), ["one", "two", "two"]);
  assert.match(partly.host.textContent, /The device is signed out\./);
  await partly.end();

  // One in use, one other: Sign out revokes only the other one and keeps this browser signed in.
  const withHere = await start("viewer", {
    devices: [
      device("d-here", { name: "Windows PC", kind: "computer", passkey: "p-pc", this_device: true }),
      device("d-other", { name: "Windows PC", kind: "computer", passkey: "p-pc" }),
    ],
    answers: [200],
    more: { mode: "passkey", passkeys: [passkey("p-pc", "Office PC", { kind: "computer", this: true })] },
  });
  const hereBox = () => withHere.rows()[0];
  assert.match(hereBox().textContent, /You are here.*Signed in 2 times/);
  await withHere.press(hereBox(), "Sign out");
  await withHere.press(hereBox(), "Sign out");
  assert.deepEqual(
    withHere.asked.filter(([url]) => url === "/api/devices/revoke"),
    [["/api/devices/revoke", { device: "d-other" }]],
  );
  assert.doesNotMatch(hereBox().textContent, /2 times/);
  assert.match(hereBox().textContent, /Signed in now/);
  assert.equal(withHere.doc.activeElement.textContent, "Sign out");
  await withHere.end();
});

test("a sign-out asks once, and the row goes only after the answer", async () => {
  let answer;
  const page = await start("viewer", { answers: [undefined, 503, 403, new Promise(resolve => { answer = resolve; })] });
  const old = () => page.rows()[1];
  await page.press(old(), "Sign out");
  assert.equal(page.doc.activeElement.textContent, "Cancel");
  await page.press(old(), "Cancel");
  assert.equal(page.doc.activeElement, page.buttons(old())[0], "the focus is on the button that asked");
  assert.deepEqual(page.asked, []);

  await page.press(old(), "Sign out");
  const said = new Set();
  for (let turn = 0; turn < 3; turn += 1) {
    await page.press(old(), "Sign out");
    assert.equal(page.rows().length, 2, "a failure keeps the row");
    said.add(old().all(node => node.getAttribute("role") === "status")[0].textContent);
  }
  assert.doesNotMatch(old().textContent, /this device/i);
  assert.equal(said.size, 3, "each kind of failure has its own reason");
  assert.ok(!said.has(""));

  await page.press(old(), "Sign out");
  await page.press(old(), "Sign out");
  assert.equal(page.rows().length, 2, "no answer yet");
  assert.deepEqual(page.asked, Array(4).fill(["/api/devices/revoke", { device: "own-old" }]), "a second press sends nothing");
  answer(200);
  await settle();
  assert.equal(page.rows().length, 1);
  assert.equal(page.doc.activeElement, page.buttons(page.rows()[0])[0], "focus moves to the remaining box");
  await page.end();

  // With no box left at all, the heading takes the focus.
  const last = await start("viewer", { devices: [device("only-old")], answers: [200] });
  await last.press(last.rows()[0], "Sign out");
  await last.press(last.rows()[0], "Sign out");
  assert.equal(last.rows().length, 0);
  assert.equal(last.doc.activeElement.localName, "h3", "with no box left the heading has the focus");
  await last.end();
});

test("after a row goes the focus is on its neighbor, or where the person went", async () => {
  let answer;
  const page = await start("owner", { answers: [404, 200, new Promise(resolve => { answer = resolve; })] });
  const row = place => page.rows()[place];
  const signOut = async place => {
    await page.press(row(place), "Sign out");
    await page.press(row(place), "Sign out");
  };
  // The rows: own-here, own-old, moss-one, moss-two, scout-one.
  await signOut(1);
  assert.equal(page.rows().length, 4, "404 is gone already");
  assert.equal(page.doc.activeElement, page.buttons(row(1))[0], "the next row, of another person");
  await signOut(3);
  assert.equal(page.rows().length, 3);
  assert.equal(page.doc.activeElement, page.buttons(row(2))[0], "the row before, when it was the last one");
  assert.deepEqual(page.host.all(node => node.localName === "h4").map(node => node.textContent), ["<b>Moss</b>"]);
  await signOut(2);
  const elsewhere = page.doc.getElementById("elsewhere");
  elsewhere.focus();
  answer(200);
  await settle();
  assert.equal(page.rows().length, 2);
  assert.equal(page.doc.activeElement, elsewhere);
  // The list of the server still has the rows when it is asked again, as an answer from before would.
  page.doc.getElementById("open-settings").fire("click");
  await settle();
  assert.equal(page.rows().length, 2, "an old answer brings no row back");
  await page.end();
});

test("the link for a new device has a code to scan above it, on narrow and wide pages, and goes with it", async () => {
  const { qrCells } = await load("access/qr.js");
  try {
    for (const [name, wide, length, coded] of [
      ["narrow link", false, 43, true],
      ["wide link", true, 43, true],
      ["too long for a code", false, 300, false],
    ]) {
      globalThis.window = { matchMedia: () => ({ matches: wide }) };
      const text = ["https://parlor.example/", "#passkey=", "a".repeat(length)].join("");
      const page = await start("viewer", { more: { mode: "passkey", passkeys: [] }, link: { link: text, seconds: 0.05 } });
      const scope = () => (wide ? page.host.all(node => node.localName === "dialog")[0] : page.host);
      const drawn = () => (scope()?.all(node => node.getAttribute("class") === "device-scan" || node.localName === "code") ?? []);
      await page.press(page.host, "Add a device");
      assert.deepEqual(drawn().map(node => node.localName), coded ? ["svg", "code"] : ["code"], name);
      assert.equal(drawn().at(-1).textContent, text, name);
      if (coded) {
        const cells = qrCells(text);
        const [svg] = drawn();
        const places = [...svg.all(node => node.localName === "path")[0].getAttribute("d").matchAll(/M(\d+) (\d+)/g)];
        assert.deepEqual(places.map(([, x, y]) => [Number(x), Number(y)]),
          cells.flatMap((row, y) => row.flatMap((cell, x) => (cell ? [[x + 4, y + 4]] : []))), "each dark cell, four from the edge");
        assert.equal(svg.getAttribute("viewBox"), `0 0 ${cells.length + 8} ${cells.length + 8}`);
        assert.equal(svg.getAttribute("role"), "img");
        assert.ok(svg.getAttribute("aria-label"));
      }
      await new Promise(resolve => setTimeout(resolve, 120));
      await settle();
      assert.deepEqual(drawn(), [], `${name}: its time is over`);
      await page.end();
    }
  } finally {
    delete globalThis.window;
  }
});

test("at 360 px and 1280 px the colored boxes fit, buttons have room, and contrast holds in light and dark", { skip: !chromium && "Playwright is not installed" }, async () => {
  const origin = "http://localhost";
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const mine = {
      ...person("owner", [
        device("own-here", { name: "Linux computer", kind: "computer", passkey: "p1", this: true, this_device: true }),
        device("own-phone", { name: "iPhone", kind: "phone", passkey: "p2", last_used_day: "2025-12-20" }),
      ]),
      mode: "passkey",
      passkeys: [
        passkey("p1", "Office PC", { kind: "computer", this: true }),
        passkey("p2", "My phone", { kind: "phone" }),
        passkey("p3", "My tablet", { kind: "tablet", last_used_day: "2025-12-12" }),
      ],
    };
    const list = { ...everybody, accounts: everybody.accounts.map(account => ({ ...account, label: account.label.repeat(4) })) };

    for (const [width, colorScheme] of [[360, "dark"], [360, "light"], [1280, "dark"], [1280, "light"]]) {
      const phone = width < 705;
      const context = await browser.newContext({ viewport: { width, height: 740 }, colorScheme, isMobile: phone, hasTouch: phone });
      const page = await context.newPage();
      await page.addInitScript(() => { window.EventSource = class extends EventTarget { close() {} }; });
      await page.route(`${origin}/**`, route => {
        const { pathname } = new URL(route.request().url());
        if (pathname === "/api/me") return route.fulfill({ json: mine });
        if (pathname === "/api/accounts") return route.fulfill({ json: list });
        if (pathname === "/api/devices/revoke") return route.fulfill({ json: { ok: true } });
        if (pathname === "/api/sessions") {
          return route.fulfill({ json: { site: { name: "Example site" }, sessions: [{ id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }] } });
        }
        if (pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: { error: "none" } });
        return serveApp(route, pathname);
      });
      await page.goto(`${origin}/`);
      await page.waitForFunction(() => document.documentElement.dataset.look && document.getElementById("settings-dialog"));
      await page.locator("#open-menu").click();
      await page.locator("#open-settings").click();
      const dialog = page.locator("#settings-dialog");
      if (!phone) await dialog.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "Devices" }).click();
      const boxes = dialog.locator(".dv");
      await boxes.nth(5).waitFor();
      assert.equal(await dialog.getByRole("heading", { name: "This device" }).count(), 0, "no This device section");
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), `${width} ${colorScheme}: no horizontal scroll`);

      const here = boxes.first();
      const logout = here.getByRole("button", { name: "Sign out", exact: true });
      await logout.click();
      const cancel = here.getByRole("button", { name: "Cancel" });
      assert.ok(await cancel.evaluate(node => node === document.activeElement));
      if (phone) await cancel.click();
      else await page.keyboard.press("Escape");
      await cancel.waitFor({ state: "detached" });
      assert.ok(await logout.evaluate(node => node === document.activeElement));

      // At phone width, action buttons sit under the text side by side at >= 44px high.
      if (phone) {
        const phoneBox = boxes.nth(1);
        const [body, signOut, remove] = await Promise.all([
          phoneBox.locator(".dv-body").boundingBox(),
          phoneBox.getByRole("button", { name: "Sign out" }).boundingBox(),
          phoneBox.getByRole("button", { name: "Remove" }).boundingBox(),
        ]);
        assert.ok(signOut.y >= body.y + body.height - 1, "buttons sit under text on phone");
        assert.ok(Math.abs(signOut.y - remove.y) < 2, "buttons stand side by side");
        assert.ok(signOut.height >= 44 && remove.height >= 44, "at least 2.75rem high");
      }

      // Check real rendered contrast (>= 4.5:1) on box text, pills, and buttons in both schemes.
      const ratios = await dialog.evaluate(() => {
        const parse = value => {
          const nums = value.match(/\d+(\.\d+)?/g).map(Number);
          if (value.startsWith("color(srgb")) return [nums[0] * 255, nums[1] * 255, nums[2] * 255, nums[3] ?? 1];
          return [nums[0], nums[1], nums[2], nums[3] ?? 1];
        };
        const over = (fg, bg) => {
          const a = fg[3] ?? 1;
          return [0, 1, 2].map(i => fg[i] * a + bg[i] * (1 - a));
        };
        const lum = rgb => rgb.slice(0, 3).map(v => {
          const c = v / 255;
          return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
        }).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
        const ratio = (a, b) => {
          const [low, high] = [lum(a), lum(b)].sort((x, y) => x - y);
          return (high + 0.05) / (low + 0.05);
        };
        const panel = parse(getComputedStyle(document.getElementById("settings-dialog")).backgroundColor);
        const out = [];
        const addBtn = document.querySelector("#settings-dialog .dv-top > .device-add > button:first-child");
        if (addBtn) {
          const style = getComputedStyle(addBtn);
          const rawBg = parse(style.backgroundColor);
          const bg = (rawBg[3] ?? 1) < 1 ? over(rawBg, panel) : rawBg;
          const fg = over(parse(style.color), bg);
          out.push([addBtn.textContent.trim(), ratio(fg, bg)]);
        }
        for (const box of document.querySelectorAll("#settings-dialog .dv")) {
          const boxBg = over(parse(getComputedStyle(box).backgroundColor), panel);
          for (const node of box.querySelectorAll(".nm, .st, .pill, button")) {
            const style = getComputedStyle(node);
            const rawBg = parse(style.backgroundColor);
            const bg = (rawBg[3] ?? 1) < 1 ? over(rawBg, boxBg) : rawBg;
            const fg = over(parse(style.color), bg);
            out.push([node.textContent.trim().slice(0, 20), ratio(fg, bg)]);
          }
        }
        return out;
      });
      for (const [label, value] of ratios) {
        assert.ok(value >= 4.5, `${width} ${colorScheme} "${label}": contrast ${value.toFixed(2)} < 4.5`);
      }

      // "Add a device" keeps its accent ground and readable text on hover and while pressed in both schemes.
      if (!phone) {
        const add = dialog.getByRole("button", { name: "Add a device" });
        const addColors = () => add.evaluate(node => {
          const parse = value => {
            const nums = value.match(/\d+(\.\d+)?/g).map(Number);
            if (value.startsWith("color(srgb")) return [nums[0] * 255, nums[1] * 255, nums[2] * 255, nums[3] ?? 1];
            return [nums[0], nums[1], nums[2], nums[3] ?? 1];
          };
          const over = (fg, bg) => {
            const a = fg[3] ?? 1;
            return [0, 1, 2].map(i => fg[i] * a + bg[i] * (1 - a));
          };
          const lum = rgb => rgb.slice(0, 3).map(v => {
            const c = v / 255;
            return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
          }).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
          const ratio = (a, b) => {
            const [low, high] = [lum(a), lum(b)].sort((x, y) => x - y);
            return (high + 0.05) / (low + 0.05);
          };
          const panel = parse(getComputedStyle(document.getElementById("settings-dialog")).backgroundColor);
          const style = getComputedStyle(node);
          const rawBg = parse(style.backgroundColor);
          const bg = (rawBg[3] ?? 1) < 1 ? over(rawBg, panel) : rawBg;
          const fg = over(parse(style.color), bg);
          return { bg: style.backgroundColor, color: style.color, filter: style.filter, contrast: ratio(fg, bg) };
        });
        const rest = await addColors();
        await add.hover();
        const hovered = await addColors();
        assert.equal(hovered.bg, rest.bg, `${width} ${colorScheme}: hover ground`);
        assert.equal(hovered.color, rest.color, `${width} ${colorScheme}: hover text`);
        assert.notEqual(hovered.filter, "none", `${width} ${colorScheme}: hover brightness`);
        assert.ok(hovered.contrast >= 4.5, `${width} ${colorScheme}: hover contrast ${hovered.contrast.toFixed(2)} < 4.5`);

        const [btnBox, titleBox] = await Promise.all([add.boundingBox(), dialog.locator("#devices-title").boundingBox()]);
        await page.mouse.move(btnBox.x + btnBox.width / 2, btnBox.y + btnBox.height / 2);
        await page.mouse.down();
        const pressed = await addColors();
        await page.mouse.move(titleBox.x + titleBox.width / 2, titleBox.y + titleBox.height / 2);
        await page.mouse.up();
        assert.equal(pressed.bg, rest.bg, `${width} ${colorScheme}: active ground`);
        assert.equal(pressed.color, rest.color, `${width} ${colorScheme}: active text`);
        assert.notEqual(pressed.filter, "none", `${width} ${colorScheme}: active brightness`);
        assert.ok(pressed.contrast >= 4.5, `${width} ${colorScheme}: active contrast ${pressed.contrast.toFixed(2)} < 4.5`);
      }

      // Sign out the second device (passkey-backed): turns signed out, keeping its box and moving focus to Remove.
      if (width === 360 && colorScheme === "dark") {
        await boxes.nth(1).getByRole("button", { name: "Sign out" }).tap();
        await boxes.nth(1).getByRole("button", { name: "Sign out" }).tap();
        await boxes.nth(1).getByText(/Signed out\. Its passkey still works/).waitFor();
        assert.ok(await boxes.nth(1).getByRole("button", { name: "Remove" }).evaluate(node => node === document.activeElement));
      }
      await context.close();
    }
  } finally {
    await browser.close();
  }
});
