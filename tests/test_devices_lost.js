// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Settings, "Devices": naming and removing a device, "I lost it: remove, and show what it did", and past lost reports.
// The test plays the server and `navigator.credentials`, and no request leaves it. All people, devices and passkeys
// are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const TOUCH = { status: 401, json: { error: "touch_needed", publicKey: {
  challenge: "Y2hhbGxlbmdl", rpId: "localhost", userVerification: "required", allowCredentials: [],
} } };
const passkey = (id, label, more = {}) => ({ id, label, syncs: false, last_used_day: "2020-12-20", kind: "phone", this: false, ...more });
const HERE = passkey("p1", "Desk", { this: true, syncs: true, kind: "computer" });
const OLD = passkey("p2", "<b>Phone</b>", { syncs: true, kind: "phone" });
const entry = (id, more) => ({ id, account: "moss", label: "Moss", at: 1764763200, removable: true, this: false, ...more });
const ENTRIES = [
  entry("e1", { kind: "passkey", name: "<i>Tablet</i>" }),
  entry("e2", { kind: "account", change: { role: ["viewer", "owner"], mail: ["box"], enabled: true } }),
  entry("e3", { kind: "passkey", name: null, removable: false }),
  entry("e4", { kind: "passkey", name: "Desk", this: true }),
  entry("e5", { kind: "passkey", name: "Slate", removable: false, only: true }),
];
const person = (passkeys, extra = { mode: "passkey" }, devices = [
  { id: "here", issued: 1764763200, last_used_day: "2020-12-20", name: "Linux computer", kind: "computer", passkey: "p1", this: true, this_device: true },
]) => ({
  account: "kite", label: "Kite", role: "viewer", revision: 1, capabilities: ["read"],
  mail: [{ id: "box", label: "Garden" }], passkeys, devices, ...extra,
});

// Opens Settings. `answers` holds, for each path, the answers in turn: an object, or "silent" for none. A request that
// needs a touch gets one first, and each sheet is pressed at once. Without an answer left, the server says 200.
// `held` can hold two promises that an answer about the person waits for after the server has read it: `opening` for
// what is asked after the page has loaded, and `after` for what is asked after a removal.
async function withDevices(run, { passkeys = [HERE, OLD], me = person(passkeys), answers = {}, width = 1280, held = {} } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 740 } });
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget { close() {} };
      window.titles = [];
      const bytes = () => new Uint8Array(4).buffer;
      Object.defineProperty(navigator, "credentials", { value: { get: async () => {
        window.titles.push(document.getElementById("touch-title").textContent);
        const response = { clientDataJSON: bytes(), authenticatorData: bytes(), signature: bytes(), userHandle: null };
        return { id: "a2V5", rawId: bytes(), type: "public-key", response };
      } } });
    });
    const sends = [];
    let phase = "load";
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/me") {
        const json = me;
        const wait = held[phase];
        if (phase === "load") phase = "opening";
        await wait;
        return route.fulfill({ json });
      }
      if (pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [{ id: "quarry", label: "Quarry", kind: "room", form: "group", room_kind: "local" }] } });
      }
      if (pathname.startsWith("/api/passkeys/")) {
        const touched = Boolean(route.request().headers()["parlor-touch"]);
        const path = pathname.split("/").at(-1);
        if (path !== "label" && !touched) return route.fulfill(TOUCH);
        const body = route.request().postDataJSON();
        sends.push([path, body, touched]);
        const given = answers[path]?.shift() ?? { json: { ok: true } };
        if (given === "silent") return route.abort();
        // What the server did shows in the next answer about the person.
        if (!given.status && path === "label") me = { ...me, passkeys: me.passkeys.map(item => (item.id === body.passkey ? { ...item, label: body.label } : item)) };
        if (!given.status && (path === "remove" || path === "lost")) {
          me = { ...me, passkeys: me.passkeys.filter(item => item.id !== body.passkey) };
          phase = "after";
        }
        return route.fulfill(given);
      }
      if (pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: { error: "none" } });
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/`);
    await page.waitForFunction(() => document.body.textContent.includes("Quarry"));
    const dialog = page.locator("#settings-dialog");
    const nav = dialog.getByRole("navigation", { name: "Settings sections" });
    const openSettings = async () => {
      if (!await page.locator("#rail-settings").isVisible()) await page.locator("#open-sessions").click();
      await page.locator("#rail-settings").click();
      if (page.viewportSize().width > 704) await nav.getByRole("button", { name: "Devices" }).click();
      await dialog.locator(".dv").first().waitFor();
    };
    await openSettings();
    const rows = dialog.getByRole("list", { name: "Devices" }).locator(":scope > li");
    await run({
      page, dialog, sends, rows, openSettings,
      // Another device makes a passkey: only the server knows it.
      add: item => { me = { ...me, passkeys: [...me.passkeys, item] }; },
      titles: () => page.evaluate(() => window.titles),
      press: (within, name) => within.getByRole("button", { name, exact: true }).click(),
      says: words => dialog.getByText(words).first().waitFor(),
    });
  } finally {
    await browser.close();
  }
}

test("a device is renamed without a touch and removed with one, and Remove names other boxes it signs out", async () => {
  await withDevices(async ({ dialog, rows, press, says, sends, titles }) => {
    await says("The devices that can open Parlor as you.");
    assert.equal(await rows.first().getByRole("button", { name: "Remove" }).count(), 0, "the box in use has no Remove");
    await press(rows.nth(1), "Rename");
    await rows.nth(1).getByRole("textbox").fill("<u>Old phone</u>");
    await press(rows.nth(1), "Save");
    await says("<u>Old phone</u>");
    assert.ok(await rows.nth(1).getByRole("button", { name: "Rename" }).evaluate(node => node === document.activeElement));
    await press(rows.nth(1), "Remove");
    await says("Remove <u>Old phone</u>? It is signed out now, and its passkey stops working. To use it again, you add it as a new device.");
    await press(rows.nth(1), "Remove");
    await says("<u>Old phone</u> is removed.");
    assert.ok(await rows.first().getByRole("button", { name: "Sign out" }).evaluate(node => node === document.activeElement));
    assert.deepEqual(sends, [["label", { passkey: "p2", label: "<u>Old phone</u>" }, false], ["remove", { passkey: "p2" }, true]]);
    assert.match((await titles())[0], /remove the passkey "<u>Old phone<\/u>"/);
    assert.equal(await rows.count(), 1);
    assert.deepEqual(await rows.getByRole("button").allTextContents(), ["Rename", "Sign out"]);
    assert.equal(await dialog.locator("b, i, u").count(), 0, "a name is only text");
  });

  // When a passkey also signed in the device in use of another kind, Remove names it in the question.
  const crossMe = person(
    [passkey("p2", "My phone", { kind: "phone", this: true }), passkey("p3", "Tablet", { kind: "tablet" })],
    { mode: "passkey" },
    [{ id: "here", issued: 1764763200, last_used_day: "2020-12-20", name: "Mac", kind: "computer", passkey: "p2", this: true, this_device: true }],
  );
  await withDevices(async ({ rows, press, says }) => {
    await says("Signs in with the passkey of My phone");
    await press(rows.nth(1), "Remove");
    await says("This also signs out Mac (You are here).");
    assert.ok(await rows.nth(1).getByRole("button", { name: "Cancel" }).evaluate(node => node === document.activeElement));
    await press(rows.nth(1), "Cancel");
    assert.ok(await rows.nth(1).getByRole("button", { name: "Remove" }).evaluate(node => node === document.activeElement));
  }, { me: crossMe });

  // A sole passkey that is not the box in use cannot be removed here: the words of the command stand as a line of its
  // box, at 1280 px and at 360 px, where nothing scrolls sideways.
  const soleMe = person(
    [passkey("p2", "My phone", { kind: "phone", this: true })],
    { mode: "passkey" },
    [{ id: "here", issued: 1764763200, last_used_day: "2020-12-20", name: "Mac", kind: "computer", passkey: "p2", this: true, this_device: true }],
  );
  const soleWords = "Last passkey. Remove with parlor-room key command";
  for (const width of [1280, 360]) {
    await withDevices(async ({ dialog, rows, says }) => {
      assert.deepEqual(await rows.nth(1).getByRole("button").allTextContents(), ["Rename"]);
      await says(soleWords);
      assert.deepEqual(await rows.nth(1).locator(".dv-body .st-via").allTextContents(), [soleWords],
        `${width} px: the words are a line of the box, under its state`);
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), `${width} px: nothing scrolls sideways`);
    }, { me: soleMe, width });
  }
});

test("a removed device stays gone in whatever order the answers come, and a later one appears", async () => {
  for (const order of [["opening", "after"], ["after", "opening"]]) {
    const release = {};
    const held = Object.fromEntries(order.map(name => [name, new Promise(resolve => { release[name] = resolve; })]));
    await withDevices(async ({ page, rows, press, says, add, openSettings }) => {
      await press(rows.nth(1), "Remove");
      await press(rows.nth(1), "Remove");
      await says("<b>Phone</b> is removed.");
      assert.equal(await rows.count(), 1, `${order}: before both answers`);
      for (const name of order) {
        const answered = page.waitForResponse(`${origin}/api/me`);
        release[name]();
        await answered;
        // The page takes the answer after it has come.
        await page.waitForTimeout(200);
        assert.equal(await rows.count(), 1, `${order}: after the answer "${name}"`);
        assert.match(await rows.first().textContent(), /Desk/);
        await says("<b>Phone</b> is removed.");
      }
      add(passkey("p3", "Slate"));
      await page.getByRole("button", { name: "Close settings" }).click();
      await openSettings();
      await rows.filter({ hasText: "Slate" }).waitFor();
      assert.equal(await rows.count(), 2, `${order}: the new device is there, and the removed one is not`);
    }, { held });
  }
});

test("a lost device: Remove opens the lost action, the list, one box cleared, and what is left", async () => {
  const after = ENTRIES.map(item => ({ ...item, removable: item.id !== "e1" && item.removable }));
  const answers = { lost: ["silent", { json: { report: "r1", entries: ENTRIES } }], clean: [{ json: { ok: true, entries: after } }] };
  await withDevices(async ({ dialog, rows, press, says, sends, titles }) => {
    await press(rows.nth(1), "Remove");
    await press(rows.nth(1), "I lost it: remove, and show what it did");
    await says("No answer came.");
    await press(rows.nth(1), "I lost it: remove, and show what it did");
    await says("<b>Phone</b> is signed out everywhere. In its last 30 days it allowed this:");
    assert.doesNotMatch(await rows.nth(1).textContent(), /passkey still works/);
    assert.ok(await rows.nth(1).getByRole("button", { name: "Keep all" }).evaluate(node => node === document.activeElement));
    assert.match((await titles())[0], /report "<b>Phone<\/b>" as lost/);
    for (const words of [/A passkey "<i>Tablet<\/i>" of Moss, on /, "role from Viewer to Owner, mailbox Garden, access turned on",
      /A passkey of Moss, on .*: already gone/, /"Slate" of Moss, on .*: the only passkey of this person\. To stop it,/]) await says(words);
    const boxes = dialog.getByRole("checkbox");
    assert.deepEqual(await boxes.evaluateAll(all => all.map(box => box.checked)), [true, true, false], "this device is not ticked");
    await says("(this device)");
    await boxes.nth(1).uncheck();
    await press(dialog, "Remove what is ticked");
    await boxes.nth(2).waitFor({ state: "detached" });
    assert.deepEqual(sends.at(-1), ["clean", { report: "r1", remove: ["e1"] }, true]);
    assert.match((await titles()).at(-1), /remove 1 thing that "<b>Phone<\/b>" allowed/);
    assert.deepEqual(await boxes.evaluateAll(all => all.map(box => box.checked)), [false, false]);
    await press(rows.filter({ hasText: "everywhere" }), "Done");
    assert.equal(await rows.count(), 1);
  }, { answers });
  await withDevices(async ({ dialog, rows, press, says, sends }) => {
    await press(rows.nth(1), "Remove");
    await press(rows.nth(1), "I lost it: remove, and show what it did");
    await says("It allowed nothing else in its last 30 days.");
    assert.equal(await dialog.getByRole("button", { name: "Remove what is ticked" }).count(), 0);
    await press(rows.nth(1), "Done");
    assert.equal(sends.length, 1, "closing sends nothing");
  }, { answers: { lost: [{ json: { report: "r2", entries: [] } }] } });
});

test("after a fresh load the line of a report opens the list, and stays", async () => {
  const me = { ...person([HERE]), lost: [{ passkey: "p2", label: "<b>Phone</b>", at: 1764763200 }] };
  await withDevices(async ({ dialog, press, says, sends, titles }) => {
    await says('"<b>Phone</b>" was reported as lost on ');
    await press(dialog, "See what it allowed");
    await says("In its last 30 days it allowed this:");
    assert.deepEqual(sends, [["lost", { passkey: "p2" }, true]]);
    assert.match((await titles())[0], /see what "<b>Phone<\/b>" allowed/);
    await press(dialog, "Keep all");
    await says("was reported as lost");
  }, { me, answers: { lost: [{ json: { report: "r1", entries: ENTRIES } }] } });
});

test("a refusal is words at its place", async () => {
  const refuse = (status, error) => ({ status, json: { error } });
  const table = [
    ["remove", refuse(409, "last_passkey"), "it is the last passkey"],
    ["remove", refuse(404, "unknown_passkey"), "<b>Phone</b> is gone already."],
    ["remove", refuse(403, "passkey_needed"), "Make your passkey: ask an owner for a link."],
    ["lost", refuse(429, "Too many tries"), "Too many tries."],
    ["lost", refuse(401, "Touch was refused"), "Your passkey was not accepted."],
    ["clean", refuse(409, "last_owner"), "the site needs an owner"],
    ["clean", refuse(409, "last_passkey"), "a person would have no passkey left"],
    ["clean", refuse(409, "stale"), "The list has changed."],
  ];
  for (const [path, answer, words] of table) {
    const found = { json: { report: "r1", entries: ENTRIES } };
    const answers = { lost: [found, found], [path]: [answer] };
    await withDevices(async ({ dialog, rows, press, says, sends }) => {
      await press(rows.nth(1), "Remove");
      if (path === "remove") {
        await press(rows.nth(1), "Remove");
      } else {
        await press(rows.nth(1), "I lost it: remove, and show what it did");
        if (path === "clean") await press(dialog, "Remove what is ticked");
      }
      await says(words);
      if (words !== "The list has changed.") return;
      await press(dialog, "Load the list again");
      await dialog.getByRole("button", { name: "Remove what is ticked" }).waitFor();
      assert.equal(sends.at(-1)[0], "lost");
    }, { answers: path === "lost" ? { lost: [answer] } : answers });
  }
});

test("link mode and an old server show no passkey actions", async () => {
  for (const extra of [{ mode: "link" }, {}]) {
    await withDevices(async ({ dialog }) => {
      assert.equal(await dialog.getByText(/Rename|I lost it|Remove/).count(), 0);
    }, { me: person([HERE, OLD], extra) });
  }
});

test("at 360 px the boxes and the list fit, and each button has room for a finger", async () => {
  const long = "Gardenlaptop".repeat(5);
  const entries = ENTRIES.map(item => ({ ...item, label: long }));
  await withDevices(async ({ dialog, rows, press, says }) => {
    await press(rows.nth(1), "Remove");
    await press(rows.nth(1), "I lost it: remove, and show what it did");
    await says("everywhere");
    await press(rows.first(), "Rename");
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), "nothing scrolls sideways");
    for (const box of await dialog.locator(".dv button, label.lost-entry, .passkey-name input").all()) {
      const { width, height } = await box.boundingBox();
      assert.ok(width >= 44 && height >= 44, `a finger has ${width} x ${height} px`);
    }
  }, { passkeys: [HERE, { ...OLD, label: long }], answers: { lost: [{ json: { report: "r1", entries } }] }, width: 360 });
});
