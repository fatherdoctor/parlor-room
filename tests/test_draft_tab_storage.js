// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The typed text of each chat over a reload of its tab. The server is answered here, and every name and text is invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const sessions = ["rivet", "moss"].map(id => ({ id, label: id, provider: "claude", kind: "session", send: true }));
const RIVET = "Half a thought\nand a second line";
const MOSS = "Another one";

async function until(check, words) {
  for (const end = Date.now() + 5000; Date.now() < end; await new Promise(resolve => { setTimeout(resolve, 20); })) {
    if (await check()) return;
  }
  assert.fail(`not in time: ${words}`);
}

async function openTab(browser) {
  const page = await browser.newPage();
  const server = { account: "kite", signedIn: true, sessions, loads: 0, sends: 0 };
  await page.addInitScript(() => {
    window.streams = [];
    window.EventSource = class extends EventTarget {
      constructor(url) {
        super();
        this.url = url;
        window.streams.push(this);
      }

      close() {}
    };
  });
  await page.route(`${origin}/**`, route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/") server.loads += 1;
    if (pathname === "/api/logout") {
      server.signedIn = false;
      return route.fulfill({ json: { ok: true } });
    }
    if (["/api/me", "/api/sessions"].includes(pathname) && !server.signedIn) {
      return route.fulfill({ status: 401, json: { error: "refused" } });
    }
    if (pathname === "/api/me") {
      return route.fulfill({ json: { account: server.account, label: "", role: "owner", revision: 1,
        capabilities: ["read", "write", "administer"], mail: [], devices: [] } });
    }
    if (pathname === "/api/sessions") return route.fulfill({ json: { site: {}, sessions: server.sessions } });
    if (pathname === "/api/send") {
      server.sends += 1;
      return route.fulfill({ json: { ok: true, delivery: "confirmed" } });
    }
    return serveApp(route, pathname);
  });
  const box = page.locator("#message");
  // Opens a chat and brings its first snapshot.
  const open = async id => {
    await page.evaluate(name => { window.location.hash = `s=${name}`; }, id);
    await page.waitForFunction(name => window.streams.at(-1)?.url.endsWith(`=${name}`), id);
    await page.evaluate(() => window.streams.at(-1).dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify({
      status: "Connected", send: true, generation: "demo", events: [], pending: [] }) })));
  };
  await page.goto(`${origin}/#s=moss`);
  return { page, server, box, open };
}

async function signOut({ page, server }) {
  await page.evaluate(() => { window.oldDocument = true; });
  await page.locator("#open-menu").click();
  await page.locator("#open-settings").click();
  const sections = page.getByRole("navigation", { name: "Settings sections" });
  if (await sections.isVisible()) await sections.getByRole("button", { name: "Devices", exact: true }).click();
  const here = page.locator("#settings-dialog .dv").first();
  await here.getByRole("button", { name: "Sign out", exact: true }).click();
  await here.locator(".ask").getByRole("button", { name: "Sign out", exact: true }).click();
  await until(() => server.loads === 2, "the page loads again");
  // "load" can still be that of the old page, and a reload into the pending navigation fails.
  await page.waitForFunction(() => !window.oldDocument);
  await page.waitForLoadState();
  server.signedIn = true;
}

// What happens after both texts are typed and before the reload, with the chat "rivet" open, and what the boxes hold then.
const cases = [
  ["both texts stay, each in its chat", () => {}, [RIVET, MOSS]],
  ["an emptied box stays empty", ({ box }) => box.fill(""), ["", MOSS]],
  ["a sent text does not come back", async ({ page, server }) => {
    await page.locator("#send").click();
    await until(() => server.sends === 1, "the send");
  }, ["", MOSS]],
  ["a chat that left the list and came back keeps its text", async ({ page, server }) => {
    const refresh = () => page.evaluate(async () => (await import("/sessions/ui-sessions.js")).refreshSessionSummaries());
    server.sessions = sessions.filter(row => row.id !== "moss");
    await refresh();
    server.sessions = sessions;
    await refresh();
  }, [RIVET, MOSS]],
  ["a sign-out clears both", signOut, ["", ""]],
  ["another person gets neither", ({ server }) => { server.account = "juniper"; }, ["", ""]],
];

for (const [name, act, expected] of cases) {
  test(name, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const tab = await openTab(browser);
      for (const [id, text] of [["moss", MOSS], ["rivet", RIVET]]) {
        await tab.open(id);
        await tab.box.fill(text);
      }
      await act(tab);
      await tab.page.reload();
      const found = [];
      for (const id of ["rivet", "moss"]) {
        await tab.open(id);
        found.push(await tab.box.inputValue());
      }
      assert.deepEqual(found, expected);
    } finally {
      await browser.close();
    }
  });
}
