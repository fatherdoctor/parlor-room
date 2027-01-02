// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser. The page tests below are skipped
// without them, as in tests/test_chat_files.js; the cases that read the page's own modules in a vm run in any case.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const { test: runTest } = require("node:test");
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // The cases that read the page's modules in a vm need no browser.
}
// The page tests need Chromium; without Playwright they are skipped, so this file still runs where there is no browser.
const test = (name, fn) => runTest(name, chromium ? {} : { skip: "Playwright is not installed" }, fn);

const origin = "http://localhost";
const session = { id: "test-session", label: "Test session", send: true };
const ready = { status: "Ready", send: true, generation: "test-generation", events: [] };
const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC", "base64");
const pictureId = `5f${"1".padStart(30, "0")}`;

const { declarations, moduleScript, serveApp } = require("./web_source.js");

// The page gets an event stream that the test drives: no snapshot arrives until the test sends one.
async function openPage(browser, width = 390) {
  const page = await browser.newPage({ viewport: { width, height: 844 }, isMobile: width < 700, hasTouch: width < 700,
    permissions: ["clipboard-read", "clipboard-write"] });
  await page.addInitScript(() => {
    // The page reads the browser's network state before every send (put and putAttached in composer/ui-composer.js):
    // on a machine without a network the state can be "offline", and the page would then never send at all. The
    // state of the machine must not decide what this file tests (tests/test_chat_files.js does the same).
    Object.defineProperty(navigator, "onLine", { get: () => true });
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.testStream = this;
      }

      close() {}
    };
    window.testEmit = (type, data) => window.testStream.dispatchEvent(
      new MessageEvent(type, { data: JSON.stringify(data) }));
    // Record every attribute write on the field once the person starts to type.
    window.fieldWrites = [];
    document.addEventListener("focusin", () => {
      const field = document.querySelector("#message");
      new MutationObserver(records => window.fieldWrites.push(...records.map(record => record.attributeName)))
        .observe(field, { attributes: true });
    }, { once: true });
  });
  const sends = [];
  const pictureGets = [];
  await page.route(`${origin}/**`, route => {
    const request = route.request();
    const url = new URL(request.url());
    const file = url.pathname;
    if (file === "/api/sessions") return route.fulfill({ json: { sessions: [session, { ...session, id: "second", label: "Second" }] } });
    if (file === "/api/picture") {
      if (request.method() === "POST") {
        return route.fulfill({ json: { id: pictureId, origin: "person", type: "image/png", size: png.length,
          width: 1, height: 1, sha256: "ab".repeat(32), caption: "", removed: false } });
      }
      pictureGets.push(url.searchParams.get("id"));
      return route.fulfill({ contentType: "image/png", body: png });
    }
    if (["/api/send", "/api/control"].includes(file)) {
      // Each message has an ID of its own, which the server repeats with its word on the delivery.
      const { id, ...body } = request.postDataJSON();
      if (file === "/api/send") assert.match(id ?? body.submission, /^[a-f0-9]{32}$/);
      return sends.push({ file, body, route });
    }
    return serveApp(route, file);
  });
  await page.goto(`${origin}/#s=${session.id}`); // Of two chats none opens by itself.
  await page.waitForFunction(() => window.testStream);
  return { page, sends, pictureGets, input: page.locator("#message") };
}

async function field(page) {
  return page.evaluate(() => {
    const input = document.querySelector("#message");
    return {
      value: input.value, disabled: input.disabled, focused: document.activeElement === input,
      start: input.selectionStart, end: input.selectionEnd,
    };
  });
}

async function waitForSends(sends, count) {
  const end = Date.now() + 10000;
  while (sends.length < count) {
    assert.ok(Date.now() < end, `${sends.length} of ${count} messages went out`);
    await new Promise(resolve => setTimeout(resolve, 10));
  }
}

test("a tap types while connecting, and connection changes and refreshes keep text, focus and selection", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page, input } = await openPage(browser);
    assert.equal((await field(page)).disabled, false);
    assert.equal(await page.locator("#send").isDisabled(), true);
    await input.tap();
    assert.equal((await field(page)).focused, true);
    await page.keyboard.type("Spoken words");
    await input.evaluate(el => el.setSelectionRange(0, 6));
    const typed = { value: "Spoken words", disabled: false, focused: true, start: 0, end: 6 };
    assert.deepEqual(await field(page), typed);

    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), ready);
    assert.deepEqual(await field(page), typed);
    assert.equal(await page.locator("#send").isDisabled(), false);

    await page.evaluate(() => window.testStream.dispatchEvent(new Event("error")));
    await page.waitForFunction(() => document.querySelector("#send").getAttribute("aria-disabled") === "true");
    assert.deepEqual(await field(page), typed);

    const refreshed = { ...ready, events: [{ id: "a1", role: "assistant", text: "Earlier reply", timestamp: 1 }] };
    for (let round = 0; round < 3; round += 1) {
      await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), refreshed);
    }
    assert.deepEqual(await field(page), typed);
    await page.evaluate(() => { window.fieldWrites = []; });
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), refreshed);
    await page.evaluate(() => window.testEmit("heartbeat", {}));
    assert.deepEqual(await page.evaluate(() => window.fieldWrites), []);
  } finally {
    await browser.close();
  }
});

const earlierReply = { id: "a1", role: "assistant", text: "Earlier reply", timestamp: 1 };
const otherReply = { id: "b1", role: "assistant", text: "Different reply", timestamp: 2 };

test("a draft stranded by a new generation warns on a 360 px phone and sends after two presses", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page, sends, input } = await openPage(browser, 360);
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), { ...ready, events: [earlierReply] });
    await input.tap();
    await page.keyboard.type("Typed before the blip");
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot),
      { ...ready, send: false, generation: null, events: [] });
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot),
      { ...ready, generation: "new-generation", events: [otherReply] });
    // The notice or the activity line carries it, whichever does not already show the same text.
    const reason = page.locator("#notice:visible, #activity-status:visible");
    assert.equal(await reason.count(), 1);
    assert.match(await reason.textContent(), /The session changed after you typed this/);
    const box = await reason.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= 360, "the reason fits the phone width");

    // Playwright will not tap a button marked aria-disabled; a person can, so the tap is forced.
    await page.locator("#send").tap({ force: true });
    assert.equal(sends.length, 0);
    assert.match(await page.locator("#notice").textContent(), /Press Send again/);
    assert.equal(await page.locator("#send").getAttribute("aria-disabled"), null);
    await page.locator("#send").tap();
    await waitForSends(sends, 1);
    assert.deepEqual(sends[0].body, { session: session.id, text: "Typed before the blip", generation: "new-generation" });
    await sends[0].route.fulfill({ status: 204 });
  } finally {
    await browser.close();
  }
});

test("a draft follows a new generation when the snapshots share an entry", async t => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const cases = [
      { name: "same entries", events: [earlierReply] },
      { name: "same entries after a snapshot without a generation", events: [earlierReply], gap: true },
      { name: "empty conversation", events: [], warns: true },
      { name: "other entries after matching entries", events: [earlierReply], changes: true, warns: true },
    ];
    for (const { name, events, gap, changes, warns } of cases) {
      await t.test(name, async () => {
        const { page, sends, input } = await openPage(browser);
        try {
          const emit = snapshot => page.evaluate(value => window.testEmit("snapshot", value), snapshot);
          const send = page.locator("#send");
          const reason = page.locator("#notice:visible, #activity-status:visible");
          const staleDraft = /The session changed after you typed this/;
          const generation = changes ? "other-generation" : "new-generation";
          await emit({ ...ready, events });
          await input.fill("Draft before restart");
          if (gap) await emit({ ...ready, generation: null, events: [], send: false });
          await emit({ ...ready, generation: "new-generation", events });
          if (changes) await emit({ ...ready, generation, events: [otherReply] });

          if (warns) {
            assert.match((await reason.allTextContents()).join("\n"), staleDraft);
            await send.tap({ force: true });
            assert.equal(sends.length, 0);
            assert.match(await page.locator("#notice").textContent(), /Press Send again/);
          } else {
            assert.doesNotMatch((await reason.allTextContents()).join("\n"), staleDraft);
          }
          await send.tap();
          await waitForSends(sends, 1);
          assert.deepEqual(sends[0].body, { session: session.id, text: "Draft before restart", generation });
          await sends[0].route.fulfill({ status: 204 });
        } finally {
          await page.close();
        }
      });
    }
  } finally {
    await browser.close();
  }
});

test("a draft typed before the page knows a generation goes with the first one it learns", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page, sends, input } = await openPage(browser);
    try {
      const reason = page.locator("#notice:visible, #activity-status:visible");
      const staleDraft = /The session changed after you typed this/;
      await input.fill("Words before the first look");
      assert.doesNotMatch((await reason.allTextContents()).join("\n"), staleDraft);
      await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), ready);
      assert.doesNotMatch((await reason.allTextContents()).join("\n"), staleDraft);
      // One press sends it: the draft belongs to the generation the first snapshot names.
      await page.locator("#send").tap();
      await waitForSends(sends, 1);
      assert.deepEqual(sends[0].body, { session: session.id, text: "Words before the first look", generation: ready.generation });
      await sends[0].route.fulfill({ status: 204 });
    } finally {
      await page.close();
    }
  } finally {
    await browser.close();
  }
});

test("a stale draft line goes away when a later snapshot confirms the conversation", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page, sends, input } = await openPage(browser);
    try {
      const emit = snapshot => page.evaluate(value => window.testEmit("snapshot", value), snapshot);
      const notice = page.locator("#notice");
      const staleDraft = /The session changed after you typed this/;
      await emit({ ...ready, events: [earlierReply] });
      await input.fill("Draft before the blip");
      // The terminal drops out for a moment: the empty view cannot confirm the draft, so the notice says it.
      await emit({ ...ready, send: false, generation: "new-generation", events: [] });
      assert.match(await notice.textContent(), staleDraft);
      // The conversation comes back and still shows the entry of the draft: the draft follows, and the line goes.
      await emit({ ...ready, generation: "next-generation", events: [earlierReply] });
      assert.doesNotMatch(await notice.textContent(), staleDraft);
      await page.locator("#send").tap();
      await waitForSends(sends, 1);
      assert.deepEqual(sends[0].body, { session: session.id, text: "Draft before the blip", generation: "next-generation" });
      await sends[0].route.fulfill({ status: 204 });
    } finally {
      await page.close();
    }
  } finally {
    await browser.close();
  }
});

// The real snapshot listener of core/stream.js over the real messages/ui-outbox.js, as tests/test_queue_focus.js runs
// the page's modules: no browser, and each case gets its own machine. `emit` takes one snapshot; `stale` is the
// page's own line for a draft that is stale.
function machine() {
  const state = {
    id: "chat", draft: "", draftGeneration: null, generation: null, lastGeneration: null,
    connection: "connected", events: [], outbox: [], pending: [], resolved: new Set(),
  };
  let stream;
  const env = {
    crypto, console,
    states: new Map([[state.id, state]]),
    browserSession: () => ({ getItem: () => null, setItem() {}, removeItem() {} }),
    createSlice: () => ({ update() {} }),
    followSessions: take => take({ id: state.id, kind: "session" }, env.states),
    upcalls: () => ({ accessRequired() {}, refreshSessionSummaries() {}, renderSessions() {} }),
    renderFooter() {}, renderEvents() {},
    setTimeout: () => 1, clearTimeout() {},
    document: { hidden: false },
    EventSource: class {
      constructor() { this.listeners = {}; stream = this; }
      close() {}
      addEventListener(name, fn) { this.listeners[name] = fn; }
    },
  };
  vm.createContext(env);
  const script = `${moduleScript("messages/ui-outbox.js")}\n${declarations(["STALE_DRAFT"])}\n${moduleScript("core/stream.js")}\nfunction staleWord() { return STALE_DRAFT; }`;
  vm.runInNewContext(script, env);
  env.connectSession();
  const emit = snapshot => stream.listeners.snapshot({ data: JSON.stringify(snapshot) });
  const say = (generation, events) => emit({ status: "Ready", send: true, generation, events });
  return { env, state, emit, say, stale: env.staleWord() };
}

// This case runs the page's own modules in a vm, so it is registered with runTest: it runs where there is no browser.
runTest("the held generation and the stale line, in the real stream and the real outbox", () => {
  const cases = [
    {
      name: "a draft typed before the page knows a generation belongs to the first one it learns",
      run({ state, say }) {
        state.draft = "Words before the first look";
        say("gen-1", []);
        assert.equal(state.draftGeneration, "gen-1");
        assert.equal(state.feedback, undefined);
      },
    },
    {
      name: "a draft of pictures typed before the page knows a generation belongs to the first one it learns",
      run({ state, say }) {
        state.draftPictures = [{ clientId: "p1", id: null, at: 0, file: null }];
        say("gen-1", []);
        assert.equal(state.draftGeneration, "gen-1");
        assert.equal(state.feedback, undefined);
      },
    },
    {
      name: "a draft of one file alone typed before the page knows a generation belongs to the first one it learns",
      run({ state, say }) {
        state.draftFile = { clientId: "f1", id: null, at: 0, file: null };
        say("gen-1", []);
        assert.equal(state.draftGeneration, "gen-1");
        assert.equal(state.feedback, undefined);
      },
    },
    {
      name: "a shared entry lets the draft follow the new generation",
      run({ state, say }) {
        say("gen-1", [earlierReply]);
        state.draft = "Words";
        state.draftGeneration = "gen-1";
        say("gen-2", [earlierReply]);
        assert.equal(state.draftGeneration, "gen-2", "the entry of the held view still shows");
        assert.equal(state.feedback, undefined);
      },
    },
    {
      name: "a draft of another generation does not follow",
      run({ state, say, stale }) {
        say("gen-1", [earlierReply]);
        state.draft = "Words";
        state.draftGeneration = "gen-0";
        say("gen-2", [earlierReply]);
        assert.equal(state.draftGeneration, "gen-0", "the draft is older than the held view");
        assert.equal(state.feedback?.text, stale);
      },
    },
    {
      name: "entries that do not match keep the draft where it is",
      run({ state, say, stale }) {
        say("gen-1", [earlierReply]);
        state.draft = "Words";
        state.draftGeneration = "gen-1";
        say("gen-2", [otherReply]);
        assert.equal(state.draftGeneration, "gen-1");
        assert.equal(state.feedback?.text, stale);
      },
    },
    {
      name: "an empty conversation confirms nothing",
      run({ state, say, stale }) {
        say("gen-1", []);
        state.draft = "Words";
        state.draftGeneration = "gen-1";
        say("gen-2", []);
        assert.equal(state.draftGeneration, "gen-1");
        assert.equal(state.feedback?.text, stale);
      },
    },
    {
      name: "a hold without a generation confirms nothing",
      run({ env, state }) {
        state.events = [earlierReply];
        state.draft = "Words";
        state.draftGeneration = "gen-1";
        state.generation = "gen-2";
        env.holdOutbox(state);
        env.reconcileOutbox(state);
        assert.equal(state.draftGeneration, "gen-1");
      },
    },
    {
      name: "the stale line stands while the draft is stale",
      run({ state, say, stale }) {
        say("gen-1", []);
        state.draft = "Words";
        state.draftGeneration = "gen-0";
        say("gen-2", [otherReply]);
        assert.equal(state.feedback?.text, stale);
      },
    },
    {
      name: "the stale line goes when a later snapshot confirms the draft",
      run({ state, say, stale }) {
        say("gen-1", [earlierReply]);
        state.draft = "Words";
        state.draftGeneration = "gen-1";
        // The terminal drops out for a moment: the empty view cannot confirm the draft, so the line stands.
        say("gen-2", []);
        assert.equal(state.feedback?.text, stale, "the empty view says the session changed");
        // The conversation comes back and still shows the entry of the draft: the draft follows, the line goes.
        say("gen-3", [earlierReply]);
        assert.equal(state.draftGeneration, "gen-3", "the shared entry lets it follow");
        assert.equal(state.feedback, undefined, "and the line about it goes");
      },
    },
  ];
  for (const { run } of cases) run(machine());
});

test("text typed during a delayed send survives the reply and a failed delivery, and each message keeps its row", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page, sends, input } = await openPage(browser);
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), ready);
    await input.tap();
    await page.keyboard.type("First message");
    await page.locator("#send").tap(); // Enter makes a line under a finger.
    await waitForSends(sends, 1);
    assert.deepEqual(sends[0].body, { session: session.id, text: "First message", generation: ready.generation });

    // The request is still open: the field stays usable and the Send button carries the block.
    const sending = await field(page);
    assert.deepEqual(sending, { value: "", disabled: false, focused: true, start: 0, end: 0 });
    assert.equal(await page.locator("#send").isDisabled(), true);
    await page.keyboard.type("Next thought");
    await input.evaluate(el => el.setSelectionRange(5, 12));
    const mark = (text, word) => page.locator(".message.user").filter({ hasText: text })
      .locator(`.receipt[data-word="${word}"]`).waitFor({ state: "attached" });
    await mark("First message", "Sent");
    await sends[0].route.fulfill({ json: { ok: true, delivery: "confirmed" } });
    await mark("First message", "Received");
    const next = { value: "Next thought", disabled: false, focused: true, start: 5, end: 12 };
    assert.deepEqual(await field(page), next);

    const reply = { ...ready, events: [
      { id: "u1", role: "user", text: "First message", timestamp: 2 },
      { id: "a1", role: "assistant", text: "A delayed reply", timestamp: 3 },
    ] };
    await page.evaluate(snapshot => window.testEmit("snapshot", snapshot), reply);
    await page.waitForSelector("text=A delayed reply");
    assert.deepEqual(await field(page), next);

    await page.locator("#send").tap();
    await waitForSends(sends, 2);
    await page.keyboard.type("Third");
    await sends[1].route.fulfill({ status: 503 });
    await mark("Next thought", "Not sure");
    assert.equal((await field(page)).value, "Third");
    assert.equal(await page.locator("#draft-recovery").isVisible(), false);

    await page.locator("#send").tap();
    await waitForSends(sends, 3);
    await page.keyboard.type("Fourth");
    await sends[2].route.fulfill({ status: 409 });
    await mark("Third", "Not sent");
    assert.equal((await field(page)).value, "Fourth");
    assert.equal((await field(page)).focused, true);
  } finally {
    await browser.close();
  }
});

for (const width of [390, 1280]) {
  test(`session drafts, paste and turn controls at ${width}px`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const { page, sends, input } = await openPage(browser, width);
      const emit = extra => page.evaluate(snapshot => window.testEmit("snapshot", snapshot), { ...ready, ...extra });
      const press = selector => width === 390 ? page.locator(selector).tap() : page.locator(selector).click();
      const switchTo = async id => {
        if (width === 390) await press("#open-sessions");
        await press(`${width === 390 ? "#mobile-session-list" : "#session-list"} [data-session="${id}"]`);
        // The closed drawer gives the focus to its button, a moment later.
        if (width === 390) await page.locator('#open-sessions[aria-expanded="false"]').waitFor();
        await emit({});
      };
      const submit = async (selector, file, status, text) => {
        const index = sends.length;
        if (selector === "Enter" && width !== 390) await input.press("Enter");
        else await press(selector === "Enter" ? "#send" : selector); // Enter makes a line under a finger.
        await waitForSends(sends, index + 1);
        assert.equal(sends[index].file, file);
        assert.deepEqual(sends[index].body, { session: session.id, text, generation: ready.generation });
        await sends[index].route.fulfill({ status });
        await page.locator(`.receipt[data-word="${status === 204 ? "Sent" : "Not sure"}"]`).last().waitFor({ state: "attached" });
        // The box is ready for the next message, and the keyboard of a phone stays.
        const after = await field(page);
        assert.equal(after.focused, true);
        assert.equal(after.value, "");
        assert.equal(await page.locator("#send").getAttribute("aria-disabled"), "true");
        if (width === 390) {
          const box = await page.locator("#composer").boundingBox();
          assert.ok(box.y + box.height > 790 && box.y + box.height <= 844);
        }
      };
      await emit({});
      await page.locator("#send").waitFor();
      assert.equal(await page.locator("#send").getAttribute("aria-disabled"), "true", "an empty box has a gray Send");
      await input.focus();
      await page.keyboard.type("Keyboard");
      assert.equal(await page.locator("#send").getAttribute("aria-disabled"), null);
      assert.equal(await page.locator("#send").getAttribute("aria-label"), "Send");
      await switchTo("second");
      assert.equal(await input.inputValue(), "");
      await switchTo(session.id);
      assert.equal(await input.inputValue(), "Keyboard");
      await submit("Enter", "/api/send", 204, "Keyboard");
      await emit({ status: "Working", controls: { active: true, stop: "fixture-stop" } });
      assert.equal(await page.locator("#stop-turn").isVisible(), true);
      await input.fill("Second draft");
      assert.equal(await page.locator("#send").getAttribute("aria-label"), "Send");
      assert.equal(await page.locator("#stop-turn").isVisible(), false);
      assert.equal(await page.locator("#queue").count(), 0);
      await submit("#send", "/api/send", 503, "Second draft");
      // Opening the options leaves the uncertain message as it is.
      const line = page.locator(".receipt .again");
      assert.equal(await line.textContent(), "Not sure it arrived. Check options");
      await press(".receipt .again");
      const menu = page.getByRole("dialog", { name: "Not sure it arrived" });
      await menu.waitFor();
      assert.equal(sends.length, 2);
      await menu.getByRole("menuitem", { name: "Send again" }).click();
      await waitForSends(sends, 3);
      assert.equal(sends[2].body.text, "Second draft");
      await sends[2].route.fulfill({ status: 204 });
      await line.waitFor({ state: "detached" });
      assert.equal(await page.locator(".message.sent").filter({ hasText: "Second draft" }).count(), 1);
      await page.evaluate(() => navigator.clipboard.writeText("Pasted"));
      await input.press("Control+V");
      assert.equal(await input.inputValue(), "Pasted");
      await submit("#send", "/api/send", 204, "Pasted");
      await page.waitForTimeout(1100); // Stop takes no press in its first second.
      await press("#stop-turn");
      await waitForSends(sends, 5);
      assert.equal(sends[4].file, "/api/control");
      assert.equal(sends[4].body.action, "stop");
      await sends[4].route.fulfill({ status: 204 });
    } finally {
      await browser.close();
    }
  });
}

test("failed text and picture messages stay where sent, keep scroll, selection and loaded pictures, and Send again moves to the end", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const { page, sends, pictureGets, input } = await openPage(browser, 1280);
    const emit = events => page.evaluate(snapshot => window.testEmit("snapshot", snapshot),
      { ...ready, pictures: true, submissions: [], events });
    const old = Array.from({ length: 30 }, (_, index) => ({ id: `m${index}`, kind: "message", role: "assistant",
      text: `Reply ${index}`, timestamp: 1797724800 }));
    const later = ["n1", "n2", "n3"].map((id, index) => ({ id, kind: "message", role: "assistant",
      text: "A long answer.\n\n".repeat(40), timestamp: 1797724801 + index,
      ...(id === "n2" ? { pictures: [{ id: pictureId, width: 80, height: 60, removed: false }] } : {}) }));
    const order = () => page.locator("#events .message").evaluateAll(nodes => nodes.slice(-7).map(node =>
      node.dataset.messageId.startsWith("sent-") ? node.querySelector(".copy").textContent : node.dataset.messageId));
    const again = page.locator(".receipt .again");
    const wanted = ["m29", "Only words", "Maybe arrived", "Look at this", "n1", "n2", "n3"];

    await emit(old);
    await input.fill("Only words");
    await page.locator("#send").click();
    await waitForSends(sends, 1);
    await sends[0].route.fulfill({ status: 409, json: { error: "refused" } });
    await again.waitFor();
    assert.ok(await page.locator("#history").evaluate(node => node.scrollHeight - node.scrollTop - node.clientHeight) < 4,
      "the end stays in view");

    await input.fill("Maybe arrived");
    await page.locator("#send").click();
    await waitForSends(sends, 2);
    await sends[1].route.fulfill({ status: 503 });
    await page.waitForFunction(() => document.querySelectorAll(".receipt .again").length === 2);

    const opened = page.waitForEvent("filechooser");
    await page.getByRole("button", { name: "Add a picture" }).click();
    await (await opened).setFiles({ name: "picture-1.png", mimeType: "image/png", buffer: png });
    await page.locator('.composer-pictures li:not([aria-busy="true"]) canvas').waitFor();
    await input.fill("Look at this");
    await page.locator("#send").click();
    await waitForSends(sends, 3);
    await emit([...old, ...later]);
    assert.deepEqual(await order(), ["m29", "Only words", "Maybe arrived", "n1", "n2", "n3", "Look at this"],
      "a message on its way stays at the end");

    const reading = page.locator('[data-message-id="n2"]');
    await reading.evaluate(node => node.scrollIntoView());
    await page.waitForFunction(() => document.querySelector('[data-message-id="n2"] img')?.naturalWidth > 0);
    assert.equal(pictureGets.length, 1);
    const { y } = await reading.boundingBox();
    await reading.locator(".copy").evaluate(node => {
      const text = document.createTreeWalker(node, NodeFilter.SHOW_TEXT).nextNode();
      const range = document.createRange();
      range.setStart(text, 0);
      range.setEnd(text, 14);
      const selection = getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    });
    assert.equal(await page.evaluate(() => String(getSelection())), "A long answer.");

    await sends[2].route.fulfill({ json: { ok: true, state: "unsent" } });
    await page.waitForFunction(() => document.querySelectorAll(".receipt .again").length === 3);
    assert.deepEqual(await order(), wanted);
    assert.ok(Math.abs((await reading.boundingBox()).y - y) <= 1, "the text in sight does not move");
    assert.equal(await page.evaluate(() => String(getSelection())), "A long answer.", "the selection stays");
    assert.equal(pictureGets.length, 1, "loaded pictures are not fetched again");

    await page.reload();
    await page.waitForFunction(() => window.testStream);
    await emit([...old, ...later]);
    await page.waitForFunction(() => document.querySelectorAll(".receipt .again").length === 3);
    assert.deepEqual(await order(), wanted);

    await page.locator(".message").filter({ hasText: "Maybe arrived" }).locator(".receipt .again").click();
    const menu = page.getByRole("dialog", { name: "Not sure it arrived" });
    await menu.waitFor();
    await menu.getByRole("menuitem", { name: "Send again" }).click();
    await waitForSends(sends, 4);
    await sends[3].route.fulfill({ json: { ok: true, delivery: "confirmed" } });
    await page.waitForFunction(() => document.querySelectorAll(".receipt .again").length === 2);
    assert.deepEqual(await order(), ["m29", "Only words", "Look at this", "n1", "n2", "n3", "Maybe arrived"]);
  } finally {
    await browser.close();
  }
});
