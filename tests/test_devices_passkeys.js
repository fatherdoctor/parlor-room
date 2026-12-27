// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Settings, "Devices": the person's passkeys, and "Add a device" with its touch and its link. The test plays the server
// and `navigator.credentials`, and no request leaves it. All people, devices and links are invented.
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
  devices: [{ id: "here", issued: 1764763200, last_used_day: "2025-12-20", this_device: true }], ...extra,
});
const PASSKEYS = [
  { id: "p1", label: "<b>Phone</b>", syncs: true, made: 1764763200, last_used_day: "2020-12-20", this: true },
  { id: "p2", label: "Garden laptop", syncs: false, made: 1764763200, last_used_day: "2020-11-03", this: false },
];
const withPasskeys = () => person({ mode: "passkey", passkeys: PASSKEYS });

// Opens Settings. `answer(touched)` may give the answer to a request for a link; without one the server wants a touch and
// then gives the link. `clipboard: false` is a browser that refuses to copy.
async function withDevices(run, { me = withPasskeys(), answer = () => undefined, seconds = 600, clipboard = true, width = 1280 } = {}) {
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
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/me") return route.fulfill({ json: me });
      if (pathname === "/api/sessions") {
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
    await dialog.locator(".device").first().waitFor({ state: "attached" });
    await page.waitForFunction(() => document.body.textContent.includes("Quarry"));
    const openSettings = async () => {
      await page.locator("#open-menu").click();
      await page.locator("#open-settings").click();
      if (width >= 705) {
        await dialog.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "Devices" }).click();
      }
      await dialog.locator(".device").first().waitFor();
    };
    await openSettings();
    const button = dialog.getByRole("button", { name: "Add a device" });
    await run({
      page, dialog, sends, button, openSettings,
      link: dialog.getByText(LINK, { exact: true }),
      status: dialog.locator(".device-add [role=status]"),
      // Presses the button and answers the sheet with this number, from 0.
      add: async (number, action) => {
        await button.click();
        await page.waitForFunction(count => window.sheets.length > count, number);
        await page.evaluate(([index, name]) => window.sheets[index][name](), [number, action]);
      },
    });
  } finally {
    await browser.close();
  }
}

test("each passkey has its name, whether it syncs, and the day of its last use", async () => {
  await withDevices(async ({ dialog, button }) => {
    const rows = dialog.getByRole("list", { name: "Your passkeys" }).getByRole("listitem");
    const words = await rows.allTextContents();
    assert.equal(words.length, 2);
    for (const [index, parts] of [["<b>Phone</b>", "syncs", "2020", "20"], ["Garden laptop", "this device only", "2020", "3"]].entries()) {
      for (const part of parts) assert.ok(words[index].includes(part), `${part}: ${words[index]}`);
    }
    assert.ok(!words[1].includes("syncs"));
    assert.deepEqual(words.map(row => row.includes("in use here")), [true, false]);
    assert.equal(await button.count(), 1);
    assert.equal(await dialog.getByRole("list", { name: "Devices", exact: true }).getByRole("listitem").count(), 1, "the devices stay below");
  });
});

test("a press and one touch give the link, which is copied or selected", async () => {
  for (const clipboard of [true, false]) {
    await withDevices(async ({ page, dialog, sends, button, link, add }) => {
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
    "the time ends": [3,async ({ dialog }) => dialog.getByRole("button", { name: "Copy", exact: true }).focus()],
    "another person": [600, ({ page }) => change(page, { account: "moss" })],
    "another revision": [600, ({ page }) => change(page, { revision: 2 })],
    "a refused request": [600, ({ page }) => page.evaluate(async () => (await import("/sessions/ui-sessions.js")).accessRequired())],
  };
  for (const [name, [seconds, end]] of Object.entries(cases)) {
    await withDevices(async site => {
      await site.add(0, "press");
      await site.link.waitFor();
      const show = site.dialog.getByRole("button", { name: "Show current link" });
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
  await withDevices(async ({ page, dialog, sends, link, add, openSettings }) => {
    await add(0, "press");
    await dialog.getByRole("button", { name: "Close settings" }).click();
    const answered = page.waitForResponse(`${origin}/api/devices/link`);
    release();
    await answered;
    await openSettings();
    await page.waitForTimeout(200);
    assert.equal(await link.count(), 0);
    assert.equal(await dialog.getByRole("button", { name: "Show current link" }).count(), 0);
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
    await withDevices(async ({ dialog, button }) => {
      const name = JSON.stringify(extra);
      assert.equal(await button.count(), 0, name);
      assert.equal(await dialog.getByText("Your passkeys").count(), 0, name);
      assert.equal(await dialog.locator(".device").count(), 1, name);
      if (line) assert.equal(await dialog.getByText(line).count(), 1, name);
      else assert.equal(await dialog.getByText(/passkey/i).count(), 0, name);
    }, { me: person(extra) });
  }
});

test("a refusal is words under the button, and a cancelled touch says nothing", async () => {
  const refuse = (status, error) => () => ({ status, json: { error } });
  for (const [name, answer] of [
    ["link mode", refuse(409, "link_mode")],
    ["a role", refuse(403, "forbidden")],
    ["no passkey", refuse(403, "passkey_needed")],
    ["a failure", refuse(500, "broken")],
    ["no link in the answer", () => ({ json: {} })],
  ]) {
    await withDevices(async ({ button, link, status, sends }) => {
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

test("at 360 px the passkeys and the link fit, and each button has room for a finger", async () => {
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
