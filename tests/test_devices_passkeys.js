// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Settings, "Devices": one box per device in passkey mode, the card of a new device that wants to connect, and "Add a
// device" in its fold, with its touch and its link. The test plays the server and `navigator.credentials`, and no
// request leaves it. All people, devices and links are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const LINK = `http://parlor.localhost:8447/#passkey=${"x".repeat(60)}`;
const encode = text => Buffer.from(text).toString("base64url");
const TOUCH = { status: 401, json: { error: "touch_needed", publicKey: {
  challenge: encode("challenge"), rpId: "localhost", userVerification: "required",
  allowCredentials: [{ type: "public-key", id: encode("key-1") }],
} } };
const person = (extra = {}) => ({
  account: "kite", label: "Kite", role: "viewer", revision: 1, capabilities: ["read"], mail: [],
  devices: [{ id: "here", issued: 1764763200, last_used_day: "2025-12-20", name: "iPhone", kind: "phone", passkey: "p1", this: true, this_device: true }], ...extra,
});
const PASSKEYS = [
  { id: "p1", label: "<b>Phone</b>", syncs: true, made: 1764763200, last_used_day: "2020-12-20", kind: "phone", this: true },
  { id: "p2", label: "Garden laptop", syncs: false, made: 1764763200, last_used_day: "2020-11-03", kind: "computer", this: false },
];
const withPasskeys = () => person({ mode: "passkey", passkeys: PASSKEYS });
const CAPABILITIES = { owner: ["read", "write", "administer"], operator: ["read", "write"], viewer: ["read"] };
const withRole = role => ({ ...withPasskeys(), role, capabilities: CAPABILITIES[role] });
const REQUEST = { id: "0000000000000001", kind: "computer", name: "Windows PC", age_seconds: 8, expires_in: 172, choices: ["19", "47", "62", "83"] };

async function until(check, words) {
  for (const end = Date.now() + 10000; !await check(); await new Promise(resolve => setTimeout(resolve, 30))) {
    assert.ok(Date.now() < end, words);
  }
}

// Opens Settings. `answer(touched)` may give the answer to a request for a link; without one the server wants a touch and
// then gives the link. `clipboard: false` is a browser that refuses to copy. `waiting` holds the requests of new devices,
// and `asks` the moment of each question for them. After `holdChats` the list of chats, which asks for them too, gets no
// new answer.
async function withDevices(run, { me = withPasskeys(), answer = () => undefined, seconds = 600, clipboard = true, width = 1280,
  waiting = [], accounts = [{ id: "kite", label: "Kite" }] } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 740 } });
    await page.addInitScript(copies => {
      window.EventSource = class extends EventTarget { close() {} };
      window.sheets = [];
      const bytes = text => new TextEncoder().encode(text).buffer;
      const get = () => new Promise((resolve, reject) => {
        window.sheets.push({
          cancel: () => reject(new DOMException("Cancelled", "NotAllowedError")),
          press: () => resolve({ id: "a2V5LTE", rawId: bytes("key-1"), type: "public-key", response: {
            clientDataJSON: bytes("{}"), authenticatorData: bytes("data"), signature: bytes("signed"), userHandle: null,
          } }),
        });
      });
      Object.defineProperty(navigator, "credentials", { value: { get } });
      Object.defineProperty(navigator, "clipboard", { value: { writeText: async text => {
        if (!copies) throw new DOMException("Refused", "NotAllowedError");
        window.copiedText = text;
      } } });
    }, clipboard);
    const sends = [];
    const asks = [];
    let held = false;
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/me") return route.fulfill({ json: me });
      if (pathname === "/api/connect/waiting") {
        asks.push(Date.now());
        // The page can be gone before the answer.
        return route.fulfill({ json: { waiting, accounts, default_account: "kite" } }).catch(() => {});
      }
      if (pathname === "/api/connect/deny") return route.fulfill({ json: { ok: true } });
      if (pathname === "/api/sessions") {
        if (held) return undefined;
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [{ id: "quarry", label: "Quarry", kind: "room", form: "group", room_kind: "local" }] } });
      }
      if (pathname === "/api/devices/link") {
        const touched = Boolean(route.request().headers()["parlor-touch"]);
        sends.push([route.request().postDataJSON(), touched]);
        const given = await answer(touched);
        return route.fulfill(given ?? (touched ? { json: { link: LINK, seconds } } : TOUCH));
      }
      if (pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: { error: "none" } });
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/`);
    const dialog = page.locator("#settings-dialog");
    // The person and the list of chats are both there.
    await dialog.locator(".dv").first().waitFor({ state: "attached" });
    await page.waitForFunction(() => document.body.textContent.includes("Quarry"));
    const openSettings = async () => {
      if (!await page.locator("#rail-settings").isVisible()) await page.locator("#open-sessions").click();
      await page.locator("#rail-settings").click();
      if (width >= 705) {
        await dialog.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "Devices" }).click();
      }
      await dialog.locator(".dv").first().waitFor();
    };
    await openSettings();
    const button = dialog.getByRole("button", { name: "Add a device" });
    const fold = dialog.locator("details.dv-fold");
    const line = dialog.getByText("Or make a one-time link instead");
    const isOpen = () => fold.evaluate(node => node.open);
    const openFold = async () => {
      if (!await isOpen()) await line.click();
      await button.waitFor();
    };
    await run({
      page, dialog, sends, asks, button, openSettings, fold, line, isOpen, openFold,
      holdChats: () => { held = true; },
      link: dialog.getByText(LINK, { exact: true }),
      // Found also in a closed fold.
      show: dialog.locator(".show-current-link"),
      status: dialog.locator(".device-add [role=status]"),
      // Presses the button and answers the sheet with this number, from 0.
      add: async (number, action) => {
        await openFold();
        await button.click();
        await page.waitForFunction(count => window.sheets.length > count, number);
        await page.evaluate(([index, name]) => window.sheets[index][name](), [number, action]);
      },
    });
  } finally {
    await browser.close();
  }
}

test("each device is one box with its name, state, and buttons, and Add a device stands in a fold below the boxes", async () => {
  await withDevices(async ({ dialog, button, fold, openFold }) => {
    const rows = dialog.getByRole("list", { name: "Devices", exact: true }).getByRole("listitem");
    const words = await rows.allTextContents();
    assert.equal(words.length, 2);
    assert.match(words[0], /<b>Phone<\/b>.*You are here.*Signed in now/);
    assert.match(words[1], /Garden laptop.*Signed out\. Its passkey still works\. Last used .*2020/);
    assert.equal(await dialog.getByText("Your passkeys").count(), 0);
    await openFold();
    assert.equal(await button.count(), 1);
    assert.equal(await fold.getByRole("button", { name: "Add a device" }).count(), 1, "the button stands in the fold");
    const [last, below] = [await rows.last().boundingBox(), await fold.boundingBox()];
    assert.ok(below.y >= last.y + last.height, "the fold stands below the boxes");
    await dialog.getByText("The devices that can open Parlor as you.").waitFor();
  });
});

test("the card of a request shows in Devices for an owner and for no other role, and an answer there ends it everywhere", async () => {
  for (const role of ["owner", "operator", "viewer"]) {
    await withDevices(async ({ page, dialog, asks, button, openFold }) => {
      const everywhere = page.locator(".connect-card");
      if (role === "owner") {
        const card = dialog.locator(".connect-card");
        await card.waitFor();
        assert.deepEqual(await card.getByRole("button").allTextContents(), [...REQUEST.choices, "Not me"]);
        assert.equal(await page.locator("#session-rail .connect-card").count(), 1, "the card also stands above the chat list");
        await card.getByRole("button", { name: "Not me" }).click();
        await until(async () => await everywhere.count() === 0, "the card leaves both places");
      } else {
        await page.waitForTimeout(300);
        assert.deepEqual([asks.length, await everywhere.count()], [0, 0], role);
      }
      await openFold();
      assert.equal(await button.count(), 1, role);
    }, { me: withRole(role), waiting: [REQUEST] });
  }
});

test("the requests are asked for every 3 seconds while Settings is open on Devices, and not after", async () => {
  await withDevices(async ({ page, dialog, asks, holdChats, openSettings }) => {
    holdChats();
    // A list of chats that was on its way can still bring one question.
    await page.waitForTimeout(500);
    const again = async words => {
      const before = asks.length;
      await until(() => asks.length >= before + 2, words);
      const pause = asks.at(-1) - asks.at(-2);
      assert.ok(pause > 2000 && pause < 5000, `${words}: ${pause} ms`);
    };
    const quiet = async words => {
      await page.waitForTimeout(300);
      const before = asks.length;
      await page.waitForTimeout(3500);
      assert.equal(asks.length, before, words);
    };
    await again("Devices is open");
    await dialog.getByRole("navigation", { name: "Settings sections" }).getByRole("button").first().click();
    await quiet("another part of Settings shows");
    await dialog.getByRole("button", { name: "Close settings" }).click();
    await openSettings();
    await again("Devices is open again");
    await dialog.getByRole("button", { name: "Close settings" }).click();
    await quiet("Settings is closed");
  }, { me: withRole("owner") });
});

test("the fold is closed at first, opens by a press and by the keyboard, and stays open with a link", async () => {
  for (const width of [1280, 390]) {
    await withDevices(async ({ page, dialog, button, link, show, line, isOpen, add }) => {
      assert.deepEqual([await isOpen(), await button.isVisible()], [false, false], `${width}: closed at first`);
      await line.click();
      assert.deepEqual([await isOpen(), await button.isVisible()], [true, true], `${width}: a press opens it`);
      await line.click();
      assert.equal(await isOpen(), false, `${width}: a press closes it`);
      for (const key of ["Enter", "Space"]) {
        await line.focus();
        await page.keyboard.press(key);
        await until(isOpen, `${width}: ${key} opens it`);
        await page.keyboard.press("Tab");
        assert.ok(await button.evaluate(node => node === document.activeElement), `${width}: the button is next`);
        await line.click();
        assert.equal(await isOpen(), false);
      }
      await add(0, "press");
      await link.waitFor();
      // A wide page shows the link in a window, and then a button for it in the fold.
      if (width > 704) await dialog.locator(".device-link-window").getByRole("button", { name: "Close" }).click();
      const shown = width > 704 ? show : link;
      await shown.waitFor();
      await line.click();
      assert.deepEqual([await isOpen(), await shown.isVisible()], [true, true], `${width}: it stays open with a link`);
    }, { width });
  }
});

test("a press and one touch give the link, which is copied or selected", async () => {
  for (const clipboard of [true, false]) {
    await withDevices(async ({ page, dialog, sends, button, link, add, openFold }) => {
      await openFold();
      await button.click();
      assert.equal(await link.count(), 0, "no link before the touch");
      await page.waitForFunction(() => window.sheets.length === 1);
      await page.evaluate(() => window.sheets[0].press());
      await link.waitFor();
      assert.deepEqual(sends, [[{}, false], [{}, true]]);
      await dialog.getByText("Works once, for ten minutes.").waitFor();

      await dialog.getByRole("button", { name: "Copy", exact: true }).click();
      if (clipboard) await page.waitForFunction(() => window.copiedText);
      else await page.waitForFunction(() => String(window.getSelection()));
      assert.equal(await page.evaluate(() => window.copiedText ?? String(window.getSelection()).trim()), LINK);

      const kept = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href, history.state]));
      assert.ok(!kept.includes("#passkey="), "the link is in no storage and not in the address");

      // A cancelled touch for another link takes nothing away.
      await dialog.locator(".device-link-window").getByRole("button", { name: "Close" }).click();
      const show = dialog.getByRole("button", { name: "Show current link" });
      await show.waitFor();
      await add(1, "cancel");
      await page.waitForFunction(() => !document.querySelector(".device-add button[aria-disabled]"));
      await show.click();
      await link.waitFor();
      assert.deepEqual(sends, [[{}, false], [{}, true], [{}, false]], "only Add a device makes a fresh request");
    }, { clipboard });
  }
});

test("the link goes when Settings closes, when its time ends, and when the identity ends", async () => {
  const change = (page, extra) => page.evaluate(async value => (await import("/core/me.js")).setMe(value), { ...withPasskeys(), ...extra });
  const cases = {
    "Settings closes": [600, async ({ dialog }) => dialog.getByRole("button", { name: "Close settings" }).click()],
    "the time ends": [3, async ({ dialog }) => dialog.getByRole("button", { name: "Copy", exact: true }).focus()],
    "another person": [600, ({ page }) => change(page, { account: "moss" })],
    "another revision": [600, ({ page }) => change(page, { revision: 2 })],
    "a refused request": [600, ({ page }) => page.evaluate(async () => (await import("/sessions/ui-sessions.js")).accessRequired())],
  };
  for (const [name, [seconds, end]] of Object.entries(cases)) {
    await withDevices(async site => {
      await site.add(0, "press");
      await site.link.waitFor();
      const { show } = site;
      if (name !== "the time ends") {
        await site.dialog.locator(".device-link-window").getByRole("button", { name: "Close" }).click();
        await show.waitFor();
      }
      await end(site);
      await site.link.waitFor({ state: "detached" });
      await show.waitFor({ state: "detached" });
      if (name === "Settings closes") {
        await site.openSettings();
        assert.equal(await site.link.count(), 0, name);
        assert.equal(await show.count(), 0, name);
      }
      if (name === "the time ends") assert.ok(await site.button.evaluate(node => node === document.activeElement), "the focus is not lost");
    }, { seconds });
  }
});

test("an answer that comes after Settings closed shows no link", async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await withDevices(async ({ page, dialog, sends, link, show, add, openSettings }) => {
    await add(0, "press");
    await dialog.getByRole("button", { name: "Close settings" }).click();
    const answered = page.waitForResponse(`${origin}/api/devices/link`);
    release();
    await answered;
    await openSettings();
    await page.waitForTimeout(200);
    assert.equal(await link.count(), 0);
    assert.equal(await show.count(), 0);
    assert.equal(sends.length, 2);
  }, { answer: async touched => { if (touched) await held; } });
});

test("in link mode one line stands in the place of the button, and a server from before has neither", async () => {
  const cases = [
    [{ mode: "link", passkeys: [], passkey_status: "name_needed" }, /Passkeys are off.*name/],
    [{ mode: "link", passkeys: [], passkey_status: "openssl_needed" }, /Passkeys are off.*openssl/],
    [{ mode: "link", passkeys: [], passkey_status: "ready" }, /Passkeys are off.*parlor-room passkeys on/],
    [{}, null],
  ];
  for (const [extra, line] of cases) {
    await withDevices(async ({ dialog, button, fold }) => {
      const name = JSON.stringify(extra);
      assert.equal(await button.count(), 0, name);
      // A closed fold would hide the button from the line above, so there is no fold either.
      assert.deepEqual([await fold.count(), await dialog.locator(".device-add").count()], [0, 0], name);
      assert.equal(await dialog.locator(".dv").count(), 1, name);
      if (line) assert.equal(await dialog.getByText(line).count(), 1, name);
      else assert.equal(await dialog.getByText(/passkey/i).count(), 0, name);
    }, { me: person(extra) });
  }
});

test("a refusal is words under the button, and a cancelled touch says nothing", async () => {
  const refuse = (status, error) => () => ({ status, json: { error } });
  for (const [name, answer] of [
    ["link mode", refuse(409, "link_mode")],
    ["passkeys full", refuse(409, "passkeys_full")],
    ["a role", refuse(403, "forbidden")],
    ["no passkey", refuse(403, "passkey_needed")],
    ["a failure", refuse(500, "broken")],
    ["no link in the answer", () => ({ json: {} })],
  ]) {
    await withDevices(async ({ button, link, status, sends, openFold }) => {
      await openFold();
      await button.click();
      await status.filter({ hasText: /\S/ }).waitFor();
      assert.equal(await link.count(), 0, name);
      assert.equal(await button.getAttribute("aria-disabled"), null, name);
      assert.equal(sends.length, 1, name);
    }, { answer });
  }
  await withDevices(async ({ page, button, link, status, add }) => {
    await add(0, "cancel");
    await page.waitForFunction(() => !document.querySelector(".device-add button[aria-disabled]"));
    assert.equal(await status.textContent(), "");
    assert.equal(await link.count(), 0);
    assert.ok(await button.evaluate(node => node === document.activeElement));
    await add(1, "press");
    await link.waitFor();
  });
});

test("at 360 px the boxes and the link fit, and each button has room for a finger", async () => {
  const passkeys = PASSKEYS.map(passkey => ({ ...passkey, label: "Gardenlaptop".repeat(6) }));
  await withDevices(async ({ dialog, link, add }) => {
    await add(0, "press");
    await link.waitFor();
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), "nothing scrolls sideways");
    const buttons = await dialog.locator(".device-add button").all();
    assert.equal(buttons.length, 2);
    for (const button of buttons) {
      const { x, width, height } = await button.boundingBox();
      assert.ok(width >= 44 && height >= 44 && x >= 0 && x + width <= 360, `${x}, ${width} x ${height}`);
    }
  }, { me: person({ mode: "passkey", passkeys }), width: 360 });
});

test("at 360 px the card of a request and the open fold fit, and each part has room for a finger", async () => {
  const accounts = [{ id: "kite", label: "Kite" }, { id: "moss", label: "Moss".repeat(20) }];
  await withDevices(async ({ dialog, openFold }) => {
    const card = dialog.locator(".connect-card");
    await card.waitFor();
    await openFold();
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), "nothing scrolls sideways");
    const parts = await dialog.locator(".connect-card :is(button, select), .dv-fold > summary, .device-add button").all();
    assert.equal(parts.length, 8, "four numbers, Not me, the account, the line of the fold and its button");
    for (const part of parts) {
      const { x, width, height } = await part.boundingBox();
      assert.ok(width >= 44 && height >= 44 && x >= 0 && x + width <= 360, `${x}, ${width} x ${height}`);
    }
  }, { me: withRole("owner"), waiting: [REQUEST], accounts, width: 360 });
});
