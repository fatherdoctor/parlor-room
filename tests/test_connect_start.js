// Run with Playwright and Chromium. CHROMIUM_PATH can select a system browser.
// CONNECT_PICTURES can name an existing directory for the review pictures.
const assert = require("node:assert/strict");
const { randomBytes } = require("node:crypto");
const { join } = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const HOME = "http://parlor.localhost";
const ALIAS = "http://localhost";
const POLL_FIELD = "secret";
const LINK_FIELD = "key";
const [START, POLL, CANCEL] = ["start", "poll", "cancel"].map(word => `/api/connect/${word}`);
const [OPTIONS, REGISTER, SIGN_IN] = ["options", "register", "sign-in"].map(word => `/api/passkey/${word}`);
const CONNECT = /connect from another device/i;
const SIGN = /sign in with a passkey/i;
const MAKE = /make a passkey/i;
const ID = "a".repeat(16);
const NUMBER = "47";
const FIRST = "AQ";
const refused = (status, error, more) => ({ status, json: { error, ...more } });
const waiting = { json: { status: "waiting", seconds_left: 178 } };
const noLonger = /expired|no longer available/i;
const again = /connect again/i;

async function withPage(run, given = {}) {
  const browser = given.browser ?? await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const page = await browser.newPage({
    viewport: { width: given.width ?? 390, height: 850 },
    colorScheme: given.scheme ?? "light",
  });
  try {
    page.setDefaultTimeout(15000);
    const errors = [];
    const logs = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => logs.push(message.text()));
    await page.addInitScript(passkeys => {
      if (!passkeys) Object.defineProperty(window, "PublicKeyCredential", { value: undefined });
      window.sheets = [];
      const bytes = new Uint8Array([1]).buffer;
      const sheet = kind => async () => {
        window.sheets.push(kind);
        return { id: "AQ", rawId: bytes, type: "public-key",
          response: { clientDataJSON: bytes, attestationObject: bytes, signature: bytes } };
      };
      Object.defineProperty(navigator, "credentials", { value: { create: sheet("create"), get: sheet("get") } });
      window.EventSource = class extends EventTarget { close() {} };
    }, given.passkeys ?? true);

    const value = [randomBytes(24).toString("hex"), randomBytes(24).toString("hex")];
    const claim = { id: ID, [POLL_FIELD]: value[0] };
    const approval = { json: { status: "approved", [LINK_FIELD]: value[1] } };
    const posts = [];
    const visits = [];
    let signedIn = false;
    const answer = (path, body, origin) => {
      if (path === START) return given.start ?? {
        json: { ...claim, number: NUMBER, seconds: given.seconds ?? 180, canonical_origin: given.canonical ?? HOME },
      };
      if (path === POLL) return given.poll?.(approval) ?? waiting;
      if (path === CANCEL) return given.cancel?.() ?? { json: { ok: true } };
      if (path === OPTIONS) {
        if (body[LINK_FIELD] && given.ceremony) return given.ceremony;
        if (!body[LINK_FIELD] && given.options) return given.options;
        return { json: { canonical_origin: origin, purpose: body[LINK_FIELD] ? "register" : "sign-in",
          publicKey: { challenge: FIRST, rp: { name: "Parlor Room" }, user: { id: FIRST } } } };
      }
      if (path === REGISTER) return { json: { publicKey: { challenge: FIRST } } };
      if (path === SIGN_IN) {
        signedIn = true;
        return { json: { ok: true } };
      }
      if (path === "/api/me") return signedIn
        ? { json: { account: "kite", label: "Kite", role: "owner", revision: 1, capabilities: ["read"] } }
        : refused(401, "refused");
      if (path === "/api/sessions") return { json: { site: { name: "Parlor Room" }, sessions: [] } };
      return null;
    };
    await page.route("**/*", async route => {
      const req = route.request();
      const { pathname, origin } = new URL(req.url());
      if (req.isNavigationRequest()) visits.push(origin);
      const body = req.method() === "POST" ? req.postDataJSON() : null;
      if (body) posts.push({ path: pathname, body, at: Date.now() });
      const result = await answer(pathname, body, origin);
      return (result ? route.fulfill(result) : serveApp(route, pathname)).catch(() => {});
    });
    await page.goto(given.home ?? HOME, { waitUntil: "commit" });
    const button = name => page.getByRole("button", { name });
    const words = name => page.locator("#events").getByText(name).waitFor();
    const fits = async () => {
      assert.ok(await page.locator("#events").evaluate(events => {
        const box = events.firstElementChild;
        if (!box) return false;
        const parent = events.getBoundingClientRect();
        const bounds = box.getBoundingClientRect();
        return bounds.left >= parent.left && bounds.right <= parent.right
          && box.scrollWidth <= box.clientWidth && box.clientHeight <= events.clientHeight;
      }), "the sign-in view fits");
    };
    const privateValues = async () => {
      const surface = await page.evaluate(() => JSON.stringify([
        location.href, Object.entries(localStorage), Object.entries(sessionStorage), document.cookie,
      ]));
      for (const item of value) assert.ok(![surface, ...logs].some(text => text.includes(item)));
    };
    await run({ page, button, words, posts, visits, value, claim, fits, privateValues });
    await privateValues();
    assert.deepEqual(errors, []);
  } finally {
    if (given.browser) await page.context().close();
    else await browser.close();
  }
}

const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(check) {
  for (const end = Date.now() + 5000; Date.now() < end; await pause(25)) if (check()) return;
  assert.fail("The expected request did not arrive");
}

const ends = [
  { name: "denied", poll: () => ({ json: { status: "denied" } }), words: [/not approved/i, again] },
  { name: "unknown", poll: () => refused(401, "unauthorized"), words: [noLonger, again] },
  { name: "expired", seconds: 1, words: [noLonger, again] },
  { name: "link-mode", start: refused(409, "link_mode"), words: [/one-time link/i] },
  { name: "rate-limited", start: refused(429, "rate_limited"), words: [/too many tries/i, /one-time.+link.+works/i] },
  { name: "approval-over", poll: approval => approval, ceremony: refused(401, "refused"), words: [/approval/i, again] },
];

async function reachEnd(item, { button, words, fits }, capture = async () => {}) {
  await button(CONNECT).click();
  if (item.ceremony) {
    await button(MAKE).waitFor();
    await fits();
    await capture("approved");
    await button(MAKE).click();
  }
  for (const phrase of item.words) await words(phrase);
  await button(SIGN).waitFor();
  assert.ok(await button(CONNECT).isEnabled());
  await fits();
  await capture(item.name);
}

test("the Connect button needs browser passkeys and a passkey site", async () => {
  for (const given of [{}, { passkeys: false }, { options: refused(409, "link_mode") }]) {
    await withPage(async ({ button, words }) => {
      if (given.passkeys === false) await words(/browser cannot make a passkey/i);
      else if (given.options) await words(/ask the owner for a sign-in link/i);
      else await button(SIGN).waitFor();
      assert.equal(await button(CONNECT).count(), given.passkeys === false || given.options ? 0 : 1);
    }, given);
  }
});

test("the number counts down and Cancel returns to sign-in without overlapping polls", async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await withPage(async ({ page, button, posts, claim, fits, privateValues }) => {
    await button(CONNECT).click();
    await page.getByLabel(/verification number 47/i).waitFor();
    assert.deepEqual(posts.find(row => row.path === START).body, {});
    const timer = page.getByRole("timer");
    assert.match(await timer.textContent(), /3:00/);
    await timer.getByText(/2:59/).waitFor();
    await fits();
    await privateValues();
    await until(() => posts.some(row => row.path === POLL));
    await pause(2100);
    const polls = posts.filter(row => row.path === POLL);
    assert.equal(polls.length, 1);
    assert.deepEqual(polls[0].body, claim);
    await button(/cancel/i).click();
    await button(CONNECT).waitFor();
    assert.deepEqual(posts.find(row => row.path === CANCEL).body, claim);
    release(waiting);
  }, { poll: () => held });
});

test("Connect ends restore both sign-in buttons with the appropriate message", async t => {
  for (const item of ends) await t.test(item.name, () => withPage(tools => reachEnd(item, tools), item));
});

test("a limited poll waits the named seconds before asking again", async () => {
  let count = 0;
  await withPage(async ({ button, posts }) => {
    await button(CONNECT).click();
    await button(MAKE).waitFor({ timeout: 8000 });
    const [first, second] = posts.filter(row => row.path === POLL);
    assert.equal(count, 2);
    assert.ok(second.at - first.at >= 2900);
  }, { poll: approval => ++count === 1 ? refused(429, "rate_limited", { retry_after: 3 }) : approval });
});

test("one press after approval makes and proves a passkey with the same value", async () => {
  await withPage(async ({ page, button, words, posts, value, fits, privateValues }) => {
    await button(CONNECT).click();
    await words(/save a passkey on this computer/i);
    await fits();
    await privateValues();
    assert.deepEqual(await page.evaluate(() => window.sheets), []);
    assert.deepEqual(posts.filter(row => row.body[LINK_FIELD]), []);
    await button(MAKE).click();
    await until(() => posts.some(row => row.path === SIGN_IN));
    assert.deepEqual(posts.filter(row => row.body[LINK_FIELD]).map(row => [row.path, row.body[LINK_FIELD]]),
      [OPTIONS, REGISTER, SIGN_IN].map(path => [path, value[1]]));
    assert.deepEqual(await page.evaluate(() => window.sheets), ["create", "get"]);
  }, { poll: approval => approval });
});

test("a loopback move waits for cancellation", async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await withPage(async ({ page, button, claim, posts, visits }) => {
    await button(CONNECT).click();
    await until(() => posts.some(row => row.path === CANCEL));
    assert.deepEqual(posts.filter(row => row.path.startsWith("/api/connect/")).map(row => [row.path, row.body]),
      [[START, {}], [CANCEL, claim]]);
    assert.deepEqual(visits, [ALIAS]);
    release({ json: { ok: true } });
    await page.waitForURL(HOME + "/", { waitUntil: "commit" });
    await button(CONNECT).waitFor();
  }, { home: ALIAS, canonical: HOME, cancel: () => held });
});

if (process.env.CONNECT_PICTURES) {
  test("capture Connect for review", async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      for (const width of [1280, 390]) {
        for (const scheme of ["light", "dark"]) {
          const capture = (page, name) => page.screenshot({
            path: join(process.env.CONNECT_PICTURES, `connect-${name}-${width}-${scheme}.png`),
          });
          await withPage(async ({ page, button }) => {
            await button(CONNECT).waitFor();
            await capture(page, "sign-in");
            await button(CONNECT).click();
            await page.getByRole("timer").waitFor();
            await capture(page, "number");
          }, { width, scheme, browser });
          for (const item of ends) {
            await withPage(tools => reachEnd(item, tools, name => capture(tools.page, name)), { ...item, width, scheme, browser });
          }
        }
      }
    } finally {
      await browser.close();
    }
  });
}
