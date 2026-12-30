// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Who uses the page: the first question, and what is left in a tab when that person changes or signs out. The server is
// answered here, and no request leaves the test. Every name and every text is invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const LINK_NAME = "key";
const link = () => `${origin}/#${LINK_NAME}=${"x".repeat(40)}`;
const POST = "parlor-room:room-post:desk";
const sessions = [{ id: "rivet", label: "Rivet", provider: "claude", kind: "session", send: true }];
const person = (extra = {}) => ({ json: { account: "kite", label: "Kite", role: "owner", revision: 1,
  capabilities: ["read", "write", "administer"], mail: [], devices: [], ...extra } });
const refused = (status, error = "refused") => ({ status, json: { error } });
const NOT_BUILT = [["404", refused(404)], ["503 not_built", refused(503, "not_built")]];

const pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

async function until(check, words) {
  for (const end = Date.now() + 5000; Date.now() < end; await pause(20)) if (await check()) return;
  assert.fail(`not in time: ${words}`);
}

// One browser with one cookie. `server.me` is the answer of /api/me, or null for a broken connection. `server.enrolls` is
// the answer after a link was used. `server.wait[path]` is a promise that an answer waits for.
async function withBrowser(run, { me = person(), channel = true } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext();
    const server = { me, enrolls: me, signedIn: true, sessions, wait: {} };
    await context.addInitScript(hasChannel => {
      if (!hasChannel) delete window.BroadcastChannel;
      window.streams = [];
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          Object.assign(this, { url, closed: false });
          window.streams.push(this);
        }

        close() { this.closed = true; }
      };
      // Keep the periodic checks available so tests can run them without waiting.
      window.everyMinute = [];
      window.refreshChats = [];
      const { setInterval: real } = window;
      window.setInterval = (callback, ms, ...rest) => {
        if (ms === 60000) window.everyMinute.push(callback);
        if (ms === 10000) window.refreshChats.push(callback);
        return real(callback, ms, ...rest);
      };
    }, channel);

    const open = async (url = `${origin}/#s=rivet`) => {
      const page = await context.newPage();
      const tab = { page, asked: [], loads: 0 };
      await page.route(`${origin}/**`, async route => {
        const { pathname } = new URL(route.request().url());
        if (pathname === "/") tab.loads += 1;
        if (pathname.startsWith("/api/")) tab.asked.push(pathname);
        await server.wait[pathname];
        const answer = () => {
          if (pathname === server.firstFailure) {
            server.firstFailure = null;
            return null;
          }
          if (server.answers?.[pathname]) return server.answers[pathname];
          if (pathname === "/api/enroll") {
            Object.assign(server, { me: server.enrolls, signedIn: true });
            return { json: { ok: true } };
          }
          if (pathname === "/api/logout") {
            server.signedIn = false;
            // A server without the route says 404 before it looks at the cookie.
            if (server.me?.json.account) server.me = refused(401);
            return { json: { ok: true } };
          }
          if (pathname === "/api/me") return server.me;
          if (pathname === "/api/sessions") {
            return server.signedIn ? { json: { site: { name: "Example site" }, sessions: server.sessions } } : refused(401);
          }
          return undefined;
        };
        const given = answer();
        // The page can be gone before a slow answer.
        if (given === null) return route.abort().catch(() => {});
        return (given ? route.fulfill(given) : serveApp(route, pathname)).catch(() => {});
      });
      tab.count = path => tab.asked.filter(item => item === path).length;
      tab.connected = () => until(() => page.evaluate(() => window.streams.some(stream => !stream.closed)), "the stream");
      tab.focus = () => page.evaluate(() => { window.dispatchEvent(new Event("focus")); });
      tab.status = () => page.locator("body").textContent();
      // What the person leaves in the tab: a half message, a room post and the order of the mailboxes.
      tab.leaveTraces = async () => {
        await page.locator("#message").fill("Half a thought");
        await page.evaluate(async post => {
          sessionStorage.setItem(post, "[]");
          localStorage.setItem((await import("/core/me.js")).PAIR_ORDER, "[]");
        }, POST);
      };
      tab.traces = () => page.evaluate(async post => [document.getElementById("message").value, sessionStorage.getItem(post),
        localStorage.getItem((await import("/core/me.js")).PAIR_ORDER)], POST);
      tab.emptied = async words => {
        await until(() => tab.loads === 2, `${words}: the page loads again`);
        await page.waitForLoadState();
        // A question to the page fails while the next one takes its place.
        await until(async () => (await tab.traces().catch(() => ["not yet"])).every(value => !value), `${words}: nothing is left`);
      };
      tab.untouched = async words => {
        await pause(200);
        assert.equal(tab.loads, 1, words);
        assert.deepEqual(await tab.traces(), ["Half a thought", "[]", "[]"], words);
      };
      await page.goto(url);
      return tab;
    };
    await run({ server, open });
  } finally {
    await browser.close();
  }
}

async function signOut({ page }) {
  await page.locator("#rail-settings").click();
  const sections = page.getByRole("navigation", { name: "Settings sections" });
  if (await sections.isVisible()) await sections.getByRole("button", { name: "Devices", exact: true }).click();
  const here = page.locator("#settings-dialog .dv").first();
  await here.getByRole("button", { name: "Sign out", exact: true }).click();
  await here.locator(".ask").getByRole("button", { name: "Sign out", exact: true }).click();
}

test("no other request leaves before the answer of /api/me", async () => {
  for (const [url, before] of [[undefined, []], [link(), ["/api/enroll"]]]) {
    await withBrowser(async ({ server, open }) => {
      let answer;
      server.wait["/api/me"] = new Promise(resolve => { answer = resolve; });
      const tab = await open(url);
      // The person looks at another tab and comes back, then closes and opens the list of chats.
      const comeBack = () => tab.page.evaluate(() => {
        document.dispatchEvent(new Event("visibilitychange"));
        for (let press = 0; press < 2; press += 1) document.getElementById("open-sessions").click();
      });
      if (url) {
        const button = tab.page.getByRole("button", { name: "Sign in" });
        await button.waitFor();
        await comeBack();
        await pause(200);
        assert.deepEqual(tab.asked, []);
        await button.click();
      }
      await until(() => tab.count("/api/me"), "the first question");
      await comeBack();
      await pause(200);
      assert.deepEqual(tab.asked, [...before, "/api/me"]);
      answer();
      await tab.connected();
      assert.equal(tab.asked[before.length + 1], "/api/sessions");
    });
  }
});

test("a refused person gets the sign-in screen, and a server without the route gives the page of today", async () => {
  await withBrowser(async ({ open }) => {
    const tab = await open();
    await until(async () => (await tab.status()).includes("Access required"), "the sign-in screen");
    // This server has no passkeys. The page asks for them once, and only after the refusal.
    assert.deepEqual(tab.asked, ["/api/me", "/api/passkey/options"]);
  }, { me: refused(401) });
  for (const [name, me] of NOT_BUILT) {
    await withBrowser(async ({ open }) => {
      const tab = await open();
      await tab.connected();
      assert.ok(await tab.page.evaluate(async () => (await import("/core/me.js")).can("administer")), name);
    }, { me });
  }
});

test("startup recovers from a failed request without reloading", async () => {
  for (const path of ["/api/me", "/api/sessions"]) {
    await withBrowser(async ({ server, open }) => {
      server.firstFailure = path;
      const tab = await open();
      await tab.page.locator("#notice").waitFor({ state: "visible" });
      await tab.connected();
      assert.equal(tab.loads, 1, path);
      assert.equal(await tab.page.locator("#notice").isVisible(), false, path);
    });
  }
});

test("on focus another identity empties the page, and anything else changes nothing", async () => {
  const cases = [
    ["another account", person({ account: "moss" }), true],
    ["another role", person({ role: "viewer", capabilities: ["read"] }), true],
    ["another revision", person({ revision: 2 }), true],
    ["signed out", refused(401), true],
    ["the same one", person(), false],
    ["no connection", null, false],
    ["a broken server", refused(500), false],
    ...NOT_BUILT.map(([name, answer]) => [name, answer, false]),
  ];
  for (const [name, answer, ends] of cases) {
    await withBrowser(async ({ server, open }) => {
      const tab = await open();
      await tab.connected();
      await tab.leaveTraces();
      const before = tab.count("/api/me");
      server.me = answer;
      await tab.focus();
      await until(() => tab.count("/api/me") > before, `${name}: the question`);
      if (ends) await tab.emptied(name);
      else await tab.untouched(name);
    });
  }
});

test("an answer from before an edit of the page still ends another identity", async () => {
  for (const [name, answer] of [["another account", person({ account: "moss" })], ["signed out", refused(401)]]) {
    await withBrowser(async ({ server, open }) => {
      const tab = await open();
      await tab.connected();
      await tab.leaveTraces();
      const before = tab.count("/api/me");
      let release;
      server.wait["/api/me"] = new Promise(resolve => { release = resolve; });
      server.me = answer;
      await tab.page.evaluate(async () => {
        const { refreshMe, setMe } = await import("/core/me.js");
        const { getState } = await import("/core/store.js");
        void refreshMe();
        setMe({ ...getState().me, passkeys: [] });
      });
      await until(() => tab.count("/api/me") > before, `${name}: the question`);
      release();
      await tab.emptied(name);
    });
  }
});

test("a signed-in page with no chat still ends on a 401", async () => {
  await withBrowser(async ({ server, open }) => {
    server.sessions = [];
    const tab = await open(`${origin}/`);
    await until(() => tab.count("/api/sessions"), "the list");
    await pause(200);
    server.me = refused(401);
    await tab.focus();
    await until(() => tab.loads === 2, "the page loads again");
  });
});

test("a refused chat-list refresh closes an open message when no chat is selected", async () => {
  const title = "A note";
  const body = "Some words for later.";
  await withBrowser(async ({ server, open }) => {
    server.sessions = [];
    server.answers = {
      "/api/mail": { json: { pairs: [{ id: "desk", label: "Desk" }] } },
      "/api/mail/list": { json: { rows: [{ id: "note", title }] } },
      "/api/mail/item": { json: { title, body } },
      "/api/passkey/options": { json: { purpose: "sign-in", canonical_origin: origin } },
    };
    const { page } = await open(`${origin}/`);
    await page.getByRole("button", { name: "Mail", exact: true }).click();
    await page.getByRole("button", { name: title }).click();
    const message = page.getByText(body);
    await message.waitFor({ state: "visible" });

    server.signedIn = false;
    server.me = refused(401);
    await page.evaluate(() => Promise.all(window.refreshChats.map(refresh => refresh())));
    await page.getByRole("button", { name: "Sign in with a passkey" }).waitFor({ state: "visible" });
    assert.equal(await message.count(), 0);
  }, { me: person({ mode: "passkey", mail: [{ id: "desk", label: "Desk" }] }) });
});

test("a sign-out in one tab empties the other one", async () => {
  const cases = [
    ["with a channel", {}],
    ["with a channel, on a server without /api/me", { me: refused(404) }],
    ["without a channel, on focus", { channel: false }],
  ];
  for (const [name, options] of cases) {
    await withBrowser(async ({ open }) => {
      const other = await open();
      await other.connected();
      await other.leaveTraces();
      const tab = await open();
      await tab.connected();
      await signOut(tab);
      await tab.emptied(`${name}, the tab itself`);
      if (options.channel === false) await other.focus();
      await other.emptied(name);
      await until(async () => (await other.status()).includes("Access required"), `${name}: the sign-in screen`);
    }, options);
  }
});

test("a link used in one tab empties the other one only for another person", async () => {
  for (const [name, enrolls, ends] of [["another person", person({ account: "moss" }), true], ["the same person", person(), false]]) {
    await withBrowser(async ({ server, open }) => {
      const other = await open();
      await other.connected();
      await other.page.locator("#message").fill("Half a thought");
      server.enrolls = enrolls;
      const before = other.count("/api/me");
      const tab = await open(link());
      await tab.page.getByRole("button", { name: "Sign in" }).click();
      await tab.connected();
      await until(() => other.count("/api/me") > before, `${name}: the question`);
      if (ends) return other.emptied(name);
      await pause(200);
      assert.equal(other.loads, 1, name);
      return assert.equal(await other.page.locator("#message").inputValue(), "Half a thought", name);
    });
  }
});

test("a tab that starts again under another person has no room post of the one before", async () => {
  await withBrowser(async ({ server, open }) => {
    const tab = await open();
    await tab.connected();
    const post = () => tab.page.evaluate(name => sessionStorage.getItem(name), POST);
    await tab.leaveTraces();
    await tab.page.reload();
    await tab.connected();
    assert.equal(await post(), "[]", "the same person keeps it");
    server.me = person({ account: "moss" });
    await tab.page.reload();
    await tab.connected();
    assert.equal(await post(), null);
  });
});

test("an event that comes after the end of the identity is dropped", async () => {
  await withBrowser(async ({ server, open }) => {
    const tab = await open();
    await tab.connected();
    server.me = person({ account: "moss" });
    // The page stays as it is at the end of the identity, because the next one does not come.
    let load;
    server.wait["/"] = new Promise(resolve => { load = resolve; });
    const found = await tab.page.evaluate(async () => {
      const stream = window.streams.at(-1);
      const say = text => stream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify({
        status: "Connected", send: true, generation: "demo", pending: [],
        events: [{ id: text, kind: "message", role: "assistant", text, timestamp: Date.now() / 1000 }],
      }) }));
      const shown = () => document.getElementById("events").textContent;
      const wait = async done => {
        for (let turn = 0; turn < 400 && !done(); turn += 1) await new Promise(resolve => { setTimeout(resolve, 10); });
      };
      say("Early words");
      await wait(() => shown().includes("Early words"));
      const early = shown().includes("Early words");
      window.dispatchEvent(new Event("focus"));
      await wait(() => stream.closed);
      say("Late words");
      // The page would connect again when it comes back into view.
      window.dispatchEvent(new Event("online"));
      return { early, closed: stream.closed, left: /Early words|Late words/.test(shown()),
        open: window.streams.filter(({ closed }) => !closed).length };
    });
    load();
    assert.deepEqual(found, { early: true, closed: true, left: false, open: 0 });
  });
});

test("once a minute the page asks again, but only while the mail is open", async () => {
  await withBrowser(async ({ open }) => {
    const tab = await open();
    await tab.connected();
    const minute = () => tab.page.evaluate(() => { for (const callback of window.everyMinute) callback(); });
    const before = tab.count("/api/me");
    await minute();
    await pause(200);
    assert.equal(tab.count("/api/me"), before);
    await tab.page.evaluate(async () => (await import("/core/view.js")).openView("mail"));
    await minute();
    await until(() => tab.count("/api/me") > before, "the question");
  }, { me: person({ mail: [{ id: "desk", label: "Desk" }] }) });
});

test("typed chat and room drafts stay when tab storage is empty, and go on sign-out or another person", async () => {
  const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
  const savedDrafts = page => page.evaluate(() => Object.keys(localStorage).filter(name => name.includes("draft")));
  const seed = async (server, open) => {
    server.sessions = [...sessions, desk];
    const tab = await open(`${origin}/#s=rivet`);
    await tab.connected();
    await tab.page.locator("#message").fill("Half for Rivet");
    await tab.page.evaluate(() => {
      localStorage.setItem("parlor-room-text-size", "large");
      location.hash = "s=desk";
    });
    await tab.page.locator(".room .composer textarea").fill("Half for Desk");
    return tab;
  };

  await withBrowser(async ({ server, open }) => {
    const first = await seed(server, open);
    await first.page.close();
    const reopened = await open(`${origin}/#s=rivet`);
    await reopened.connected();
    assert.equal(await reopened.page.locator("#message").inputValue(), "Half for Rivet");
    await reopened.page.evaluate(() => { location.hash = "s=desk"; });
    await until(() => reopened.page.evaluate(() => document.querySelector(".room .composer textarea")?.value === "Half for Desk"), "room draft");
  });

  for (const [name, leave] of [
    ["sign-out", async ({ tab }) => {
      await signOut(tab);
      await tab.emptied("sign-out");
      return tab;
    }],
    ["signed out elsewhere", async ({ server, open, tab }) => {
      await tab.page.close();
      server.me = refused(401);
      server.signedIn = false;
      const next = await open(`${origin}/#s=rivet`);
      await until(async () => (await next.status()).includes("Access required"), "sign-in screen");
      return next;
    }],
    ["another person", async ({ server, open, tab }) => {
      await tab.page.close();
      server.me = person({ account: "moss" });
      const next = await open(`${origin}/#s=rivet`);
      await next.connected();
      return next;
    }],
  ]) {
    await withBrowser(async ({ server, open }) => {
      const tab = await seed(server, open);
      const after = await leave({ server, open, tab });
      assert.deepEqual(await savedDrafts(after.page), [], name);
      assert.equal(await after.page.locator("#message").inputValue(), "", name);
      assert.equal(await after.page.evaluate(() => localStorage.getItem("parlor-room-text-size")), "large", name);
    });
  }
});
