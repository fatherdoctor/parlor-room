// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The sign-in with a passkey and the page that makes the first one. The server and the browser's authenticator are fakes,
// so no request leaves the test and no passkey is made. Every name is invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const HOME = "http://parlor.localhost";
const VALUE = "x".repeat(40);
const LINK = `#passkey=${VALUE}`;
const [OPTIONS, REGISTER, SIGN_IN] = ["options", "register", "sign-in"].map(word => `/api/passkey/${word}`);
const LINK_WORDS = "This link no longer works.\nAsk the owner for a new one.";
// A browser that comes without a link, on a site without passkeys.
const NO_LINK_WORDS = "This browser is not signed in.\nAsk the owner for a sign-in link.";
// The page of the guide that holds the command of the terminal for a new sign-in link.
const GUIDE = "https://github.com/fatherdoctor/parlor-room/blob/main/docs/sign-in.md";
const CANNOT = "This browser cannot make a passkey.";
const NOTE = "Make your passkey: ask an owner for a link";
// The bytes 251 and 255: their base64url has both letters that base64 does not have, and no padding.
const TEXT = "-_8";
const BYTES = [251, 255];

const pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

async function until(check, words) {
  for (const end = Date.now() + 5000; Date.now() < end; await pause(20)) if (await check()) return;
  assert.fail(`not in time: ${words}`);
}

// `sheets` holds how each sheet of the system ends: the name of an error, or null for a touch. `refuse[path]` holds the
// refusals that a route gives before its first good answer.
async function withPage(run, { start = `${HOME}/`, canonical = HOME, sheets = [], refuse = {}, signedIn = false,
  extra = {}, passkeys = true } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(given => {
      window.streams = 0;
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          window.streams += 1;
        }

        close() {}
      };
      window.sheets = [];
      if (!given.passkeys) Object.defineProperty(window, "PublicKeyCredential", { value: undefined });
      const bytes = new Uint8Array(given.bytes).buffer;
      const plain = value => {
        if (ArrayBuffer.isView(value) || value instanceof ArrayBuffer) return Array.from(new Uint8Array(value));
        if (Array.isArray(value)) return value.map(plain);
        if (value === null || typeof value !== "object") return value;
        return Object.fromEntries(Object.entries(value).map(([name, item]) => [name, plain(item)]));
      };
      const sheet = (kind, response) => async ({ publicKey }) => {
        window.sheets.push({ kind, publicKey: plain(publicKey), shown: document.getElementById("events").textContent });
        const name = given.sheets.shift();
        if (name) throw new DOMException("invented", name);
        return { id: given.text, rawId: bytes, type: "public-key", response: { clientDataJSON: bytes, ...response } };
      };
      Object.defineProperty(navigator, "credentials", { value: {
        create: sheet("create", { attestationObject: bytes, getTransports: () => ["internal"] }),
        get: sheet("get", { authenticatorData: bytes, signature: bytes, userHandle: bytes }),
      } });
    }, { sheets, passkeys, bytes: BYTES, text: TEXT });

    const server = { signedIn, asked: [], posts: [], wait: {} };
    const left = structuredClone(refuse);
    const answer = (path, body) => {
      if (left[path]?.length) return left[path].shift();
      if (path === OPTIONS) {
        const publicKey = body.key
          ? { rp: { id: "parlor.localhost", name: "Example site" }, user: { id: TEXT, name: "Kite", displayName: "Kite" },
            challenge: TEXT, pubKeyCredParams: [{ type: "public-key", alg: -7 }], excludeCredentials: [{ type: "public-key", id: TEXT }] }
          : { rpId: "parlor.localhost", challenge: TEXT, allowCredentials: [] };
        return { json: { purpose: body.key ? "register" : "sign-in", canonical_origin: canonical, publicKey } };
      }
      if (path === REGISTER) {
        const publicKey = { rpId: "parlor.localhost", challenge: TEXT, allowCredentials: [{ type: "public-key", id: TEXT }] };
        return { json: { purpose: "prove", canonical_origin: canonical, publicKey } };
      }
      if (path === SIGN_IN) {
        server.signedIn = true;
        return { json: { ok: true } };
      }
      if (path === "/api/me") {
        return server.signedIn ? { json: { account: "kite", label: "Kite", role: "owner", revision: 1,
          capabilities: ["read", "write", "administer"], mail: [], devices: [], ...extra } } : { status: 401, json: { error: "refused" } };
      }
      if (path === "/api/sessions") {
        return { json: { site: { name: "Example site" },
          sessions: [{ id: "rivet", label: "Rivet", provider: "claude", kind: "session", send: true }] } };
      }
      return null;
    };
    await page.route("**/*", async route => {
      const request = route.request();
      const { pathname } = new URL(request.url());
      const body = request.method() === "POST" ? request.postDataJSON() : null;
      if (pathname.startsWith("/api/")) server.asked.push(pathname);
      if (pathname.startsWith("/api/passkey/")) server.posts.push([pathname, body]);
      await server.wait[pathname];
      const given = answer(pathname, body);
      return (given ? route.fulfill(given) : serveApp(route, pathname)).catch(() => {});
    });
    // A page at another loopback address can move on before it has loaded.
    await page.goto(start, { waitUntil: "commit" });
    const tools = {
      page, server, button: page.locator(".passkey .primary"), shown: words => page.locator("#events").getByText(words).waitFor(),
      sheets: () => page.evaluate(() => window.sheets),
      started: () => until(() => page.evaluate(() => window.streams > 0), "the signed-in page"),
    };
    await run(tools);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

const sent = response => ({ id: TEXT, rawId: TEXT, type: "public-key", clientExtensionResults: {},
  response: { clientDataJSON: TEXT, ...response } });
const MADE = sent({ attestationObject: TEXT, transports: ["internal"] });
const PROVED = sent({ authenticatorData: TEXT, signature: TEXT, userHandle: TEXT });

test("a look at a link sends nothing, and one press makes the passkey, proves it and starts the page", async () => {
  await withPage(async ({ page, server, button, shown, sheets, started }) => {
    await button.waitFor();
    await pause(200);
    assert.deepEqual([server.asked, page.url()], [[], `${HOME}/`]);
    let answerMe;
    server.wait["/api/me"] = new Promise(resolve => { answerMe = resolve; });
    await button.click();
    await shown("Done.");
    await shown("Example site");
    answerMe();
    await started();
    assert.deepEqual(server.posts, [[OPTIONS, { key: VALUE }], [REGISTER, { key: VALUE, credential: MADE }],
      [SIGN_IN, { key: VALUE, credential: PROVED }]]);
    const [create, get, ...more] = await sheets();
    assert.deepEqual([create.kind, get.kind, more], ["create", "get", []]);
    assert.deepEqual([create.publicKey.challenge, create.publicKey.user.id, create.publicKey.excludeCredentials[0].id,
      get.publicKey.challenge, get.publicKey.allowCredentials[0].id], Array(5).fill(BYTES));
    assert.ok(get.shown.includes("Made. Now sign in with it once"));
  }, { start: `${HOME}/${LINK}` });
});

test("without a link the button signs in with a passkey, and an old challenge is not used", async () => {
  for (const old of [false, true]) {
    await withPage(async ({ page, server, button, sheets, started }) => {
      await button.waitFor();
      assert.deepEqual([server.posts, await sheets()], [[[OPTIONS, {}]], []]);
      if (old) {
        await page.evaluate(() => {
          const { now } = Date;
          Date.now = () => now() + 121000;
        });
      }
      await button.click();
      await started();
      assert.deepEqual(server.posts, [...Array(old ? 2 : 1).fill([OPTIONS, {}]), [SIGN_IN, { credential: PROVED }]]);
      assert.deepEqual((await sheets()).map(({ kind }) => kind), ["get"]);
    });
  }
});

test("after a refusal at any step the button works again", async () => {
  const cases = [
    [LINK, OPTIONS, 401, LINK_WORDS],
    [LINK, OPTIONS, 429, "Too many tries."],
    [LINK, REGISTER, 401, LINK_WORDS],
    [LINK, REGISTER, 503, "That did not work."],
    [LINK, SIGN_IN, 401, "That passkey is not known here."],
    ["", SIGN_IN, 401, "That passkey is not known here."],
    ["", SIGN_IN, 429, "Too many tries."],
  ];
  for (const [fragment, path, status, words] of cases) {
    await withPage(async ({ button, shown, started }) => {
      await button.click();
      await shown(words);
      await button.click();
      await started();
    }, { start: `${HOME}/${fragment}`, refuse: { [path]: [{ status, json: { error: "refused" } }] } });
  }
  // The first question of a browser without a link comes before any press.
  for (const [status, words] of [[401, "That passkey is not known here."], [403, "That did not work."],
    [429, "Too many tries."]]) {
    await withPage(async ({ button, shown, started }) => {
      await shown(words);
      await button.click();
      await started();
    }, { refuse: { [OPTIONS]: [{ status, json: { error: "refused" } }] } });
  }
});

test("a cancelled sheet uses no link, and the next press goes on from there", async () => {
  const cases = [
    ["the new passkey", LINK, ["NotAllowedError"], ["create", "create", "get"]],
    ["the proof", LINK, [null, "NotAllowedError"], ["create", "get", "get"]],
    ["the sign-in", "", ["NotAllowedError"], ["get", "get"]],
  ];
  for (const [name, fragment, ends, kinds] of cases) {
    await withPage(async ({ server, button, sheets, started }) => {
      await button.click();
      await until(async () => (await sheets()).length === ends.length && await button.isEnabled(), name);
      assert.ok(!server.posts.some(([path]) => path === SIGN_IN), name);
      await button.click();
      await started();
      assert.deepEqual((await sheets()).map(({ kind }) => kind), kinds, name);
    }, { start: `${HOME}/${fragment}`, sheets: ends });
  }
});

test("a site without passkeys shows the words that ask for a link", async () => {
  for (const [status, error] of [[409, "link_mode"], [404, "Unknown route"], [503, "not_built"]]) {
    await withPage(async ({ button, shown }) => {
      await shown(NO_LINK_WORDS);
      assert.equal(await button.count(), 0, error);
    }, { refuse: { [OPTIONS]: [{ status, json: { error } }] } });
  }
});

// The command of the terminal leaves these two screens: one plain sentence stays, and one link goes to the page of the
// guide that has the command.
test("the words of a screen that is not signed in hold no command and one link to the guide", async () => {
  const cases = [
    ["a link that is over", true, ".passkey-line", LINK_WORDS,
      { start: `${HOME}/${LINK}`, refuse: { [OPTIONS]: [{ status: 401, json: { error: "refused" } }] } }],
    ["a site with no passkeys", false, "#events .empty", NO_LINK_WORDS,
      { refuse: { [OPTIONS]: [{ status: 409, json: { error: "link_mode" } }] } }],
  ];
  for (const [name, press, selector, said, options] of cases) {
    await withPage(async ({ page, button }) => {
      if (press) await button.click();
      const words = page.locator(selector);
      // The sentence and its one link are drawn together.
      await words.locator("a").waitFor();
      assert.equal(await words.locator("a").count(), 1, name);
      assert.equal(await words.locator("a").textContent(), "How to make a sign-in link", name);
      assert.equal(await words.locator("a").getAttribute("href"), GUIDE, name);
      assert.ok((await words.textContent()).startsWith(said), name);
      assert(!/parlor-room|enroll-device/.test(await words.textContent()), name);
    }, options);
  }
});

test("an old cookie opens the page and says how to get a passkey, without a touch", async () => {
  for (const [extra, count] of [[{ mode: "passkey", has_passkey: false }, 1], [{ mode: "passkey", has_passkey: true }, 0],
    [{ mode: "link", has_passkey: false }, 0]]) {
    await withPage(async ({ page, server, sheets, started }) => {
      await started();
      assert.equal(await page.getByText(NOTE).filter({ visible: true }).count(), count);
      assert.deepEqual([server.posts, await sheets()], [[], []]);
      assert.ok(await page.locator("#message").isVisible(), "the chat is there");
    }, { signedIn: true, extra });
  }
});

test("a browser with no passkeys says so in the place of the button", async () => {
  for (const fragment of [LINK, ""]) {
    await withPage(async ({ server, button, shown }) => {
      await shown(CANNOT);
      assert.equal(await button.count(), 0);
      assert.ok(!server.posts.some(([, body]) => body.key), "the link is not used");
    }, { start: `${HOME}/${fragment}`, passkeys: false });
  }
});

test("another loopback address moves to the site's own one and keeps the fragment", async () => {
  for (const alias of ["http://127.0.0.1", "http://localhost"]) {
    await withPage(async ({ page, server, button, sheets, started }) => {
      await button.click();
      await page.waitForURL(`${HOME}/**`);
      await button.waitFor();
      assert.deepEqual([server.posts, await sheets()], [[[OPTIONS, { key: VALUE }]], []]);
      await button.click();
      await started();
      assert.deepEqual(server.posts.slice(1).map(([path, { key }]) => [path, key]),
        [OPTIONS, REGISTER, SIGN_IN].map(path => [path, VALUE]));
    }, { start: `${alias}/${LINK}` });
  }
  await withPage(async ({ page, button }) => {
    await page.waitForURL(`${HOME}/#s=rivet`);
    await button.waitFor();
  }, { start: "http://127.0.0.1/#s=rivet" });
});

test("a bare address of the network names the site's own one and asks no authenticator", async () => {
  const canonical = "https://parlor.example.net:8443";
  for (const fragment of [LINK, ""]) {
    await withPage(async ({ page, button, shown, sheets }) => {
      if (fragment) await button.click();
      await shown(`Passkeys need a name. Open this site as ${canonical}`);
      assert.deepEqual([new URL(page.url()).hostname, await sheets(), await button.count()], ["192.0.2.7", [], 0]);
    }, { start: `http://192.0.2.7/${fragment}`, canonical });
  }
});
