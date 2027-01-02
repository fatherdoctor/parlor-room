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

// `load` and `full` are shared with tests/test_session_details_more.js, which takes them from here. The checks inside
// the gate run only when this file is started itself, so that file starts none of them; the two top-level guards at the
// end of the file are the exception, and run under whatever runner loads this file (their own comment says why).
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
  const { contextChips, phoneLine, shortModel } = await load();
  for (const [context, line] of [
    [{ model: "claude-opus-5-6", effort: "high", permission_mode: "default", branch: "main" }, "Opus 5.6 · high · main"],
    [{ model: "claude-opus-5-20260101", permission_mode: "plan", branch: "main" }, "Opus 5 · Plan · main"],
    [{ model: "example-model-1" }, "example-model-1"],
    [{ project: "demo-project", permission_mode: "default" }, ""],
    [undefined, ""],
  ]) {
    assert.equal(phoneLine(contextChips({ id: "s", label: "S", send: true }, { connection: "connected", context })), line);
  }
  // The bar of a phone and the dialog shorten a known model with this one function; a name of another form stays.
  assert.equal(shortModel("claude-opus-5-6"), "Opus 5.6");
  assert.equal(shortModel("claude-sonnet-4-20260101"), "Sonnet 4");
  assert.equal(shortModel("gpt-5"), "gpt-5");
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
        // The dialog of a phone shows the model as the bar does, short.
        for (const value of ["Opus 5.6", "high", "Asks first", branch]) assert.ok(details.includes(value), value);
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
  const requests = [];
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
    if (file === "/api/session-setting") {
      assert.equal(route.request().method(), "POST");
      requests.push(route.request().postDataJSON());
      return route.fulfill({ json: { ok: true, result: "sent" } });
    }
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
  const expected = offers ? Object.keys(offers).length : 0;
  assert.equal(await page.locator("#composer-context button").count(), expected, "the page has its own sender");
  const send = button => Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname === "/api/session-setting"),
    button.click(),
  ]);
  return { page, emit, context, send, asked: () => requests };
}

const ABOUT = "Asks before each change of a file, each command and each address that it wants to open.";
const OFFERS = {
  model: { id: "m", choices: [{ id: "example-1", label: "Example 1" }, { id: "example-2", label: "<b>Example 2</b>" }] },
  permission_mode: { id: "p", choices: [
    { id: "default", label: "Asks first", full_access: false, wider: false, description: ABOUT },
    { id: "plan", label: "Plan", full_access: false, wider: false },
    { id: "open", label: "Everything", full_access: true }] },
};

test("on a phone each offered field has its own target on the bar, and one tap opens its list in Connection details",
  { skip: chromium ? false : "Playwright is not installed" }, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const view = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true };
      // One table. Each row: context patch, what the session offers, the targets, their labels, and the quiet summary.
      for (const [extra, offers, targets, labels, summary] of [
        [{}, OFFERS, ["model", "permission_mode"], ["example-1", "Asks first"], null],
        [{ context: { model: "example-1" } }, { permission_mode: OFFERS.permission_mode },
          ["permission_mode", "summary"], ["Permissions", "example-1"], "example-1"],
        [{}, { model: OFFERS.model }, ["model"], ["example-1"], null],
        [{}, { permission_mode: OFFERS.permission_mode },
          ["permission_mode", "summary"], ["Asks first", "example-1"], "example-1"],
        [{ context: {} }, { model: OFFERS.model }, ["model"], null, null],
        [{}, null, ["summary"], ["example-1"], "example-1"],
      ]) {
        const { page, emit } = await openWithOffers(browser, view, offers);
        if (Object.keys(extra).length) await emit(extra);
        const bar = page.locator(".phone-context");
        assert.deepEqual(await bar.locator("button").evaluateAll(all => all.map(node => node.dataset.field)), targets,
          `the offers: ${JSON.stringify(offers)}`);
        if (labels) assert.deepEqual(await bar.locator("button").allTextContents(), labels);
        else assert.equal(await bar.getByRole("button", { name: /^Model\b/ }).count(), 1);
        const quiet = bar.locator('[data-field="summary"]');
        assert.equal(await quiet.count(), summary ? 1 : 0);
        if (summary) assert.equal(await quiet.textContent(), summary);
        const sizes = await bar.locator("button").evaluateAll(all => all.map(node => node.offsetHeight));
        assert.ok(Math.min(...sizes) >= 44, `a finger can tap each one: ${sizes}`);
        assert.ok(await bar.evaluate(node => node.scrollWidth <= node.clientWidth), "the bar fits the phone");
        await page.close();
      }

      // The report names the chosen model as the offer does.
      const offered = { ...OFFERS, model: { id: "m", choices: [OFFERS.model.choices[0], { id: "claude-opus-5-6", label: "<b>Example 2</b>" }] } };
      const { page, emit, context, send, asked } = await openWithOffers(browser, view, offered);
      const bar = page.locator(".phone-context");
      const dialog = page.locator("#details-dialog");
      const rows = page.locator("#connection-details");
      const model = rows.getByRole("button", { name: /^Model: / });
      const permissions = rows.getByRole("button", { name: /^Permissions: / });

      // One tap on the Model target: the dialog opens with that list expanded, in view and focused.
      await bar.getByRole("button", { name: /^Model: / }).tap();
      assert.equal(await dialog.evaluate(node => node.open), true);
      assert.equal(await model.getAttribute("aria-expanded"), "true");
      assert.equal(await page.evaluate(() => document.activeElement?.closest(".live-setting-options")?.closest("[data-field]")?.dataset.field), "model",
        "the list a tap asked for has the focus");
      const [list, box] = await Promise.all(
        [rows.locator(".live-setting-options").boundingBox(), dialog.boundingBox()]);
      assert.ok(list.y >= box.y && list.y + list.height <= box.y + box.height, "the expanded list is in view");
      const sizes = await rows.locator("button").evaluateAll(all => all.map(node => node.offsetHeight));
      assert.ok(Math.min(...sizes) >= 44, `a finger can tap each one: ${sizes}`);
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), "the dialog fits the phone");

      // The choice goes out; the value waits for the snapshot of the provider, then shows short as on the bar.
      await send(rows.getByRole("button", { name: "<b>Example 2</b>" }));
      await rows.getByText("Asked the session.").waitFor();
      assert.deepEqual(await asked(), [{ session: "demo", field: "model", offer: "m", choice: "claude-opus-5-6", confirmed: false }]);
      assert.equal(await model.textContent(), "example-1", "the session has not said it");
      await emit({ context: { ...context, model: "claude-opus-5-6" } });
      await rows.getByText("Now: claude-opus-5-6").waitFor();
      assert.equal(await model.textContent(), "Opus 5.6", "the reported value, short as on the bar");
      assert.equal(await model.evaluate(node => node === document.activeElement), true, "the value keeps the focus");

      // One tap on the Permissions target opens its list; every permission still needs its own confirmation.
      await page.getByRole("button", { name: "Done" }).click();
      assert.equal(await dialog.evaluate(node => node.open), false);
      await bar.getByRole("button", { name: /^Permissions: / }).tap();
      const permissionChoices = rows.getByRole("group", { name: "Permissions choices" });
      assert.ok(await permissionChoices.evaluate(group => group.contains(document.activeElement)));
      const [choicesBox, dialogBox] = await Promise.all([permissionChoices.boundingBox(), dialog.boundingBox()]);
      assert.ok(choicesBox.y >= dialogBox.y && choicesBox.y + choicesBox.height <= dialogBox.y + dialogBox.height);
      assert.equal(await permissions.getAttribute("aria-expanded"), "true");
      assert.deepEqual(await rows.locator(".live-setting-options small").allTextContents(), ["May give broader access."]);
      await rows.getByRole("button", { name: "Everything" }).click();
      await rows.getByText("Full access:").waitFor();
      assert.equal((await asked()).length, 1, "the question is not a request");
      // Cancel backs out of the question and keeps the list; Escape backs out of the list and keeps the dialog.
      await rows.getByRole("button", { name: "Cancel" }).click();
      assert.equal(await permissions.getAttribute("aria-expanded"), "true", "cancel keeps the list");
      await page.keyboard.press("Escape");
      assert.equal(await dialog.evaluate(node => node.open), true, "Escape backs out of the list, not the dialog");
      assert.equal(await permissions.getAttribute("aria-expanded"), "false");

      // The confirmation sends, an offer withdrawn mid-change closes the list while keeping the status, and the report
      // still lands before closing gives the focus back to the target of the bar.
      await permissions.click();
      await rows.getByRole("button", { name: "Everything" }).click();
      await rows.getByText("Full access:").waitFor();
      await send(rows.getByRole("button", { name: "Change to Everything" }));
      await rows.getByText("Asked the session.").waitFor();
      assert.deepEqual((await asked()).at(-1),
        { session: "demo", field: "permission_mode", offer: "p", choice: "open", confirmed: true });
      await emit({ setting_offers: { model: offered.model } });
      assert.equal(await rows.locator(".live-setting-options").count(), 0, "withdrawing the offer closes the list");
      assert.equal(await rows.locator('[data-field="permission_mode"] [role="status"]').textContent(),
        "Asked the session. Waiting for its answer.");
      await emit({ context: { ...context, permission_mode: "open" }, setting_offers: offered });
      await rows.getByText("Now: open").waitFor();
      assert.equal(await permissions.textContent(), "open");
      await page.getByRole("button", { name: "Done" }).click();
      assert.equal(await dialog.evaluate(node => node.open), false);
      // The dialog says that it closed a moment after it did, and the focus goes back then.
      await page.waitForFunction(() => document.activeElement?.dataset?.field === "permission_mode");

      // The picture and the send buttons stay usable with long labels.
      const long = "example-model-with-a-very-long-name-that-cannot-be-shortened-0123456789";
      await emit({ context: { ...context, model: long }, pictures: true });
      await page.locator("#message").fill("A text");
      const plus = page.locator(".add-picture");
      await plus.waitFor();
      await page.setViewportSize({ width: 360, height: 844 });
      const targets = bar.locator("button");
      const [add, sendBox, boxes] = await Promise.all([plus.boundingBox(), page.locator("#send").boundingBox(),
        targets.evaluateAll(all => all.map(node => node.getBoundingClientRect()))]);
      for (const own of boxes) {
        assert.ok(own.x >= add.x + add.width && own.x + own.width <= sendBox.x,
          "the bar stands between the two buttons");
      }
      assert.ok(await targets.evaluateAll(all => all.some(node => node.scrollWidth > node.clientWidth)),
        "a long label is cut");
      const form = await page.locator("#composer").boundingBox();
      for (const own of boxes) assert.ok(own.y + own.height <= form.y + form.height, "the row holds them");

      // Three targets: both fields offered, and the branch left for the quiet summary. They stand between the two
      // buttons too.
      await emit({ context: { ...context, model: long, branch: "main" }, pictures: true });
      const three = bar.locator("button");
      assert.equal(await three.count(), 3, "the two fields and the summary");
      const [add3, send3, boxes3] = await Promise.all([plus.boundingBox(), page.locator("#send").boundingBox(),
        three.evaluateAll(all => all.map(node => node.getBoundingClientRect()))]);
      await plus.click({ trial: true });
      await page.locator("#send").click({ trial: true });
      for (const own of boxes3) {
        assert.ok(own.x >= add3.x + add3.width && own.x + own.width <= send3.x,
          "three targets stand between the two buttons");
      }

      // The dialog opened from a target of the bar, and the page becomes wide while it is open: the target is hidden
      // then and cannot take the focus, so closing gives it to the More button. A page that became wide has the row of
      // facts below the box, and no bar.
      await bar.locator('[data-field="model"]').click();
      assert.equal(await dialog.evaluate(node => node.open), true);
      await page.setViewportSize({ width: 1280, height: 844 });
      assert.equal(await bar.isVisible(), false, "the bar is for a phone");
      assert.equal(await page.locator("#composer-context").isVisible(), true);
      await page.getByRole("button", { name: "Done" }).click();
      assert.equal(await dialog.evaluate(node => node.open), false);
      // The hidden target of the bar cannot take the focus.
      await page.waitForFunction(() => document.activeElement?.id === "open-menu");
    } finally {
      await browser.close();
    }
  });

test("on a phone a value with an offer has its choices in Connection details, and changes only with the next snapshot",
  { skip: chromium ? false : "Playwright is not installed" }, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const { page, emit, context, send, asked } = await openWithOffers(browser, { viewport: { width: 390, height: 844 } }, OFFERS);
      const details = page.locator("#connection-details");
      const value = details.getByRole("button", { name: /^Model: / });
      // The entry of the menu opens the dialog without a field, as the quiet line of the bar always did.
      await page.locator("#open-menu").click();
      await page.locator("#open-details").click();
      await value.click();
      assert.equal(await value.getAttribute("aria-expanded"), "true");
      const sizes = await details.locator("button").evaluateAll(list => list.map(node => node.offsetHeight));
      assert.ok(Math.min(...sizes) >= 44, `a finger can tap each one: ${sizes}`);
      assert.ok(await page.locator("#details-dialog").evaluate(node => node.scrollWidth <= node.clientWidth));
      await send(details.getByRole("button", { name: "<b>Example 2</b>" }));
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
        const { page, emit, context, send, asked } = await openWithOffers(browser, view, OFFERS);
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
        await send(rows.nth(1));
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
        await send(question.getByRole("button", { name: "Give full access" }));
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
          await focused(page.locator('.phone-context button[data-field="permission_mode"]'),
            "a page that became narrow has its target on the bar");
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
}

// The two guards of this card stand at the top level, after the gate: tests/test_session_details_more.js requires this
// file for `load` and `full`, and a top-level test registers with it, so these two checks run under every runner and
// not only when this file is the main module. Neither needs a browser.
test("the details dialog lists the same provider details as the chips", async () => {
  const { detailRows } = await load();
  const rows = (send, approvals) => detailRows({ id: "s", label: "Chat A", provider: "codex", send, approvals },
    { connection: "connected", context: { branch: "main", model: "m1" } }, "Connected");
  // One table of the control state: each word of Messages and Approvals on either side.
  for (const [send, approvals, messages, approvalsWord] of [
    [false, false, "View only", "Not on this page"], [true, true, "From this page", "On this page"],
    [true, false, "From this page", "Not on this page"], [false, true, "View only", "On this page"],
  ]) {
    assert.deepEqual(rows(send, approvals), [
      ["Chat", "Chat A"], ["Agent", "codex"], ["Status", "Connected"], ["Messages", messages],
      ["Approvals", approvalsWord], ["Branch", "main"], ["Model", "m1"],
    ], `send: ${send}, approvals: ${approvals}`);
  }
  assert.equal(detailRows({ id: "s", label: "B", send: true, approvals: true }, {}, "Ready")[1][1], "Unknown");
});

// The note that stands at a large file lives in composer/box.js. Its browser checks stand in tests/test_chat_files.js,
// which this card may not change, so the sentence is read here in a vm, with no browser.
test("the note at a large file says the agent may ask, in the page's own words", () => {
  const vm = require("node:vm");
  const { moduleScript, declarations } = require("./web_source.js");
  const env = {};
  vm.runInNewContext([declarations(["isTextKind"], moduleScript("lib/pictures.js")),
    declarations(["ASKS", "TOOL", "fileNote"], moduleScript("composer/box.js"))].join("\n"), env);
  const says = "The agent may ask before it reads this file.";
  assert.equal(env.fileNote({ kind: "pdf", size: 10 }, { notes: { pdf: "asks" } }), says);
  assert.equal(env.fileNote({ kind: "txt", size: 300000 }, { asks_over: 200000 }), says);
});

