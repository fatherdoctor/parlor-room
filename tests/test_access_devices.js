// Settings, "Devices": one colored box per device, how passkeys and sign-ins combine, and the code to scan above
// the link of a new device. Signing out and where the focus goes after it, and the phone + desktop browser checks,
// are in tests/test_access_devices_more.js, so that each of the two files stays at most 600 working lines. Each
// file runs only its own checks: 11 here and 4 there. Nothing below needs a browser. All people and devices are
// invented. A check of a day gives the page a clock of its own with `today`, so that its days do not depend on the day
// of the machine. The check of the words of a day reads the day of the machine, and gives none.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { css, web } = require("./web_source.js");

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

// A clock of its own for a check of a day: `at` stands in place of the clock of the machine while the page is drawn,
// and the clock of the machine comes back when the page ends. The clock of the machine is kept here, so that a check
// that ends early leaves no other clock in its place.
const MACHINE = Date;

function giveClock(at) {
  // One instant for the whole check, so that `new Date()` and `Date.now()` say the same day.
  const time = at.valueOf();
  globalThis.Date = class extends MACHINE {
    constructor(...parts) { super(...(parts.length ? parts : [time])); }
    static now() { return time; }
  };
  return () => { globalThis.Date = MACHINE; };
}

// The section in a document of its own, after the person opened Settings. `answers` holds the status of each sign-out.
// `more` is added to the person, `link` is the answer to "Add a device", `today` is the clock of the page, and
// `dialog` gives the document a settings dialog of its own, so the part can watch it open and close.
async function start(role, { devices = own(), answers = [], list = everybody, more = {}, link, today, dialog = false } = {}) {
  const doc = fakeDocument(dialog ? [["button", "elsewhere"], ["div", "host"], ["dialog", "settings-dialog"]]
    : [["button", "elsewhere"], ["div", "host"]]);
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
  const back = today === undefined ? null : giveClock(today);
  // From here on anything may fail, and the clock of the machine comes back all the same: a check that ends in a
  // failure must leave no other clock in its place for the next check to read.
  try {
    setMe({ ...person(role, devices), ...more });
    const host = doc.getElementById("host");
    render(html`<${DevicesSetting} />`, host);
    await settle();
    assert.deepEqual(asked, [], "nothing is asked for before Settings is open");
    doc.fire("settings-open");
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
        back?.();
      },
    };
  } catch (error) {
    back?.();
    throw error;
  }
}

// The helpers above are shared with tests/test_access_devices_more.js, which takes them from here. The checks below
// run only when this file is started itself, so that file starts no test of this one.
module.exports = { device, everybody, passkey, person, start };

if (require.main === module) {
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

test("the dot is gray at 30 days and green at 29, and a day of another year shows its year", async () => {
  // The gray of an idle dot is the muted token of both schemes, and the green of a device that is used stays.
  assert.match(css(), /\.dv \.st \.dot\.idle \{ background: var\(--muted\); \}/);
  assert.match(css(), /\.dv \.st \.dot \{[^}]*background: var\(--ok\);/);
  // A day shows its year only when it is not the year of the clock, as dayWords does. Each case gives the clock of the
  // page, then the last day of the other box. The device in use comes first in every case, holds a day of 2023, and is
  // always green. The words of a day are the same ones the page reads, read here in UTC as the page reads them.
  const words = (year, month, number, more = {}) => new Intl.DateTimeFormat(undefined,
    { day: "numeric", month: "long", ...more, timeZone: "UTC" }).format(new Date(Date.UTC(year, month - 1, number, 12)));
  const dot = row => row.all(node => String(node.getAttribute("class") ?? "").split(" ")[0] === "dot")[0];
  const state = row => row.all(node => node.getAttribute("class") === "st")[0].textContent.trim();
  const june = new Date(2026, 5, 15, 12);
  for (const [name, clock, last, mark, text] of [
    ["29 days", june, "2026-05-17", "dot", `used ${words(2026, 5, 17)}`],
    ["30 days", june, "2026-05-16", "dot idle", `used ${words(2026, 5, 16)}`],
    ["a day of another year", june, "2025-11-02", "dot idle", `used ${words(2025, 11, 2, { year: "numeric" })}`],
    // A day of another year that is one day old keeps its green dot: the year and the days are two different things.
    ["another year, one day ago", new Date(2026, 0, 1, 12), "2025-12-31", "dot",
      `used ${words(2025, 12, 31, { year: "numeric" })}`],
    ["today", june, "2026-06-15", "dot", "used today"],
    ["no day at all", june, null, "dot", "Signed in"],
  ]) {
    const page = await start("viewer", {
      today: clock,
      devices: [device("here", { this_device: true, last_used_day: "2023-01-04" }), device("one", { last_used_day: last })],
    });
    try {
      const [inUse, other] = page.rows();
      assert.equal(dot(inUse).getAttribute("class"), "dot", `${name}: the device in use is green`);
      assert.equal(dot(other).getAttribute("class"), mark, name);
      assert.ok(state(other).endsWith(text), `${name}: ${state(other)}`);
    } finally {
      // The clock of the machine comes back even when a case fails, and the next check reads it.
      await page.end();
    }
  }
});

test("the name and its pill are one item of the name line, and Rename is the item after it", async () => {
  // Two rules of the page give Rename its place: the name item takes the room that is left, and Rename keeps its own
  // width. Both reach the drawn nodes only while the name and the pill stand together in one item. A pill of its own
  // would be a third item of the line, and at 320 px the three would not fit, so Rename would drop to a line below.
  assert.match(css(), /\.dv \.nm > \.nm-name \{ flex: 1 1 0; min-inline-size: 0; \}/);
  assert.match(css(), /\.dv \.nm > \.bt\.link \{ flex: none; \}/);
  // The name and the pill stand in one item, so the gap that stood between them comes from this margin.
  assert.match(css(), /\.dv \.nm > \.nm-name > \.pill \{ margin-inline-start: \.55rem; \}/);
  const page = await start("viewer", {
    devices: [device("d-here", { kind: "computer", passkey: "p1", this_device: true })],
    more: { mode: "passkey", passkeys: [passkey("p1", "Windows PC", { kind: "computer", this: true })] },
  });
  const [box] = page.rows();
  const line = box.all(node => node.getAttribute("class") === "nm")[0];
  const items = line.childNodes.filter(node => node.nodeType === 1);
  assert.deepEqual(items.map(node => node.getAttribute("class")), ["nm-name", "bt link"],
    "the line holds the name item and Rename, and nothing between them");
  assert.equal(items[0].textContent, "Windows PCYou are here", "the name and its pill stand in the one item");
  assert.equal(items[1].textContent, "Rename");
  await page.end();
});

test("one line stands above the list, and a box of another device's passkey says where to rename it", async () => {
  const line = "Sign out keeps the passkey. Remove deletes it.";
  const page = await start("viewer", {
    devices: [device("d-here", { name: "Windows PC", kind: "computer", passkey: "p1", this_device: true })],
    more: {
      mode: "passkey",
      passkeys: [passkey("p1", "My phone", { kind: "phone", syncs: true, this: true }), passkey("p2", "Laptop", { kind: "computer" })],
    },
  });
  const boxes = page.rows();
  const lines = page.host.all(node => node.localName === "p" && node.textContent === line);
  assert.equal(lines.length, 1, "one line, and no line more than once");
  const [keeps] = lines;
  assert.equal(keeps.getAttribute("class"), "dialog-note device-keeps", "the line is a note of the section");
  // `.dialog-note` sets only the space above, so the note of the mode ends with the default end margin of a
  // paragraph; this line ends 0.6rem above the list.
  assert.match(css(), /\.device-keeps \{ margin-block: 0 \.6rem; overflow-wrap: anywhere; \}/);
  assert.ok(page.host.childNodes.indexOf(keeps) < page.host.childNodes.findIndex(node => node.getAttribute("role") === "list"),
    "the line stands above the list");
  assert.ok(!boxes.some(box => box.textContent.includes(line)), "and not inside a box");
  // A box that signs in with the passkey of another device has no Rename and no Remove, and says where to do it.
  const [via] = boxes;
  assert.deepEqual(via.all(node => node.getAttribute("class") === "st-via").map(node => node.textContent),
    ["Signs in with the passkey of My phone. Rename or remove it there."]);
  assert.deepEqual(page.buttons(via).map(node => node.textContent), ["Sign out"]);
  await page.end();

  // With no passkey at all there is no Remove and nothing a sign-out keeps, so the line says nothing.
  const linkMode = await start("viewer", {});
  assert.ok(!linkMode.host.textContent.includes(line), "no such line in link mode");
  await linkMode.end();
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
      const [fold] = page.host.all(node => node.getAttribute("class") === "device-fold");
      fold.open = true;
      await page.press(fold, "Add a device");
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

test("the card of a new device stands at the top of the part for an owner in passkey mode, and the fold holds Add a device", async () => {
  for (const [role, shows] of [["owner", true], ["operator", false], ["viewer", false]]) {
    const page = await start(role, { more: { mode: "passkey" } });
    const cards = page.host.all(node => node.getAttribute("class") === "connect-cards");
    assert.equal(cards.length, shows ? 1 : 0, role);
    if (shows) {
      const top = page.host.all(node => node.getAttribute("class") === "dv-top")[0];
      assert.ok(page.host.childNodes.indexOf(cards[0]) < page.host.childNodes.indexOf(top), "the card stands at the top of the part");
    }
    await page.end();
  }
  for (const [more, folds] of [[{ mode: "passkey" }, 1], [{}, 0]]) {
    const page = await start("viewer", { more });
    const details = page.host.all(node => node.localName === "details" && node.getAttribute("class") === "device-fold");
    assert.equal(details.length, folds, JSON.stringify(more));
    if (folds) {
      const [summary] = details[0].childNodes.filter(node => node.localName === "summary");
      assert.equal(summary.textContent, "Or make a one-time link instead");
      // The summary is a control of its own: a phone and a coarse pointer raise it, as people.css does.
      assert.match(css(), /\.device-fold > summary \{ min-block-size: var\(--tap\); padding-block: \.6rem; \}/);
      details[0].open = true;
      assert.equal(details[0].all(node => node.localName === "button" && node.textContent === "Add a device").length, 1);
      const top = page.host.all(node => node.getAttribute("class") === "dv-top")[0];
      assert.ok(page.host.childNodes.indexOf(top) < page.host.childNodes.indexOf(details[0]), "the fold stands below the line");
    } else {
      assert.equal(page.host.all(node => node.localName === "button" && node.textContent === "Add a device").length, 0, "link mode has no button");
    }
    await page.end();
  }
});

test("the waiting list is asked again every 3 seconds while Settings is open on Devices, and the refresh ends when it closes", async () => {
  // The clocks of the page are kept here, so that the check reads the refresh of 3 seconds and no other clock.
  const timers = [];
  const realSet = globalThis.setInterval;
  const realClear = globalThis.clearInterval;
  globalThis.setInterval = (callback, ms) => { timers.push({ callback, ms, cleared: false }); return timers.length; };
  globalThis.clearInterval = timer => { if (timers[timer - 1]) timers[timer - 1].cleared = true; };
  let page;
  try {
    page = await start("owner", { more: { mode: "passkey" }, dialog: true });
    const asked = () => page.asked.filter(([url]) => url === "/api/connect/waiting").length;
    assert.equal(asked(), 1, "the list is asked once when Settings opens");
    const [three] = timers.filter(timer => timer.ms === 3000);
    assert.ok(three, "the refresh stands at 3 seconds");
    assert.equal(three.cleared, false, "it stands while Settings is open");
    three.callback();
    await settle();
    assert.equal(asked(), 2, "the clock of the refresh asks again");
    // Opening again while the refresh stands replaces it, and does not stack a second one on it.
    page.doc.fire("settings-open");
    await settle();
    assert.equal(three.cleared, true, "the first refresh ends when Settings opens again");
    const standing = timers.filter(timer => timer.ms === 3000 && !timer.cleared);
    assert.equal(standing.length, 1, "one refresh stands");
    page.doc.getElementById("settings-dialog").fire("close");
    await settle();
    assert.equal(standing[0].cleared, true, "the refresh ends when Settings closes");
  } finally {
    // The part ends first, while its clocks are still the kept ones, and the clocks of the machine come back all the same.
    await page?.end();
    globalThis.setInterval = realSet;
    globalThis.clearInterval = realClear;
  }
});
}
