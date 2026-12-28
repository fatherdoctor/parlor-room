// The session details model behind the row of facts under the message box, the line of a phone and the Connection
// details dialog, the menu, and the room view that draws the quiet row under the message bar. One test measures the
// page and runs only with Playwright and Chromium (CHROMIUM_PATH names a system browser).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");

const load = () => import(pathToFileURL(path.join(__dirname, "../parlor_room/web/menu/session-details.js")).href);

const full = {
  project: "demo-project", branch: "feature/example", model: "example-model-1", effort: "high",
  permission_mode: "ask every time",
};
const providers = ["claude", "codex", "gemini"];
const chipKeys = chips => chips.map(chip => chip.key);

test("every provider gets the same chips in the same order when it gives the same details", async () => {
  const { contextChips } = await load();
  const layouts = providers.map(provider => contextChips(
    { id: provider, label: provider, provider, send: true }, { connection: "connected", context: full }));
  for (const chips of layouts) {
    assert.deepEqual(chipKeys(chips), ["project", "branch", "model", "effort", "permission_mode"]);
    assert.deepEqual(chips.map(chip => chip.label), ["Project", "Branch", "Model", "Effort", "Permissions"]);
  }
  assert.deepEqual(layouts[1], layouts[0]);
  assert.deepEqual(layouts[2], layouts[0]);
});

test("a detail appears only when the provider gives it, and none says the connection: the dot does", async () => {
  const { contextChips } = await load();
  const session = { id: "s", label: "S", provider: "gemini", send: true };
  assert.deepEqual(contextChips(session, { connection: "connected", context: { connection: "Connected" } }), []);
  assert.deepEqual(chipKeys(contextChips(session, { connection: "connected", context: { model: "m", branch: "b" } })),
    ["branch", "model"]);
  assert.deepEqual(contextChips(null, null), []);
});

test("the latest snapshot wins over the session's configured details", async () => {
  const { contextChips } = await load();
  const session = { id: "s", label: "S", send: true, context: { project: "configured", model: "old-model" } };
  const chips = contextChips(session, { connection: "connected", context: { model: "new-model" } });
  assert.deepEqual(chips.map(chip => [chip.key, chip.value]),
    [["project", "configured"], ["model", "new-model"]]);
});

test("odd provider values are left out, never cut or rendered as markup", async () => {
  const { contextChips } = await load();
  const values = chips => Object.fromEntries(chips.map(chip => [chip.key, chip.value]));
  const session = { id: "s", label: "S", send: true };
  for (const context of [null, "text", ["model"], 42, { model: 42 }, { model: { name: "x" } }, { model: "  " },
    { model: "x".repeat(121) }]) {
    assert.deepEqual(Object.keys(values(contextChips(session, { connection: "connected", context }))), [],
      JSON.stringify(context));
  }
  const kept = values(contextChips(session, { connection: "connected",
    context: { model: "  two\n lines  ", branch: "<b>main</b>", effort: "x".repeat(120) } }));
  assert.equal(kept.model, "two lines");
  assert.equal(kept.branch, "<b>main</b>");
  assert.equal(kept.effort.length, 120);
});

test("the permission modes have words, and an unknown one stays as it is", async () => {
  const { contextChips } = await load();
  for (const [mode, word] of [["default", "Asks first"], ["acceptEdits", "Accepts edits"], ["plan", "Plan"],
    ["auto", "Auto"], ["bypassPermissions", "Bypasses permissions"], ["newMode", "newMode"], ["toString", "toString"]]) {
    const chips = contextChips({ id: "s", label: "S", send: true }, { context: { permission_mode: mode } });
    assert.equal(chips.find(chip => chip.key === "permission_mode").value, word);
  }
  // A user can give a Codex profile each of these names.
  for (const [mode, word] of [["default", "default"], ["plan", "plan"], [":read-only", "Read only"]]) {
    const chips = contextChips({ id: "s", label: "S", provider: "codex" }, { context: { permission_mode: mode } });
    assert.equal(chips.find(chip => chip.key === "permission_mode").value, word);
  }
});

test("the line for a phone is short and holds only what the session gives", async () => {
  const { contextChips, phoneLine } = await load();
  for (const [context, line] of [
    [{ model: "claude-opus-5-6", effort: "high", permission_mode: "default", branch: "main" }, "Opus 5.6 · high · main"],
    [{ model: "claude-opus-5-20260101", permission_mode: "plan", branch: "main" }, "Opus 5 · Plan · main"],
    [{ model: "example-model-1" }, "example-model-1"],
    [{ project: "demo-project", permission_mode: "default" }, ""],
    [undefined, ""],
  ]) {
    assert.equal(phoneLine(contextChips({ id: "s", label: "S", send: true }, { connection: "connected", context })), line);
  }
});

// The rest of this file needs no browser, so a computer without Playwright skips only this test.
function chromiumOrNull() {
  try {
    return require("playwright").chromium;
  } catch (error) {
    if (error.code !== "MODULE_NOT_FOUND") throw error;
    return null;
  }
}
const chromium = chromiumOrNull();

test("a phone has the line in the message box beside the arrow, a wide page has the row of facts below it",
  { skip: chromium ? false : "Playwright is not installed" }, async () => {
    const { serveApp } = require("./web_source.js");
    const origin = "http://localhost";
    const branch = `feature/${"long-name-".repeat(9)}`;
    const context = { model: "claude-opus-5-6", effort: "high", permission_mode: "default", branch };
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      for (const width of [360, 390, 1280]) {
        const page = await browser.newPage({ viewport: { width, height: 740 } });
        await page.addInitScript(() => {
          window.EventSource = class extends EventTarget {
            constructor() {
              super();
              window.testStream = this;
            }

            close() {}
          };
        });
        await page.route(`${origin}/**`, route => {
          const file = new URL(route.request().url()).pathname;
          if (file !== "/api/sessions") return serveApp(route, file);
          return route.fulfill({ json: { sessions: [{ id: "demo", label: "Demo", provider: "claude", send: true }] } });
        });
        await page.goto(origin);
        await page.waitForFunction(() => window.testStream);
        const emit = extra => page.evaluate(data => window.testStream.dispatchEvent(
          new MessageEvent("snapshot", { data: JSON.stringify(data) })),
        { status: "Connected", send: true, generation: "demo-generation", events: [], pending: [], ...extra });
        const line = page.locator(".phone-context button");
        const form = page.locator("#composer");
        await emit({});
        const before = await form.boundingBox();
        assert.equal(await line.count(), 0, `${width} px: no value, no line`);
        await emit({ context });
        if (width === 1280) {
          assert.equal(await line.isVisible(), false);
          const row = page.locator("#composer-context");
          assert.equal(await row.isVisible(), true);
          await page.close();
          continue;
        }
        assert.deepEqual(await form.boundingBox(), before, `${width} px: the line takes no space of its own`);
        for (const text of ["", "A text", "Line\n".repeat(8)]) {
          await page.locator("#message").fill(text);
          const [box, field, arrow, own] = await Promise.all(
            [form, page.locator("#message"), page.locator("#send"), line].map(item => item.boundingBox()));
          assert.ok(own.x >= box.x && own.y >= field.y + field.height && own.y + own.height <= box.y + box.height,
            `${width} px: the line is in the low row of the box`);
          assert.ok(Math.abs(own.y - arrow.y) <= 1 && own.x + own.width <= arrow.x, `${width} px: it ends before the arrow`);
          assert.ok(own.height >= 44, `${width} px: a finger can tap it`);
        }
        assert.ok(await line.evaluate(node => node.scrollWidth > node.clientWidth), "the long name is cut");
        await emit({ context, pictures: true });
        const plus = page.locator(".add-picture");
        await plus.waitFor();
        const [add, own, arrow] = await Promise.all([plus, line, page.locator("#send")].map(item => item.boundingBox()));
        assert.ok(own.x >= add.x + add.width && own.x + own.width <= arrow.x, `${width} px: the line stands between the two buttons`);
        await plus.click({ trial: true });
        await emit({ context });
        await line.click();
        const details = await page.locator("#connection-details").innerText();
        for (const value of ["claude-opus-5-6", "high", "Asks first", branch]) assert.ok(details.includes(value), value);
        await page.locator("#details-dialog button").click();
        await emit({});
        assert.equal(await line.isVisible(), false, "the values are gone, and so is the line");
        await page.close();
      }
    } finally {
      await browser.close();
    }
  });

// A page with one session, a stream that the test feeds, and a sender that only keeps what it was asked.
async function openWithOffers(browser, view, offers) {
  const { serveApp } = require("./web_source.js");
  const origin = "http://localhost";
  const page = await browser.newPage(view);
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.testStream = this;
      }

      close() {}
    };
  });
  await page.route(`${origin}/**`, route => {
    const file = new URL(route.request().url()).pathname;
    if (file !== "/api/sessions") return serveApp(route, file);
    return route.fulfill({ json: { sessions: [{ id: "demo", label: "Demo", provider: "claude", send: true }] } });
  });
  await page.goto(origin);
  await page.waitForFunction(() => window.testStream);
  const context = { model: "example-1", permission_mode: "default" };
  const emit = extra => page.evaluate(data => window.testStream.dispatchEvent(
    new MessageEvent("snapshot", { data: JSON.stringify(data) })),
  { status: "Connected", send: true, generation: "demo-generation", events: [], pending: [], context,
    setting_offers: offers, ...extra });
  await emit();
  assert.equal(await page.locator("#composer-context button").count(), 2, "the page has its own sender");
  await page.evaluate(async () => {
    window.asked = [];
    (await import("/menu/live-settings.js")).connectSettings(async change => {
      window.asked.push(change);
      return "sent";
    });
  });
  await emit();
  return { page, emit, context, asked: () => page.evaluate(() => window.asked) };
}

const ABOUT = "Asks before each change of a file, each command and each address that it wants to open.";
const OFFERS = {
  model: { id: "m", choices: [{ id: "example-1", label: "Example 1" }, { id: "example-2", label: "<b>Example 2</b>" }] },
  permission_mode: { id: "p", choices: [
    { id: "default", label: "Asks first", full_access: false, wider: false, description: ABOUT },
    { id: "plan", label: "Plan", full_access: false, wider: false },
    { id: "open", label: "Everything", full_access: true }] },
};

test("on a phone a value with an offer has its choices in Connection details, and changes only with the next snapshot",
  { skip: chromium ? false : "Playwright is not installed" }, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const { page, emit, context, asked } = await openWithOffers(browser, { viewport: { width: 390, height: 844 } }, OFFERS);
      const details = page.locator("#connection-details");
      const value = details.getByRole("button", { name: /^Model: / });
      await page.locator(".phone-context button").click();
      await value.click();
      assert.equal(await value.getAttribute("aria-expanded"), "true");
      const sizes = await details.locator("button").evaluateAll(list => list.map(node => node.offsetHeight));
      assert.ok(Math.min(...sizes) >= 44, `a finger can tap each one: ${sizes}`);
      assert.ok(await page.locator("#details-dialog").evaluate(node => node.scrollWidth <= node.clientWidth));
      await details.getByRole("button", { name: "<b>Example 2</b>" }).click();
      await details.getByText("Asked the session.").waitFor();
      assert.deepEqual(await asked(), [{ session: "demo", field: "model", offer: "m", choice: "example-2", confirmed: false }]);
      assert.equal(await value.textContent(), "example-1", "the session has not said it");
      await emit({ context: { ...context, model: "example-2" } });
      await details.getByText("Now: example-2").waitFor();
      assert.equal(await value.evaluate(node => node === document.activeElement), true);
      await details.getByRole("button", { name: /^Permissions: / }).click();
      assert.deepEqual(await details.locator(".live-setting-options small").allTextContents(), ["Can be wider than now."]);
      await details.getByRole("button", { name: "Everything" }).click();
      await details.getByText("Full access:").waitFor();
      await page.keyboard.press("Escape");
      assert.equal(await page.locator("#details-dialog").evaluate(node => node.open), true, "Escape closes the question");
      assert.equal((await asked()).length, 1);
    } finally {
      await browser.close();
    }
  });

for (const [name, view, row] of [
  ["a wide page", { viewport: { width: 2560, height: 1440 } }, 32],
  ["a tablet", { viewport: { width: 1180, height: 820 }, hasTouch: true, isMobile: true }, 44],
]) {
  test(`on ${name} the choices stand in a small list right above the label`,
    { skip: chromium ? false : "Playwright is not installed" }, async () => {
      const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
      try {
        const { page, emit, context, asked } = await openWithOffers(browser, view, OFFERS);
        const list = page.locator(".setting-list");
        const question = page.locator(".setting-question");
        const rows = list.getByRole("menuitemradio");
        const label = field => page.locator(`#composer-context [data-key="${field}"] button`);
        const focused = async (target, why) => assert.equal(await target.evaluate(node => node === document.activeElement), true, why);
        const open = async (field, width) => {
          await label(field).click();
          const [box, at] = [await list.boundingBox(), await label(field).boundingBox()];
          assert.equal(box.width, width);
          const gap = at.y - box.y - box.height;
          assert.ok(gap >= 0 && gap <= 8, `${gap} px between the list and its label`);
          assert.ok(box.x <= at.x + 1 && box.x + box.width >= at.x + at.width, "above the label");
          assert.ok(box.x + box.width <= view.viewport.width, "in the page");
          assert.equal(await list.locator("[aria-checked=true]").count(), 1);
          assert.equal(await page.locator("#details-dialog").evaluate(node => node.open), false);
        };

        await open("model", 240);
        assert.deepEqual(await rows.evaluateAll(all => all.map(node => [node.offsetHeight, getComputedStyle(node).fontSize])),
          [[row, "14px"], [row, "14px"]]);
        await focused(rows.nth(0), "the value of now has the focus");
        for (const [key, at] of [["ArrowDown", 1], ["ArrowDown", 0], ["ArrowUp", 1], ["Home", 0], ["End", 1]]) {
          await page.keyboard.press(key);
          await focused(rows.nth(at), key);
        }
        await page.keyboard.press("Escape");
        await list.waitFor({ state: "detached" });
        await focused(label("model"), "Escape gives the focus back");
        assert.equal(await page.locator("#session-rail, .rail").first().isVisible(), true, "Escape closed only the list");

        await open("model", 240);
        await rows.nth(1).click();
        await list.getByText("Asked the session.").waitFor();
        assert.deepEqual(await asked(), [{ session: "demo", field: "model", offer: "m", choice: "example-2", confirmed: false }]);
        assert.equal(await label("model").locator(".chip-value").textContent(), "example-1", "the session has not said it");
        await emit({ context: { ...context, model: "example-2" } });
        await list.waitFor({ state: "detached" });
        await focused(label("model"), "the label is a new one and has the focus");
        assert.equal(await label("model").locator(".chip-value").textContent(), "example-2");
        await open("model", 240);
        await focused(rows.nth(1), "the value of now is the second one");
        await page.keyboard.press("Escape");
        await list.waitFor({ state: "detached" });

        await open("permission_mode", 300);
        assert.deepEqual(await rows.locator("small").allTextContents(), [ABOUT, "Can be wider than now."], "all of the words for a screen reader");
        assert.ok(await rows.locator("small").first().evaluate(node => node.offsetHeight > 24 && node.scrollHeight <= node.clientHeight
          && node.scrollWidth <= node.clientWidth && getComputedStyle(node).textOverflow === "clip"), "it wraps, and nothing is cut");
        if (view.hasTouch) await page.touchscreen.tap(400, 300);
        else await page.mouse.click(400, 300);
        await list.waitFor({ state: "detached" });
        await focused(label("permission_mode"), "a press beside the list gives the focus back");

        await open("permission_mode", 300);
        await rows.nth(2).click();
        const { x, y, width, height } = await question.boundingBox();
        assert.equal(width, 440);
        assert.ok(Math.abs(x + width / 2 - view.viewport.width / 2) <= 1 && Math.abs(y + height / 2 - view.viewport.height / 2) <= 1, "in the middle");
        assert.deepEqual(await question.getByRole("button").allTextContents(), ["Cancel", "Give full access"]);
        await focused(question.getByRole("button", { name: "Cancel" }), "a key by habit gives nothing");
        await page.keyboard.press("Escape");
        await question.waitFor({ state: "detached" });
        await focused(rows.nth(2), "Escape closes only the question");
        assert.equal((await asked()).length, 1);
        await emit({ context, status: "Working" });
        assert.equal(await rows.nth(2).getAttribute("aria-disabled"), "true");
        await list.getByText("Wait until the agent finishes.").waitFor();
        const [first, second, third] = OFFERS.permission_mode.choices;
        await emit({ setting_offers: { permission_mode: { id: "own", choices: [first, second,
          { ...third, warning: "It is not known here." }] } } });
        await rows.nth(2).click();
        assert.match(await question.textContent(), /Change the permissions\?.*It is not known here\. Can be wider than now\./);
        assert.doesNotMatch(await question.textContent(), /everything without asking|Give /);
        await page.keyboard.press("Escape");
        await emit();
        await rows.nth(2).click();
        await question.getByRole("button", { name: "Give full access" }).click();
        await list.getByText("Asked the session.").waitFor();
        assert.deepEqual((await asked()).at(-1),
          { session: "demo", field: "permission_mode", offer: "p", choice: "open", confirmed: true });
        await page.keyboard.press("Escape");
        await list.waitFor({ state: "detached" });

        await emit({ setting_offers: null });
        await label("permission_mode").click();
        await list.getByText("Asked the session.").waitFor();
        assert.equal(await rows.count(), 0, "no choices, but the answer has its place");
        await page.keyboard.press("Escape");
        await emit();

        await page.evaluate(() => document.getElementById("open-details").click());
        assert.match(await page.locator("#connection-details").textContent(), /Modelexample-1PermissionsAsks first/);
        assert.equal(await page.locator("#connection-details button").count(), 0, "plain text on this page");
        await page.keyboard.press("Escape");
        await emit({ context: { ...context, permission_mode: "open" } });
        await label("model").focus();
        await emit({ setting_offers: null });
        assert.equal(await page.evaluate(() => document.activeElement.id), "open-menu", "the offers are gone");

        for (const asks of [false, true]) {
          await emit();
          await label("permission_mode").click();
          if (asks) await rows.nth(2).click();
          await page.setViewportSize({ width: 390, height: 844 });
          await list.waitFor({ state: "detached" });
          await focused(page.locator(".phone-context button"), "a page that became narrow has its line");
          await page.setViewportSize(view.viewport);
        }
      } finally {
        await browser.close();
      }
    });
}

test("the list stays at its label when the keyboard closes or the page changes its height",
  { skip: chromium ? false : "Playwright is not installed" }, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const [width, height] = [820, 1180];
      const { page } = await openWithOffers(browser, { viewport: { width, height }, hasTouch: true, isMobile: true }, OFFERS);
      const list = page.locator(".setting-list");
      // Only the visual viewport changes and says so, as on a tablet whose keyboard lies over the page.
      const visible = size => page.evaluate(size => {
        Object.defineProperty(window.visualViewport, "height", { configurable: true, value: size });
        window.visualViewport.dispatchEvent(new Event("resize"));
      }, size);
      for (const field of ["model", "permission_mode"]) {
        const label = page.locator(`#composer-context [data-key="${field}"]`);
        const at = async why => {
          const [box, own] = [await list.boundingBox(), await label.boundingBox()];
          assert.ok(Math.abs(own.y - box.y - box.height - 4) <= .5, `${field}, ${why}: ${own.y - box.y - box.height} px above the label`);
          return own.y;
        };
        await visible(Math.round(height * .55));
        await label.locator("button").tap();
        const low = await at("the keyboard is open");
        await visible(height);
        assert.ok(await at("the keyboard closed") > low + 400, "the label moved down");
        await page.evaluate(() => { delete window.visualViewport.height; });
        await page.setViewportSize({ width, height: 900 });
        await page.waitForFunction(() => document.documentElement.style.getPropertyValue("--visible-height") === "900px");
        assert.ok(await at("the page is lower") < 900);
        await page.keyboard.press("Escape");
        await list.waitFor({ state: "detached" });
        await page.setViewportSize({ width, height });
        await page.waitForFunction(() => document.documentElement.style.getPropertyValue("--visible-height") === "1180px");
      }
    } finally {
      await browser.close();
    }
  });

test("the details dialog lists the same provider details as the chips", async () => {
  const { detailRows } = await load();
  const rows = detailRows({ id: "s", label: "Chat A", provider: "codex", send: false, approvals: false },
    { connection: "connected", context: { branch: "main", model: "m1" } }, "Connected");
  assert.deepEqual(rows, [
    ["Chat", "Chat A"], ["Provider", "codex"], ["Status", "Connected"], ["Messages", "From the terminal only"],
    ["Approvals", "In the terminal"], ["Branch", "main"], ["Model", "m1"],
  ]);
  assert.equal(detailRows({ id: "s", label: "B", send: true, approvals: true }, {}, "Ready")[1][1], "Unknown");
});

const page = name => import(pathToFileURL(path.join(__dirname, "../parlor_room/web", name)).href);

test("a slot shows its components by order, and refuses a wrong name, a repeat and a non-component", async () => {
  const { provide, useSlot } = await page("core/slots.js");
  const [first, second, third] = [() => null, () => null, () => null];
  assert.deepEqual(useSlot("menu:session"), []);
  provide("menu:session", { id: "late", order: 20, component: third });
  provide("menu:session", { id: "b", order: 10, component: second });
  provide("menu:session", { id: "a", order: 10, component: first });
  assert.deepEqual(useSlot("menu:session"), [first, second, third]);
  assert.equal(useSlot("menu:session"), useSlot("menu:session"), "an unchanged slot answers with the same array");
  assert.throws(() => provide("menu:session", { id: "a", order: 1, component: first }), /"a"/);
  assert.throws(() => provide("menu:sesion", { id: "x", component: first }), /menu:sesion/);
  assert.throws(() => useSlot("menu:sesion"), /menu:sesion/);
  assert.throws(() => provide("menu:all", { id: "x", component: "text" }), TypeError);
  assert.throws(() => provide("menu:all", { component: first }), TypeError);
  assert.equal(useSlot("menu:session").length, 3);
});

test("the room module fills its slots, and what has no room draws nothing", async () => {
  const { useSlot } = await page("core/slots.js");
  (await page("room-feed/index.js")).init();
  const filled = { "view:room": 1, "list-row:room": 1, "composer-extra:room": 1, "menu:room": 2, settings: 1, banner: 0 };
  for (const [slot, count] of Object.entries(filled)) {
    assert.equal(useSlot(slot).length, count, slot);
    // The picker is built and needs a page to draw in: tests/test_room_mentions.js.
    if (slot === "composer-extra:room") continue;
    for (const component of useSlot(slot)) {
      // The person's own icon needs a page as well: tests/test_room_menu.js.
      if (component.name !== "PersonSetting") assert.equal(component({}), null, slot);
    }
  }
});

test("a refused request carries its status, word and wait; only a 422 brings its own message", async t => {
  const { request } = await page("core/api.js");
  const { fetch } = globalThis;
  t.after(() => { globalThis.fetch = fetch; });
  const answer = (status, json) => { globalThis.fetch = async () => ({ ok: false, status, json }); };
  answer(429, async () => ({ error: "rate_limited", retry_after: 12 }));
  await assert.rejects(request("/api/room/send", {}), { message: "Parlor Room request failed", status: 429,
    error: "rate_limited", retry_after: 12 });
  answer(422, async () => ({ error: "Use one line." }));
  await assert.rejects(request("/api/send", {}), { message: "Use one line.", status: 422 });
  answer(502, async () => { throw new SyntaxError("not JSON"); });
  await assert.rejects(request("/api/sessions"), { message: "Parlor Room request failed", status: 502 });
});

// A small stand-in for the DOM: enough for the fact list to build its items.
function fakeList() {
  const node = tag => ({ tag, dataset: {}, children: [], attrs: {}, append(...items) { this.children.push(...items); },
    setAttribute(name, value) { this.attrs[name] = value; } });
  const list = node("ul");
  list.hidden = true;
  list.builds = 0;
  list.ownerDocument = { createElement: node, createElementNS: (space, tag) => node(tag) };
  list.replaceChildren = (...items) => { list.children = items; list.builds += 1; };
  return list;
}

test("the fact list is rebuilt only when a fact changes, and hides with no session", async () => {
  const { renderContextChips } = await load();
  const list = fakeList();
  const session = { id: "s", label: "S", send: true };
  const state = { connection: "connected", context: { model: "m1" } };
  renderContextChips(list, session, state);
  assert.equal(list.hidden, false);
  assert.equal(list.builds, 1);
  const [model] = list.children;
  assert.equal(model.title, "Model: m1");
  // The row shows the value behind a small icon; the words of the label reach a screen reader alone, and the icon does not.
  const [icon, ...words] = model.children;
  assert.deepEqual([icon.tag, icon.attrs["aria-hidden"]], ["svg", "true"]);
  assert.deepEqual(words.map(part => [part.className, part.textContent]),
    [["chip-label visually-hidden", "Model"], ["chip-value", "m1"]]);

  renderContextChips(list, session, { connection: "connected", context: { model: "m1" } });
  assert.equal(list.builds, 1, "an unchanged snapshot keeps the same items");
  renderContextChips(list, session, { connection: "connected", context: { model: "m2" } });
  assert.equal(list.builds, 2);
  renderContextChips(list, null, null);
  assert.equal(list.hidden, true);
  assert.deepEqual(list.children, []);
});

test("the row under the message box keeps the work of the project at the left and the session at the right", async () => {
  const { renderContextChips } = await load();
  const sides = context => {
    const list = fakeList();
    renderContextChips(list, { id: "s", label: "S", send: true }, { connection: "connected", context });
    for (const { children: [icon], dataset } of list.children) {
      assert.ok(icon.children[0].attrs.d, `${dataset.key} has an icon of its own`);
    }
    return list.children.map(item => [item.dataset.key, item.dataset.side]);
  };
  assert.deepEqual(sides(full), [
    ["project", "start"], ["branch", "start"], ["model", "end"], ["effort", "end"], ["permission_mode", "end"],
  ]);
  // A fact the provider does not give is left out, and each one that stays keeps its end of the row.
  assert.deepEqual(sides({ model: "m1" }), [["model", "end"]]);
  assert.deepEqual(sides({ project: "demo-project", effort: "high" }), [["project", "start"], ["effort", "end"]]);
  assert.deepEqual(sides({}), []);
});

// A small DOM for the menu: the nodes, attributes and bubbling events that Preact and the menu use, and no layout.
class PageNode {
  constructor(localName, data) {
    Object.assign(this, { localName, data, nodeType: localName ? 1 : 3, parentNode: null, childNodes: [], onclick: null });
    this.attrs = new Map();
    this.listeners = [];
    // Preact writes a style object through the style of the node; the stand-in keeps both ways.
    this.style = { setProperty(name, value) { this[name] = value; } };
  }

  get attributes() { return Array.from(this.attrs, ([name, value]) => ({ name, value })); }
  getAttribute(name) { return this.attrs.get(name) ?? null; }
  setAttribute(name, value) { this.attrs.set(name, String(value)); }
  removeAttribute(name) { this.attrs.delete(name); }
  get hidden() { return this.attrs.has("hidden"); }
  set hidden(value) { if (value) this.attrs.set("hidden", ""); else this.attrs.delete("hidden"); }

  get firstChild() { return this.childNodes[0] ?? null; }
  get children() { return this.childNodes.filter(node => node.nodeType === 1); }
  get nextSibling() {
    const siblings = this.parentNode?.childNodes ?? [];
    return siblings[siblings.indexOf(this) + 1] ?? null;
  }
  insertBefore(node, next) {
    node.parentNode?.removeChild(node);
    this.childNodes.splice(next ? this.childNodes.indexOf(next) : this.childNodes.length, 0, node);
    node.parentNode = this;
    return node;
  }
  appendChild(node) { return this.insertBefore(node, null); }
  removeChild(node) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
    return node;
  }
  replaceChildren(...nodes) {
    for (const node of [...this.childNodes]) this.removeChild(node);
    for (const node of nodes) this.appendChild(node);
  }
  get textContent() { return this.data ?? this.childNodes.map(node => node.textContent).join(""); }
  set textContent(text) { this.replaceChildren(new PageNode(null, text)); }

  all() { return this.childNodes.flatMap(node => [node, ...node.all()]); }
  // Preact writes a class through the attribute or through `className`; both count here.
  classes() { return [...(this.getAttribute("class") ?? "").split(" "), ...(typeof this.className === "string" ? this.className.split(" ") : [])]; }
  matches(selector) {
    return selector.startsWith(".") ? this.classes().includes(selector.slice(1)) : this.localName === selector;
  }
  closest(selector) { return this.matches(selector) ? this : this.parentNode?.closest(selector) ?? null; }
  querySelector(selector) { return this.all().find(node => node.matches(selector)) ?? null; }
  querySelectorAll(selector) { return this.all().filter(node => node.matches(selector)); }
  append(...nodes) { for (const node of nodes) this.appendChild(node); }
  // The form a field stands in, as the page gives it.
  get form() { let node = this.parentNode; while (node && node.localName !== "form") node = node.parentNode; return node; }

  addEventListener(type, fn) { this.listeners.push({ type, fn }); }
  removeEventListener(type, fn) {
    this.listeners = this.listeners.filter(item => item.type !== type || item.fn !== fn);
  }
  fire(type, detail = {}) {
    const event = { ...detail, type, target: this, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; } };
    for (let node = this; node; node = node.parentNode) {
      for (const item of [...node.listeners]) if (item.type === type) item.fn.call(node, event);
    }
    return event;
  }
  focus() { globalThis.document.activeElement = this; }
  // A redraw of the room can ask where a node stands; the stand-in has no layout, so every box is empty.
  getBoundingClientRect() { return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0, x: 0, y: 0 }; }
  showModal() { this.open = true; }
}

// The body of the real index.html, so the menu meets the markup it takes over.
function pageDocument() {
  const markup = fs.readFileSync(path.join(__dirname, "../parlor_room/web/index.html"), "utf8")
    .match(/<body>([\s\S]*)<\/body>/)[1];
  const doc = new PageNode("#document");
  let parent = doc;
  for (const [, close, tag, attributes, text] of markup.matchAll(/<(\/?)([a-z0-9]+)([^>]*)>|([^<]+)/g)) {
    if (text !== undefined) parent.appendChild(new PageNode(null, text));
    else if (close) parent = parent.parentNode;
    else {
      parent = parent.appendChild(new PageNode(tag));
      for (const [, name, value = ""] of attributes.matchAll(/([a-z-]+)(?:="([^"]*)")?/g)) parent.setAttribute(name, value);
    }
  }
  doc.createElement = tag => new PageNode(tag);
  doc.createElementNS = (space, tag) => new PageNode(tag);
  doc.createTextNode = text => new PageNode(null, text);
  doc.getElementById = id => doc.all().find(node => node.getAttribute("id") === id) ?? null;
  return doc;
}

// Preact draws a change a moment after the event.
async function until(check) {
  for (let turn = 0; turn < 300 && !check(); turn++) await new Promise(resolve => setTimeout(resolve, 10));
  assert.ok(check(), `never true: ${check}`);
}

// One page for the menu tests: a module, its slice and its slots exist once in a process.
let startedMenu;
const startMenu = () => startedMenu ??= (async () => {
  const doc = globalThis.document = pageDocument();
  const { createSlice } = await page("core/store.js");
  createSlice("sessions", [
    { id: "demo", label: "Demo session", provider: "codex", kind: "session", send: true, approvals: true },
    { id: "table", label: "Demo table", kind: "room" },
  ]);
  createSlice("chats", { demo: { connection: "connected", status: "Connected", canSend: true, context: { model: "m1" } } });
  const activeId = createSlice("activeId", null);
  // The settings module starts before the menu and listens on two of its buttons.
  const themePresses = [];
  doc.getElementById("open-theme").addEventListener("click", event => themePresses.push(event));
  (await page("menu/index.js")).init();
  const panel = doc.getElementById("app-menu");
  const toggle = doc.getElementById("open-menu");
  const open = async () => {
    toggle.fire("click");
    await until(() => !panel.hidden);
  };
  return { doc, panel, toggle, open, activeId, themePresses };
})();

test("the menu opens on its first entry and closes on a choice, an outside click and Escape", async () => {
  const { doc, panel, toggle, open, themePresses } = await startMenu();
  const closed = () => until(() => panel.hidden && toggle.getAttribute("aria-expanded") === "false");
  assert.equal(panel.hidden, true);
  await open();
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  assert.equal(doc.activeElement?.getAttribute("id"), "open-text-size");
  toggle.fire("click");
  await closed();

  await open();
  panel.fire("click");
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(panel.hidden, false, "a click beside the entries keeps the menu open");
  doc.getElementById("open-theme").fire("click");
  assert.equal(themePresses.length, 1, "a listener added before the menu started still hears its button");
  await closed();

  await open();
  doc.getElementById("history").fire("click");
  await closed();

  await open();
  assert.equal(doc.getElementById("history").fire("keydown", { key: "Escape" }).defaultPrevented, true);
  assert.equal(doc.activeElement?.getAttribute("id"), "open-menu");
  await closed();
  assert.equal(doc.getElementById("history").fire("keydown", { key: "Escape" }).defaultPrevented, false,
    "with the menu closed, Escape is left to the shell");
});

test("Connection details lists the selected session, or only the status with none", async () => {
  const { doc, panel, open, activeId } = await startMenu();
  const rows = () => doc.getElementById("connection-details").all().filter(node => node.localName)
    .map(node => [node.localName, node.textContent]);
  activeId.update(() => null);
  await open();
  doc.getElementById("open-details").fire("click");
  assert.deepEqual(rows(), [["dt", "Status"], ["dd", "Connecting…"]]);
  assert.equal(doc.getElementById("details-dialog").open, true);
  await until(() => panel.hidden);

  activeId.update(() => "demo");
  await open();
  doc.getElementById("open-details").fire("click");
  assert.deepEqual(rows(), [
    ["dt", "Chat"], ["dd", "Demo session"], ["dt", "Provider"], ["dd", "codex"],
    ["dt", "Status"], ["dd", "Ready for a message"], ["dt", "Messages"], ["dd", "From this page"],
    ["dt", "Approvals"], ["dd", "On this page"], ["dt", "Model"], ["dd", "m1"],
  ]);
  await until(() => panel.hidden);
});

globalThis.matchMedia ??= () => ({ matches: false, addEventListener() {}, removeEventListener() {} }); // A wide page.
globalThis.window ??= { matchMedia: globalThis.matchMedia }; // The message box asks the media query through `window`.
globalThis.ResizeObserver ??= class { observe() {} disconnect() {} }; // The feed watches its size; the stand-in does nothing.

// The room view is a page component, so this draws it in the small DOM above: the quiet row of facts stands under the
// message box, where the view of the room puts it. Every name here is invented.
test("the room view stands the quiet row of facts under the message box of the room", async t => {
  const { useSlot } = await page("core/slots.js");
  const { createSlice } = await page("core/store.js");
  const { html, render } = await page("vendor/preact-htm.js");
  // The room module filled its slots in the test above; if it did not yet, this fills them here.
  if (!useSlot("view:room").length) (await page("room-feed/index.js")).init();
  const [RoomView] = useSlot("view:room");
  const { doc, activeId } = await startMenu();
  doc.head ??= doc.createElement("head"); // The view asks for the pitch style when it opens.
  activeId.update(() => "table");
  const rooms = createSlice("rooms", {
    table: {
      room: { id: "table", label: "Demo table", kind: "local", form: "group", needs_mention: true },
      messages: [], earlier: null, images: {},
      policy: { preset: "mentions", paused: false, window: null, may_send: true, in_order: false },
      members: [
        { id: "agent-a", handle: "agent-a", label: "Agent A", kind: "live", provider: "claude",
          profile: { name: "Reader", look: "teal" }, state: "active", paused: false, muted: false,
          running: false, session: null },
        { id: "agent-b", handle: "agent-b", label: "Agent B", kind: "runner", provider: "codex",
          profile: null, state: "active", paused: false, muted: false, running: true, session: null },
      ],
      offers: ["nudge", "mute"],
    },
  });
  // The next test opens the menu of a room the page does not know, so this leaves the page as it found it.
  t.after(() => { activeId.update(() => null); rooms.update(() => ({})); });
  const host = doc.createElement("div");
  render(html`<${RoomView} />`, host);
  const room = host.querySelector("main");
  assert.ok(room, "the view draws the room");
  const named = (tag, name) => room.children.find(node => node.localName === tag && node.classes().includes(name));
  const box = named("form", "composer");
  const row = named("ul", "room-facts");
  assert.ok(named("div", "draft-place"), "the place of the bar stands under the feed");
  assert.ok(box, "the message box stands under the feed");
  assert.ok(row, "the quiet row of facts stands under the feed");
  assert.ok(room.children.indexOf(box) < room.children.indexOf(row), "the row follows the box");
  assert.ok(box.querySelector("textarea"), "the box holds the text field of the room");
  assert.deepEqual(row.children.filter(node => node.localName === "li")
    .map(item => [item.getAttribute("data-side"), item.textContent]),
    [["start", "2 agents"], ["start", "wakes on a mention"]], "the facts the room's own data says");
  assert.equal(row.querySelectorAll("svg").length, 2, "each fact has its icon");
});

test("a slot entry renders in the menu: menu:all always, menu:session and menu:room by the selected kind", async () => {
  const { panel, open, activeId } = await startMenu();
  const { provide } = await page("core/slots.js");
  const { html } = await page("vendor/preact-htm.js");
  const pressed = [];
  const entry = label => () => html`<button type="button" role="menuitem" onClick=${() => pressed.push(label)}>${label}</button>`;
  // Filled after the menu started, as the room modules do.
  provide("menu:all", { id: "demo-all", component: entry("Everywhere") });
  provide("menu:session", { id: "demo-session", order: 30, component: entry("Session entry") });
  provide("menu:room", { id: "demo-room", order: 30, component: entry("Room entry") });
  const own = ["Text size", "Theme", "Connection details"];
  const labels = () => panel.all().filter(node => node.localName === "button").map(node => node.textContent);

  activeId.update(() => "demo");
  await open();
  assert.deepEqual(labels(), [...own, "Session entry", "Everywhere"]);
  panel.all().find(node => node.localName === "button" && node.textContent === "Everywhere").fire("click");
  assert.deepEqual(pressed, ["Everywhere"]);
  await until(() => panel.hidden);

  activeId.update(() => "table");
  await open();
  assert.deepEqual(labels(), [...own, "Room entry", "Everywhere"]);
});
