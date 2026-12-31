// The session details model behind the row of facts under the message box, the line of a phone and the Connection
// details dialog. The tests that measure the page run only with Playwright and Chromium (CHROMIUM_PATH names a
// system browser), and a computer without them skips only those. The checks of the page modules, of the small DOM and
// of the room view moved, unchanged, to tests/test_session_details_more.js; that file takes `load` and `full` from
// here, so that each file stays at most 600 working lines.
const assert = require("node:assert/strict");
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

// `load` and `full` are shared with tests/test_session_details_more.js, which takes them from here. The checks below
// run only when this file is started itself, so that file starts no test of this one.
module.exports = { full, load };

if (require.main === module) {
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

// A test that measures the page needs Chromium, so a computer without Playwright skips only those.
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
      assert.deepEqual(await details.locator(".live-setting-options small").allTextContents(), ["May give broader access."]);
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
        assert.deepEqual(await rows.locator("small").allTextContents(), [ABOUT, "May give broader access."], "all of the words for a screen reader");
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
        assert.match(await question.textContent(), /Change the permissions\?.*It is not known here\. May give broader access\./);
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

test("the details dialog names the chat and lists the same details as the chips", async () => {
  const { detailRows } = await load();
  const rows = detailRows({ id: "s", label: "Chat A", provider: "codex", send: false, approvals: false },
    { connection: "connected", context: { branch: "main", model: "m1" } }, "Connected");
  assert.deepEqual(rows, [
    ["Chat", "Chat A"], ["Status", "Connected"], ["Messages", "From the terminal only"],
    ["Approvals", "In the terminal"], ["Branch", "main"], ["Model", "m1"],
  ]);
  assert.deepEqual(detailRows({ id: "s", label: "Kite", send: true, approvals: true }, {}, "Ready"), [
    ["Chat", "Kite"], ["Status", "Ready"], ["Messages", "From this page"], ["Approvals", "On this page"],
  ]);
});
}

