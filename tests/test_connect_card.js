// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The card "New device wants to connect" above the chat list. The test plays the server and `navigator.credentials`, and no
// request leaves it. All people, devices and numbers are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const encode = text => Buffer.from(text).toString("base64url");
const TOUCH = { status: 401, json: { error: "touch_needed", publicKey: {
  challenge: encode("value"), rpId: "localhost", userVerification: "required",
  allowCredentials: [{ type: "public-key", id: encode("value") }],
} } };
const CAPABILITIES = { owner: ["read", "write", "administer"], operator: ["read", "write"], viewer: ["read"] };
const person = (role = "owner", mode = "passkey") => ({
  account: "kite", label: "Kite", role, revision: 1, capabilities: CAPABILITIES[role], mail: [], devices: [], passkeys: [], mode,
});
const KITE = { id: "kite", label: "Kite" };
const THREE = [KITE, { id: "moss", label: "Moss" }, { id: "scout", label: "Scout" }];
const PC = { id: "0000000000000001", kind: "computer", name: "Windows PC", age_seconds: 8, expires_in: 172, choices: ["19", "47", "62", "83"] };
const TABLET = { id: "0000000000000002", kind: "tablet", name: null, age_seconds: 70, expires_in: 110, choices: ["11", "25", "38", "90"] };
const agentOf = label => ({ id: `claude-${label.toLowerCase()}`, label, program: "claude", folder: "~/work", handle: label.toLowerCase(),
  state: "asks", running: true, can_write: true, can_wake: true, why: null, write: false, wake: false, since: 1766412000 });
const refuse = (status, error) => ({ status, json: { error } });
const QUARRY = { id: "quarry", label: "Quarry", kind: "room", form: "group", room_kind: "local" };
const RIVET = { id: "rivet", label: "Rivet", provider: "claude", send: true };

async function until(check, words) {
  for (const end = Date.now() + 5000; !await check(); await new Promise(resolve => setTimeout(resolve, 30))) {
    assert.ok(Date.now() < end, words);
  }
}

// `approve` and `deny` are the answers of the two routes; an approval first asks for the touch. `server.hold` is a promise
// that the next lists wait for: what they say is of the moment when the page asked. With `opens` false the drawer of a phone
// stays closed, as a person finds it.
async function withPage(run, { me = person(), waiting = [PC], accounts = [KITE], agents = [], width = 1280,
  sessions = [QUARRY], hash = "", opens = true, approve = { json: { ok: true } }, deny = { json: { ok: true } } } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 740 } });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget { close() {} };
      window.sheets = [];
      const bytes = text => new TextEncoder().encode(text).buffer;
      const get = () => new Promise((resolve, reject) => {
        window.sheets.push({
          cancel: () => reject(new DOMException("Cancelled", "NotAllowedError")),
          press: () => resolve({ id: "value", rawId: bytes("value"), type: "public-key", response: {
            clientDataJSON: bytes("{}"), authenticatorData: bytes("data"), signature: bytes("signed"), userHandle: null,
          } }),
        });
      });
      Object.defineProperty(navigator, "credentials", { value: { get } });
    });
    const server = { waiting, accounts, agents, hold: null, asked: 0, agentsAsked: 0, approvals: [], denials: [] };
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/me") return route.fulfill({ json: me });
      if (pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions } });
      }
      if (pathname === "/api/agents") {
        server.agentsAsked += 1;
        return route.fulfill({ json: { agents: server.agents } });
      }
      if (pathname === "/api/connect/waiting") {
        const json = { waiting: server.waiting, accounts: server.accounts, default_account: server.accounts[0]?.id ?? null };
        const { hold } = server;
        server.asked += 1;
        await hold;
        // The page can be gone before a late answer.
        return route.fulfill({ json }).catch(() => {});
      }
      if (pathname === "/api/connect/approve") {
        const touched = Boolean(route.request().headers()["parlor-touch"]);
        server.approvals.push([route.request().postData(), touched]);
        return route.fulfill(touched ? approve : TOUCH);
      }
      if (pathname === "/api/connect/deny") {
        server.denials.push(route.request().postDataJSON());
        return route.fulfill(deny);
      }
      if (pathname.startsWith("/api/")) return route.fulfill(refuse(404, "none"));
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/${hash}`);
    await page.locator(`#session-list [data-session="${sessions[0].id}"]`).waitFor({ state: "attached" });
    const place = page.locator(width < 705 ? "#session-drawer" : "#session-rail");
    if (width < 705 && opens) await page.locator("#open-sessions").click();
    const readList = () => page.evaluate(async () => (await import("/sessions/ui-sessions.js")).refreshSessionSummaries());
    await run({
      page, server, place, readList,
      cards: place.locator(".connect-card"),
      cardOf: ({ id }) => place.locator(`.connect-card[data-request="${id}"]`),
      said: place.locator(".connect-said"),
      // The page skips a question while another one runs, so this reads the list until both parts asked again.
      refresh: async () => {
        const [asked, agentsAsked] = [server.asked, server.agentsAsked];
        await until(async () => {
          await readList();
          return server.asked > asked && server.agentsAsked > agentsAsked;
        }, "both parts ask again");
      },
      focus: () => page.evaluate(() => { window.dispatchEvent(new Event("focus")); }),
      // Answers the sheet with this number, from 0.
      sheet: async (number, action) => {
        await page.waitForFunction(count => window.sheets.length > count, number);
        await page.evaluate(([index, name]) => window.sheets[index][name](), [number, action]);
      },
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

const number = (card, text) => card.getByRole("button", { name: text, exact: true });
const notMe = card => card.getByRole("button", { name: "Not me" });

test("an owner sees a card for each request, with its numbers in the order given, and hears of it once", async () => {
  await withPage(async ({ page, server, cards, cardOf, refresh, readList, focus }) => {
    await cardOf(TABLET).waitFor();
    assert.equal(await cards.count(), 2);
    for (const [row, device] of [[PC, /Windows PC.*8 seconds ago/], [TABLET, /New device.*1 minute ago/]]) {
      assert.deepEqual(await cardOf(row).getByRole("button").allTextContents(), [...row.choices, "Not me"]);
      assert.match(await cardOf(row).locator(".connect-device").textContent(), device);
    }
    const announcer = page.locator(".connect-announcer");
    await announcer.filter({ hasText: "Windows PC" }).waitFor({ state: "attached" });
    await announcer.evaluate(node => {
      window.changes = 0;
      new MutationObserver(records => { window.changes += records.length; }).observe(node, { childList: true, characterData: true, subtree: true });
    });
    await refresh();
    await page.waitForTimeout(300);
    assert.equal(await page.evaluate(() => window.changes), 0, "the same cards are not read out again");

    const before = server.asked;
    await focus();
    await until(() => server.asked > before, "the page asks at focus");
    await page.waitForTimeout(200);
    await page.evaluate(() => Object.defineProperty(document, "hidden", { configurable: true, get: () => true }));
    const hidden = server.asked;
    await focus();
    await readList();
    await page.waitForTimeout(200);
    assert.equal(server.asked, hidden, "a hidden page asks nothing");
    assert.deepEqual([server.approvals, server.denials], [[], []], "nothing is answered without a press");
  }, { waiting: [PC, TABLET] });
});

test("an operator, a viewer and an owner in link mode ask nothing and see nothing", async () => {
  for (const me of [person("operator"), person("viewer"), person("owner", "link")]) {
    await withPage(async ({ page, server, readList, focus }) => {
      await readList();
      await focus();
      await page.waitForTimeout(300);
      assert.deepEqual([server.asked, await page.locator(".connect-card").count()], [0, 0], `${me.role}, ${me.mode}`);
    }, { me });
  }
});

test("each answer of an approval has its words, and the card stays only while the request can still be answered", async () => {
  // The name, the answer after the touch, the words, and whether the card stays. The list still holds each request.
  const cases = [
    ["approved", { json: { ok: true } }, /can now make its passkey/, false],
    ["wrong_number", refuse(409, "wrong_number"), /not the number.*Connect again/, false],
    ["unknown_request", refuse(404, "unknown_request"), /request is gone/, false],
    ["history_full", refuse(409, "history_full"), /list of what you gave.*is full/, false],
    ["passkeys_full", refuse(409, "passkeys_full"), /no room for another passkey/, false],
    ["account_off", refuse(409, "account_off"), /turned off/, false],
    ["connect_closed", refuse(429, "connect_closed"), /Too many tries in this hour.*one-time link/, true],
    ["a refused touch", refuse(401, "Touch was refused"), /passkey was not accepted/, true],
    ["a failure", refuse(500, "broken"), /Try again/, true],
  ];
  for (const [name, approve, words, stays] of cases) {
    await withPage(async ({ cardOf, said, sheet, refresh }) => {
      const card = cardOf(PC);
      await number(card, "47").click();
      await sheet(0, "press");
      await said.waitFor();
      assert.match(await said.textContent(), words, name);
      await refresh();
      assert.equal(await card.count(), stays ? 1 : 0, name);
    }, { approve });
  }
});

test("a cancelled touch says nothing, and the card can be used again", async () => {
  await withPage(async ({ server, cardOf, said, sheet }) => {
    const card = cardOf(PC);
    await number(card, "47").click();
    await sheet(0, "cancel");
    await until(async () => await card.locator("[aria-disabled]").count() === 0, "the buttons are on again");
    assert.equal(await said.count(), 0);
    assert.equal(server.approvals.length, 1);
    await number(card, "62").click();
    await sheet(1, "press");
    await card.waitFor({ state: "detached" });
  });
});

test("a double tap sends once, all buttons are off meanwhile, and the body is the same after the touch", async () => {
  await withPage(async ({ page, server, cardOf, sheet, refresh }) => {
    const card = cardOf(PC);
    await number(card, "47").evaluate(node => { node.click(); node.click(); });
    await page.waitForFunction(() => window.sheets.length === 1);
    assert.match(await page.locator("#touch-title").textContent(), /connect Windows PC \(47\)$/);
    assert.equal(await card.locator('button[aria-disabled="true"]').count(), 5);
    // The open dialog covers the card, so these presses go straight to the buttons.
    for (const text of ["62", "Not me"]) await card.locator("button", { hasText: text }).evaluate(node => node.click());
    // The list changes while the sheet is open.
    server.accounts = THREE.slice(1);
    await refresh();
    await sheet(0, "press");
    await card.waitFor({ state: "detached" });
    assert.deepEqual(server.approvals.map(([, touched]) => touched), [false, true]);
    assert.equal(server.approvals[0][0], server.approvals[1][0]);
    assert.deepEqual(JSON.parse(server.approvals[0][0]), { id: PC.id, number: "47", account: "kite" });
    assert.deepEqual(server.denials, []);
  });
});

test("the account is a choice only when there are several, and the dialog names one that is not the user's own", async () => {
  for (const [accounts, choose, title] of [
    [[KITE], null, /connect Windows PC \(47\)$/],
    [THREE, null, /connect Windows PC \(47\)$/],
    [THREE, "moss", /connect Windows PC \(47\).*Moss/],
  ]) {
    await withPage(async ({ page, server, cardOf, sheet, refresh }) => {
      const name = `${accounts.length}, ${choose}`;
      const card = cardOf(PC);
      await card.waitFor();
      const select = card.getByRole("combobox");
      assert.equal(await select.count(), accounts.length > 1 ? 1 : 0, name);
      if (accounts.length > 1) {
        assert.equal(await select.inputValue(), "kite", name);
        assert.deepEqual(await select.locator("option").allTextContents(), ["Kite", "Moss", "Scout"]);
      }
      if (choose) {
        await select.selectOption(choose);
        await refresh();
        assert.equal(await select.inputValue(), choose, "a refresh keeps the choice");
      }
      await number(card, "47").click();
      await page.waitForFunction(() => window.sheets.length === 1);
      assert.match(await page.locator("#touch-title").textContent(), title, name);
      await sheet(0, "press");
      await card.waitFor({ state: "detached" });
      assert.equal(JSON.parse(server.approvals[1][0]).account, choose ?? "kite", name);
    }, { accounts });
  }
});

test("markup in a device word stays text, in the card and in the dialog", async () => {
  const name = "<b>PC</b><img src=x>";
  await withPage(async ({ page, cardOf }) => {
    const card = cardOf(PC);
    assert.ok((await card.locator(".connect-device").textContent()).includes(name));
    await number(card, "47").click();
    await page.waitForFunction(() => window.sheets.length === 1);
    assert.ok((await page.locator("#touch-title").textContent()).includes(name));
    assert.equal(await page.locator(".connect-card :is(b, img), dialog :is(#touch-title b, #touch-title img)").count(), 0);
  }, { waiting: [{ ...PC, name }] });
});

test("the connect cards stand above the join cards, also after a refresh of both", async () => {
  await withPage(async ({ page, server, cards, refresh }) => {
    const order = selector => page.locator(selector).locator(".connect-card, .join-card, .session-button")
      .evaluateAll(nodes => nodes.map(node => node.classList[0]));
    const expect = async (connect, join, words) => {
      const wanted = [...Array(connect).fill("connect-card"), ...Array(join).fill("join-card"), "session-button"];
      for (const selector of ["#session-rail", "#session-drawer"]) {
        await until(async () => (await order(selector)).length === wanted.length, `${words}: ${selector}`);
        assert.deepEqual(await order(selector), wanted, `${words}: ${selector}`);
      }
    };
    await cards.first().waitFor();
    await expect(1, 1, "at the start");
    server.agents = [agentOf("Rivet"), agentOf("Juniper")];
    await refresh();
    await expect(1, 2, "a new agent");
    server.waiting = [PC, TABLET];
    await refresh();
    await expect(2, 2, "a new device");
    server.waiting = [];
    await refresh();
    await expect(0, 2, "no device");
    server.waiting = [TABLET];
    await refresh();
    await expect(1, 2, "a device again");
  }, { agents: [agentOf("Rivet")] });
});

test("Not me takes the card away at once without a touch, and a late list does not bring it back", async () => {
  await withPage(async ({ page, server, cards, cardOf, readList }) => {
    await cardOf(PC).waitFor();
    await until(async () => {
      await readList();
      return server.asked > 1;
    }, "the first questions are over");
    await page.waitForTimeout(200);
    let release;
    server.hold = new Promise(resolve => { release = resolve; });
    const before = server.asked;
    await readList();
    await until(() => server.asked > before, "a list is on its way");
    server.hold = null;
    server.waiting = [TABLET];
    await notMe(cardOf(PC)).click();
    await cardOf(PC).waitFor({ state: "detached" });
    release();
    await page.waitForTimeout(300);
    assert.equal(await cardOf(PC).count(), 0);
    assert.equal(await cards.count(), 1, "the other card stays");
    assert.deepEqual(server.denials, [{ id: PC.id }]);
    assert.equal(await page.evaluate(() => window.sheets.length), 0);
  }, { waiting: [PC, TABLET] });
});

test("a Not me that the server did not take brings the card back with a line", async () => {
  await withPage(async ({ cardOf, said }) => {
    await notMe(cardOf(PC)).click();
    await said.waitFor();
    await cardOf(PC).waitFor();
  }, { deny: refuse(500, "broken") });
});

test("a phone with a chat open shows a waiting device and opens its numbers in one press", async () => {
  for (const [name, options] of [
    ["the only chat, a room", {}],
    ["the only chat, an agent", { sessions: [RIVET] }],
    ["a bookmark of one of two chats", { sessions: [QUARRY, RIVET], hash: "#s=rivet" }],
    ["a request already waits when the bookmark opens", { sessions: [QUARRY, RIVET], hash: "#s=rivet", waiting: [PC] }],
    ["a search was left in the drawer", { searched: true }],
    ["the request expires while the button has focus", { expires: true }],
  ]) {
    const { searched, expires, waiting = [], ...site } = options;
    await withPage(async ({ page, server, cardOf, refresh }) => {
      const button = page.getByRole("button", { name: /wants to connect/ });
      const drawer = page.getByRole("dialog", { name: "Chats" });
      const chats = page.getByRole("button", { name: "Chats", exact: true });
      const close = drawer.getByRole("button", { name: "Close", exact: true });
      if (searched) {
        await chats.click();
        await drawer.getByRole("searchbox").fill("value");
        await close.click();
      }
      if (!waiting.length) {
        await refresh();
        assert.equal(await button.count(), 0, `${name}: nothing waits`);
        server.waiting = [PC];
        await refresh();
      }
      await button.waitFor({ timeout: 5000 });
      assert.equal(await drawer.isVisible(), false, name);
      const [top, chat] = [await button.boundingBox(), await page.locator(".conversation").boundingBox()];
      assert.ok(top.height >= 44 && top.x >= 0 && top.x + top.width <= 390, `${name}: room for a finger`);
      assert.ok(top.y >= 0 && top.y + top.height <= chat.y && chat.y + chat.height <= 740, `${name}: it covers nothing`);
      if (expires) {
        await button.focus();
        server.waiting = [];
        await refresh();
        await button.waitFor({ state: "hidden" });
        assert.equal(await chats.evaluate(node => node === document.activeElement), true, name);
        return;
      }
      await button.click();
      await number(cardOf(PC), "47").waitFor();
      await notMe(cardOf(PC)).click();
      await cardOf(PC).waitFor({ state: "detached" });
      await close.click();
      await until(async () => await button.count() === 0, `${name}: the button goes with the request`);
    }, { width: 390, waiting, opens: false, ...site });
  }
});

test("the button above the chat is not there when the card is in sight or the person may not approve", async () => {
  for (const [name, options, card] of [
    ["a phone on its list", { width: 390, sessions: [QUARRY, RIVET] }, true],
    ["a wide page", { width: 1280 }, true],
    ["an operator", { width: 390, me: person("operator") }, false],
  ]) {
    await withPage(async ({ page, readList }) => {
      const inRail = page.locator("#session-rail .connect-card");
      if (card) await inRail.waitFor();
      await readList();
      await page.waitForTimeout(200);
      assert.equal(await inRail.count(), card ? 1 : 0, name);
      assert.equal(await page.getByRole("button", { name: /wants to connect/ }).count(), 0, name);
    }, { opens: false, ...options });
  }
});

test("at 390 px the four numbers stand in one line, and each button has room for a finger", async () => {
  await withPage(async ({ page, cardOf }) => {
    const card = cardOf(PC);
    await card.waitFor();
    const boxes = [];
    for (const button of await card.getByRole("button").all()) boxes.push(await button.boundingBox());
    assert.equal(boxes.length, 5);
    for (const { x, width, height } of boxes) {
      assert.ok(width >= 44 && height >= 44 && x >= 0 && x + width <= 390, `${x}, ${width} x ${height}`);
    }
    assert.equal(new Set(boxes.slice(0, 4).map(({ y }) => y)).size, 1);
    assert.ok(await page.locator(".drawer-panel").evaluate(node => node.scrollWidth <= node.clientWidth), "nothing scrolls sideways");
  }, { width: 390, accounts: THREE });
});
