// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The usage ring of a one-on-one chat and the sheet behind it. tests/test_usage_api.py has the server. Every number is
// invented, and no request leaves the test.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const now = Math.floor(Date.now() / 1000);
const week = (used, extra = {}) => ({ label: "All models", window: "week", used, resets_at: now + 3 * 86400, ...extra });
const family = (meters, read_at = now) => ({ read_at, meters });
const sessions = [{ id: "moss", label: "Moss", provider: "claude", kind: "session", send: true },
  { id: "rivet", label: "Rivet", provider: "codex", kind: "session", send: true },
  { id: "pebble", label: "Pebble", provider: "claude", kind: "session", send: false,
    host: { id: "h1", label: "Bench", state: "connected" } },
  { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }];

// `me` is the answer of /api/me. Without it the server has no such route, and the page is an owner's.
async function withPage(run, families, { hash = "#s=moss", width = 390, status = 200, me = null } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 740 }, locale: "en-US" });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() { super(); window.testStream = this; }
        close() {}
      };
      // What runs every 5 minutes, so that no test waits for it.
      window.everyFiveMinutes = [];
      const { setInterval: real } = window;
      window.setInterval = (callback, ms, ...rest) => {
        if (ms === 300000) window.everyFiveMinutes.push(callback);
        return real(callback, ms, ...rest);
      };
    });
    const server = { families, asked: 0 };
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions } });
      if (me && pathname === "/api/me") return route.fulfill({ json: me });
      if (pathname === "/api/usage") {
        server.asked += 1;
        return route.fulfill({ status, json: { families: server.families } });
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/${hash}`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    if (!me || me.capabilities.includes("write")) while (!server.asked) await page.waitForTimeout(20);
    await run({ page, server, ring: page.locator(".usage-ring"), sheet: page.locator(".usage-sheet[open]") });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

test("the ring has the first week of the family, its number, a level and a full target, and the dot is at the name", async () => {
  for (const [used, level] of [[0, "calm"], [80, "calm"], [81, "high"], [95, "high"], [96, "full"], [100, "full"]]) {
    await withPage(async ({ page, ring }) => {
      await ring.waitFor();
      assert.equal(await ring.getAttribute("data-level"), level, String(used));
      assert.equal(await ring.getAttribute("aria-label"), `Limits: ${used}% of the week used`);
      const [box, number, dot, name] = await Promise.all([ring, ring.locator(".usage-number"), page.locator("#status-dot"),
        page.locator("#session-title")].map(node => node.boundingBox()));
      assert.ok(box.width >= 44 && box.height >= 44, JSON.stringify(box));
      assert.equal(await ring.textContent(), String(used));
      assert.ok(number.width <= 25, "inside the ring");
      for (const [at, size] of [["x", "width"], ["y", "height"]]) {
        assert.ok(Math.abs(box[at] + box[size] / 2 - number[at] - number[size] / 2) <= 1, "one middle");
      }
      assert.ok(dot.x + dot.width <= name.x && name.x - dot.x - dot.width <= 12, "at the name");
    }, { claude: family([{ label: "5 hours", window: "5h", used: 95, resets_at: null }, week(used), week(99)]) });
  }
  await withPage(async ({ ring, sheet }) => {
    assert.equal(await ring.getAttribute("data-level"), "full", "the 5 hours are nearly used up");
    assert.equal(await ring.getAttribute("aria-label"), "Limits: 30% of the week used. 5 hours: 96% used");
    await ring.click();
    assert.deepEqual(await sheet.locator(".usage-meter").evaluateAll(rows => rows.map(row => row.dataset.level)), ["calm", "full"]);
  }, { claude: family([week(30), { label: "5 hours", window: "5h", used: 96, resets_at: null }]) });
});

test("without a limit of the week the ring has the first meter and names it, and the sheet opens", async () => {
  for (const [used, level] of [[30, "calm"], [96, "full"]]) {
    await withPage(async ({ ring, sheet }) => {
      await ring.waitFor({ timeout: 5000 });
      assert.equal(await ring.textContent(), String(used));
      assert.equal(await ring.getAttribute("data-level"), level, String(used));
      assert.equal(await ring.getAttribute("aria-label"), `Limits: 5 hours: ${used}% used`);
      await ring.click();
      await sheet.waitFor();
      assert.deepEqual(await sheet.locator(".usage-label").allTextContents(), ["5 hours"]);
    }, { claude: family([{ label: "5 hours", window: "5h", used, resets_at: null }]) });
  }
});

test("no file, no such family, no meters, a refusal, a room and a remote chat give no ring, and the dot stays", async () => {
  for (const [families, options] of [[{}], [{ gemini: family([week(5)]) }], [{ claude: family([]) }], [{ claude: family([week(5)]) }, { status: 500 }]]) {
    await withPage(async ({ page, ring }) => {
      await page.waitForTimeout(100);
      assert.equal(await ring.count(), 0);
      assert.equal(await page.locator("#status-dot").isVisible(), true);
    }, families, options);
  }
  await withPage(async ({ page, ring }) => {
    await page.locator(".room").waitFor();
    assert.equal(await ring.count(), 0);
    await page.evaluate(() => { location.hash = "#s=rivet"; });
    await page.getByRole("button", { name: "Limits: 12% of the week used" }).waitFor();
  }, { claude: family([week(5)]), codex: family([week(12)]) }, { hash: "#s=desk" });
  // The remote chat and the local one have the same family. The ring of the local chat shows that the numbers are here.
  await withPage(async ({ page, ring }) => {
    const local = page.getByRole("button", { name: "Limits: 5% of the week used" });
    await local.waitFor();
    await page.evaluate(() => { location.hash = "#s=pebble"; });
    await page.locator("#session-title", { hasText: "Pebble" }).waitFor();
    await page.waitForTimeout(100);
    assert.equal(await ring.count(), 0, "a chat from another computer");
    await page.evaluate(() => { location.hash = "#s=moss"; });
    await local.waitFor();
  }, { claude: family([week(5)]) });
});

test("the page asks for the numbers at the start and every 5 minutes only for a user who may write", async () => {
  for (const [role, capabilities, asks] of [["viewer", ["read"], 0], ["operator", ["read", "write"], 1],
    ["owner", ["read", "write", "administer"], 1]]) {
    await withPage(async ({ page, server, ring }) => {
      await page.waitForFunction(() => window.everyFiveMinutes.length);
      await page.waitForTimeout(100);
      assert.equal(server.asked, asks, `${role}: at the start`);
      await page.evaluate(() => { for (const callback of window.everyFiveMinutes) callback(); });
      await page.waitForTimeout(100);
      assert.equal(server.asked, asks * 2, `${role}: after 5 minutes`);
      assert.equal(await ring.count(), asks, role);
    }, { claude: family([week(5)]) }, { me: { account: "kite", label: "Kite", role, revision: 1, capabilities, mail: [], devices: [] } });
  }
});

for (const width of [360, 1280]) {
  test(`at ${width} px a press opens the sheet with a row for each meter, and it closes`, async () => {
    await withPage(async ({ page, server, ring, sheet }) => {
      await ring.waitFor();
      server.families = { claude: family([week(77), { label: "Fable", window: "week", used: 97, resets_at: null }], now - 3 * 3600 - 60) };
      await ring.click();
      // The sheet asks for new numbers.
      await sheet.getByText("77% used").waitFor();
      assert.equal(await sheet.getByRole("heading").textContent(), "Limits");
      assert.deepEqual(await sheet.locator(".usage-label").allTextContents(), ["All models", "Fable"]);
      assert.deepEqual(await sheet.locator(".usage-meter").evaluateAll(rows => rows.map(row => row.dataset.level)), ["calm", "full"]);
      assert.match(await sheet.locator(".usage-reset").first().textContent(), /^Resets [A-Z][a-z]+day \d+:\d\d\s[AP]M$/);
      assert.equal(await sheet.locator(".usage-age").textContent(), "Read 3 hours ago");
      const share = await sheet.locator(".usage-bar").first().evaluate(node =>
        parseFloat(getComputedStyle(node, "::before").width) / node.clientWidth);
      assert.ok(Math.abs(share - 0.77) < 0.02, String(share));
      const box = await sheet.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width && box.y >= 0, JSON.stringify(box));
      if (width === 360) assert.ok(Math.abs(box.y + box.height - 740) <= 1, "a sheet at the lower edge");
      await page.mouse.click(5, 5);
      await sheet.waitFor({ state: "detached" });
      assert.equal(await ring.evaluate(node => node === document.activeElement), true);
    }, { claude: family([week(76)]) }, { width });
  });
}

test("the one ring stands in the head on a phone and in the foot of the side menu on a wide page", async () => {
  await withPage(async ({ page, ring }) => {
    for (const [width, place] of [[390, ".topbar"], [705, ".rail-foot"], [1280, ".rail-foot"], [704, ".topbar"]]) {
      await page.setViewportSize({ width, height: 740 });
      await page.locator(`${place} .usage-ring`).waitFor();
      assert.equal(await ring.count(), 1, `${width} px`);
      if (place === ".rail-foot") {
        const [box, gear] = await Promise.all([ring, page.locator("#rail-settings")].map(node => node.boundingBox()));
        assert.ok(box.x + box.width <= gear.x + 4.5 && box.y >= 690, `beside the gear: ${JSON.stringify([box, gear])}`);
      }
      const dimensions = () => ring.evaluate(button => [
        button.getBoundingClientRect().width,
        parseFloat(getComputedStyle(button, "::before").width),
        parseFloat(getComputedStyle(button.firstElementChild).fontSize),
      ]);
      const normal = await dimensions();
      await page.locator("html").evaluate(root => { root.dataset.textSize = "extra-large"; });
      const enlarged = await dimensions();
      await page.locator("html").evaluate(root => { delete root.dataset.textSize; });
      const scale = place === ".rail-foot" ? 1.5 : 1;
      assert.deepEqual(enlarged, normal.map(size => size * scale), `${width} px at extra-large text`);
    }
  }, { claude: family([week(42)]) });
});

test("the words of a reset and of an age",async () => {
  await withPage(async ({ page }) => {
    const words = await page.evaluate(async () => {
      const { resetWords, ageWords } = await import("/usage/ring.js");
      const noon = new Date(2026, 10, 4, 12).getTime(); // A Wednesday.
      const at = (day, hour) => resetWords(new Date(2026, 10, day, hour).getTime() / 1000, noon).replace(/\s/g, " ");
      const age = hours => ageWords((noon - hours * 3600000) / 1000, noon);
      return [at(4, 21), at(7, 21), at(11, 21), at(4, 9), resetWords(null, noon), age(2), age(2.5), age(47), age(72)];
    });
    assert.deepEqual(words, ["Resets today 9:00 PM", "Resets Saturday 9:00 PM", "Resets November 11 9:00 PM",
      "Started again since this number was read", "", "", "Read 2 hours ago", "Read 47 hours ago", "Read 3 days ago"]);
  }, {});
});


test("a limit that has started again takes no color from the ring, and the ring says it is old", async () => {
  const over = now - 3600;
  const ahead = now + 3 * 86400;
  const hours = (used, resets_at) => ({ label: "5 hours", window: "5h", used, resets_at });
  const started = "Started again since this number was read";
  for (const [what, meters, level, mark, label] of [
    ["the week resets ahead", [week(96, { resets_at: ahead }), hours(30, null)], "full", null, "Limits: 96% of the week used"],
    ["the week has started again", [week(96, { resets_at: over }), hours(30, null)], "calm", "true",
      `Limits: 96% of the week used. ${started}`],
    ["the 5 hours reset ahead", [week(81), hours(96, ahead)], "full", null, "Limits: 81% of the week used. 5 hours: 96% used"],
    ["the 5 hours has started again", [week(81), hours(96, over)], "high", "true",
      `Limits: 81% of the week used. 5 hours: 96% used. ${started}`],
    ["the week has started again and the 5 hours are full", [week(96, { resets_at: over }), hours(96, ahead)], "full",
      "true", `Limits: 96% of the week used. 5 hours: 96% used. ${started}`],
    ["no limit of the week and the 5 hours has started again", [hours(96, over)], "calm", "true",
      `Limits: 5 hours: 96% used. ${started}`],
    // Two limits that have started again say it once.
    ["both limits have started again", [week(96, { resets_at: over }), hours(30, over)], "calm", "true",
      `Limits: 96% of the week used. ${started}`],
  ]) {
    await withPage(async ({ ring }) => {
      await ring.waitFor();
      assert.equal(await ring.getAttribute("data-level"), level, what);
      assert.equal(await ring.getAttribute("data-old"), mark, what);
      assert.equal(await ring.getAttribute("aria-label"), label, what);
    }, { claude: family(meters) });
  }
  // The mark stands on an old number alone, and the words of the ring say its age.
  await withPage(async ({ ring }) => {
    await ring.waitFor();
    assert.equal(await ring.getAttribute("data-level"), "calm");
    assert.equal(await ring.getAttribute("data-old"), "true");
    assert.equal(await ring.getAttribute("aria-label"), "Limits: 30% of the week used. Read 3 hours ago");
  }, { claude: family([week(30)], now - 3 * 3600) });
  // A limit whose reset has come but that the words never name leaves the ring as it is: its number is not the one in
  // the ring, so the ring is not old and says nothing of it.
  await withPage(async ({ ring }) => {
    await ring.waitFor();
    assert.equal(await ring.getAttribute("data-level"), "calm");
    assert.equal(await ring.getAttribute("data-old"), null);
    assert.equal(await ring.getAttribute("aria-label"), "Limits: 30% of the week used");
  }, { claude: family([week(30), hours(12, over)]) });
});

test("wide usage panel flips above the ring and stays clamped after resize", async () => {
  await withPage(async ({ page, ring, sheet }) => {
    await ring.click();
    await sheet.waitFor();
    let [anchor, box] = await Promise.all([ring.boundingBox(), sheet.boundingBox()]);
    assert.ok(box.y + box.height <= anchor.y, "panel flips above the low ring");
    await page.setViewportSize({ width: 720, height: 500 });
    await page.waitForFunction(() => {
      const r = document.querySelector('.usage-sheet').getBoundingClientRect();
      return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight;
    });
    assert.equal(await sheet.isVisible(), true);
    await page.keyboard.press('Escape');
    await sheet.waitFor({ state: 'detached' });
    assert.equal(await ring.evaluate(node => node === document.activeElement), true);
  }, { claude: family([week(42)]) }, { width: 1280 });
});

test("removing the open family closes the sheet and allows a fresh opening", async () => {
  await withPage(async ({ page, server, ring, sheet }) => {
    await ring.waitFor();
    await ring.click();
    await sheet.waitFor();
    server.families = {};
    await page.evaluate(async () => (await import('/usage/ring.js')).loadUsage());
    await sheet.waitFor({ state: 'detached' });
    server.families = { claude: family([week(42)]) };
    await page.evaluate(async () => (await import('/usage/ring.js')).loadUsage());
    await ring.waitFor();
    assert.equal(await sheet.count(), 0);
    await ring.click();
    await sheet.waitFor();
  }, { claude: family([week(40)]) });
});

test("wide usage panel text scales with the site text size", async () => {
  await withPage(async ({ page, ring, sheet }) => {
    await ring.click();
    const label = sheet.locator('.usage-label').first();
    assert.equal(await label.evaluate(node => getComputedStyle(node).fontSize), '14px');
    await page.evaluate(() => { document.documentElement.dataset.textSize = 'extra-large'; });
    assert.equal(await label.evaluate(node => getComputedStyle(node).fontSize), '21px');
  }, { claude: family([week(42)]) }, { width: 1280 });
});
