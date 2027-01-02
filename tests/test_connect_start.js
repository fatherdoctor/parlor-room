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
      // "drop" is a request that never reaches the server, as a dropped connection does.
      if (result === "drop") return route.abort().catch(() => {});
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

test("a lost poll is asked again, and only a run of them or the last one ends the screen with a cancellation", async t => {
  const stalled = () => new Promise(() => {});
  const cases = [
    { name: "one lost poll keeps the screen and the approval", script: ["drop", approval => approval], polls: 2 },
    { name: "an unreadable approval response keeps the screen",
      script: [{ contentType: "application/json", body: '{"status":' }, approval => approval], polls: 2 },
    { name: "two lost polls keep the screen and the approval", script: ["drop", "drop", approval => approval], polls: 3 },
    { name: "a run of lost polls ends the screen and cancels the request",
      script: ["drop", "drop", "drop"], words: [/could not connect/i, again], polls: 3, cancels: 1 },
    { name: "a refusal that is not a drop is not asked again",
      script: [refused(401, "unauthorized")], words: [noLonger, again], polls: 1, cancels: 0 },
    { name: "a server fault is a drop too and keeps the screen",
      script: [refused(503, "unavailable"), approval => approval], polls: 2 },
    { name: "a good answer starts the count of drops anew",
      script: ["drop", waiting, "drop", "drop", "drop"], words: [/could not connect/i, again], polls: 5, cancels: 1 },
    { name: "a limited poll starts the count of drops anew too",
      script: ["drop", refused(429, "rate_limited", { retry_after: 1 }), "drop", "drop", "drop"],
      words: [/could not connect/i, again], polls: 5, cancels: 1 },
    { name: "a poll that never returns is asked again", script: [stalled, approval => approval], polls: 2 },
    // With three seconds the first poll is sent at two, and the countdown ends before the next one is due.
    { name: "an approval after the last waiting answer is found when the countdown ends",
      seconds: 3, script: [waiting, approval => approval], polls: 2 },
    { name: "a waiting answer that comes after the countdown is followed by one more poll",
      seconds: 3, script: [() => pause(1500).then(() => waiting), approval => approval], polls: 2 },
    { name: "a poll that stalls over the end of the countdown is followed by one more poll",
      seconds: 3, script: [stalled, approval => approval], polls: 2 },
    { name: "no approval at the last poll ends the screen",
      seconds: 3, script: [waiting], words: [noLonger, again], polls: 2, cancels: 1 },
    { name: "a lost last poll ends the screen",
      seconds: 3, script: [waiting, "drop"], words: [noLonger, again], polls: 2, cancels: 1 },
  ];
  for (const item of cases) {
    let calls = 0;
    const poll = approval => {
      const step = item.script[Math.min(calls, item.script.length - 1)];
      calls += 1;
      return typeof step === "function" ? step(approval) : step;
    };
    await t.test(item.name, () => withPage(async ({ button, words, posts, claim }) => {
      await button(CONNECT).click();
      for (const phrase of item.words ?? []) await words(phrase);
      // A stalled poll has to run into its own limit first.
      if (!item.words) await button(MAKE).waitFor({ timeout: 30000 });
      // The cancel is not awaited by the page, so the words can come before it.
      if (item.cancels) await until(() => posts.some(row => row.path === CANCEL));
      const done = posts.filter(row => row.path === POLL);
      assert.equal(done.length, item.polls);
      for (const row of done) assert.deepEqual(row.body, claim);
      const ended = posts.filter(row => row.path === CANCEL);
      assert.equal(ended.length, item.cancels ?? 0);
      for (const row of ended) assert.deepEqual(row.body, claim);
      if (item.cancels) {
        // One whole poll interval after the words: no further poll, and no second cancel.
        await pause(2500);
        assert.equal(posts.filter(row => row.path === POLL).length, item.polls);
        assert.equal(posts.filter(row => row.path === CANCEL).length, item.cancels);
      }
    }, { poll, seconds: item.seconds }));
  }
});

test("the words of a give-up come without waiting for the cancel", async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  let calls = 0;
  await withPage(async ({ button, words }) => {
    await button(CONNECT).click();
    // The cancel below is still held: the words and the sign-in page come without it.
    await words(/could not connect/i);
    await button(SIGN).waitFor();
    release({ json: { ok: true } });
  }, {
    poll: approval => (++calls <= 3 ? "drop" : approval),
    cancel: () => held,
  });
});

test("a poll that is lost after Cancel sends no second poll and no second cancel", async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await withPage(async ({ button, posts }) => {
    await button(CONNECT).click();
    await until(() => posts.some(row => row.path === POLL));
    await button(/cancel/i).click();
    await button(CONNECT).waitFor();
    release("drop");
    await pause(2500);
    assert.equal(posts.filter(row => row.path === POLL).length, 1);
    assert.equal(posts.filter(row => row.path === CANCEL).length, 1);
  }, { poll: () => held });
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
