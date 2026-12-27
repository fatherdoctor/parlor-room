// Settings, "Devices": who sees which devices, one question before a sign-out, and where the focus goes after it. The
// last test needs Playwright and Chromium (CHROMIUM_PATH for a system browser) and is skipped without them. All people
// and devices are invented.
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
const device = (id, more = {}) => ({ id, issued: seconds(2025, 12, 3), last_used_day: "2025-12-20", ...more });
const own = () => [device("own-old"), device("own-here", { this_device: true })];
const person = (role, devices) => ({ account: "kite", label: "Kite", role, capabilities: ROLES[role], mail: [], devices });
const everybody = {
  accounts: [{ id: "kite", label: "Kite" }, { id: "moss", label: "<b>Moss</b>" }, { id: "scout", label: "Scout" }, { id: "juniper", label: "Juniper" }],
  devices: [...own().map(item => ({ ...item, account: "kite" })), device("moss-one", { account: "moss" }),
    device("moss-two", { account: "moss" }), device("scout-one", { account: "scout" })],
};

// The section in a document of its own, after the person opened Settings. `answers` holds the status of each sign-out.
// `more` is added to the person, and `link` is the answer to "Add a device".
async function start(role, { devices = own(), answers = [], list = everybody, more = {}, link } = {}) {
  const doc = fakeDocument([["button", "open-settings"], ["button", "elsewhere"], ["div", "host"]]);
  doc.createElementNS = (space, tag) => new FakeNode(tag);
  doc.removeEventListener = (type, callback) => { doc.listeners[type] = doc.listeners[type].filter(item => item !== callback); };
  doc.activeElement = doc.body;
  FakeNode.prototype.focus = function focus() { doc.activeElement = this; };
  FakeNode.prototype.contains = function contains(node) {
    for (let at = node; at; at = at.parentNode) if (at === this) return true;
    return false;
  };
  const asked = [];
  Object.assign(globalThis, {
    document: doc, localStorage: memoryStorage(),
    fetch: async (url, options) => {
      asked.push(options.body ? [url, JSON.parse(options.body)] : [url]);
      if (url === "/api/accounts") return { ok: Boolean(list), status: list ? 200 : 503, json: async () => list ?? {} };
      if (url === "/api/devices/link") return { ok: true, status: 200, json: async () => link };
      const status = await answers.shift();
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
    ["owner", { devices: [] }, 0, []],
    ["viewer", { devices: null }, 0, []],
  ]) {
    const page = await start(role, options);
    const name = `${role} ${JSON.stringify(Object.keys(options))}`;
    assert.equal(page.rows().length, count, name);
    assert.deepEqual(page.host.all(node => node.localName === "h4").map(node => node.textContent), people, name);
    assert.deepEqual(page.asked, role === "owner" && count ? [["/api/accounts"]] : [], name);
    if (count) {
      const [here, old] = page.rows();
      assert.match(here.textContent, /This device.*today/);
      assert.equal(page.buttons(here).length, 0, "this device has its button in another place");
      assert.equal(page.buttons(old).length, 1);
      assert.doesNotMatch(old.textContent, /This device|\d:\d/);
    } else {
      assert.equal(page.host.firstChild, null, "the section stays empty");
    }
    if (options.list === null) assert.match(page.host.textContent, /Could not load/);
    await page.end();
  }
});

test("the last use is a day, and today has its word", async () => {
  const now = new Date();
  const today = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map(part => String(part).padStart(2, "0")).join("-");
  const words = (options, date, timeZone) => new Intl.DateTimeFormat(undefined, { ...options, timeZone }).format(date);
  const full = { day: "numeric", month: "long", year: "numeric" };
  const page = await start("viewer", { devices: [device("now", { last_used_day: today }), device("old", { issued: seconds(2020, 12, 3), last_used_day: "2020-12-20" }),
    device("bare", { issued: null, last_used_day: null })] });
  const [first, second, third] = page.rows().map(row => row.textContent);
  assert.match(first, /last used today/);
  assert.ok(second.includes(words(full, new Date(2020, 11, 3))), second);
  assert.ok(second.includes(words(full, new Date(Date.UTC(2020, 11, 20)), "UTC")), second);
  assert.doesNotMatch(third, /last used|Invalid|1970/);
  await page.end();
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
  assert.equal(said.size, 3, "each kind of failure has its own reason");
  assert.ok(!said.has(""));

  await page.press(old(), "Sign out");
  await page.press(old(), "Sign out");
  assert.equal(page.rows().length, 2, "no answer yet");
  assert.deepEqual(page.asked, Array(4).fill(["/api/devices/revoke", { device: "own-old" }]), "a second press sends nothing");
  answer(200);
  await settle();
  assert.equal(page.rows().length, 1);
  assert.equal(page.doc.activeElement.localName, "h3", "with no button left the heading has the focus");
  await page.end();
});

test("after a row goes the focus is on its neighbor, or where the person went", async () => {
  let answer;
  const page = await start("owner", { answers: [404, 200, new Promise(resolve => { answer = resolve; })] });
  const row = place => page.rows()[place];
  const signOut = async place => {
    await page.press(row(place), "Sign out");
    await page.press(row(place), "Sign out");
  };
  // The rows: this device, own-old, moss-one, moss-two, scout-one.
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

test("the link for a new device has a code to scan above it, which goes with it", async () => {
  const { qrCells } = await load("access/qr.js");
  // A narrow page: the link stands in the section and not in a window of its own.
  globalThis.window = { matchMedia: () => ({ matches: false }) };
  try {
    for (const [name, length, coded] of [["a link", 43, true], ["a link too long for a code", 300, false]]) {
      const text = ["https://parlor.example/", "#passkey=", "a".repeat(length)].join("");
      const page = await start("viewer", { more: { mode: "passkey", passkeys: [] }, link: { link: text, seconds: 1 } });
      const drawn = () => page.host.all(node => ["svg", "code"].includes(node.localName));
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
      await new Promise(resolve => setTimeout(resolve, 1200));
      await settle();
      assert.deepEqual(drawn(), [], `${name}: its time is over`);
      await page.end();
    }
  } finally {
    delete globalThis.window;
  }
});

test("at 360 px the section fits and each button has room for a finger", { skip: !chromium && "Playwright is not installed" }, async () => {
  const origin = "http://localhost";
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 640 }, isMobile: true, hasTouch: true });
    await page.addInitScript(() => { window.EventSource = class extends EventTarget { close() {} }; });
    const list = { ...everybody, accounts: everybody.accounts.map(account => ({ ...account, label: account.label.repeat(8) })) };
    const mine = person("owner", own());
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
    await page.evaluate(async value => (await import("/core/me.js")).setMe(value), mine);
    await page.locator("#open-menu").tap();
    await page.locator("#open-settings").tap();
    const rows = page.locator(".device");
    await rows.nth(4).waitFor();
    await rows.nth(1).getByRole("button", { name: "Sign out" }).tap();
    await rows.nth(1).getByRole("button", { name: "Cancel" }).waitFor();
    assert.ok(await page.locator("#settings-dialog").evaluate(node => node.scrollWidth <= node.clientWidth), "nothing scrolls sideways");
    for (const { width, height } of await page.locator(".device button").evaluateAll(all => all.map(node => node.getBoundingClientRect().toJSON()))) {
      assert.ok(width >= 44 && height >= 44, `a finger has ${width} x ${height} px`);
    }
    await rows.nth(1).getByRole("button", { name: "Sign out" }).tap();
    await page.waitForFunction(() => document.querySelectorAll(".device").length === 4);
    assert.ok(await rows.nth(1).getByRole("button").evaluate(node => node === document.activeElement));
  } finally {
    await browser.close();
  }
});
