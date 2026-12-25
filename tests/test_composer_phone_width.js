// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The message box on a 360 px phone (docs/architecture.md, section 5.8): the text keeps at least 75 % of the box in
// every state, and the controls share one row below it. Also what ComposerBox does with its props, and the one round
// button of a session on a phone and on a desktop (docs/designs/stop-a-turn.md, section 1).
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");

const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const session = { id: "demo-session", label: "Demo session", send: true };
const ready = { status: "Ready", send: true, generation: "demo-generation", events: [] };

async function withPage(sessions, run, width = 360) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const phone = width < 700;
    const page = await browser.newPage({ viewport: { width, height: 740 }, isMobile: phone, hasTouch: phone });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          window.testStream = this;
        }

        close() {}
      };
      window.testEmit = data => window.testStream.dispatchEvent(
        new MessageEvent("snapshot", { data: JSON.stringify(data) }));
    });
    const sends = [];
    await page.route(`${origin}/**`, route => {
      const file = new URL(route.request().url()).pathname;
      if (file === "/api/sessions") return route.fulfill({ json: { sessions } });
      if (["/api/send", "/api/control"].includes(file)) return sends.push(route);
      return serveApp(route, file);
    });
    await page.goto(origin);
    await run(page, sends);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

// Draws one ComposerBox alone in the page, in the padding of the conversation footer. Its calls go to window.calls.
async function mount(page, { kind, viewId = "demo", draft = "", controls = {}, menu = false }) {
  await page.evaluate(async ({ kind, viewId, draft, controls, menu }) => {
    const { html, render } = await import("/vendor/preact-htm.js");
    const { ComposerBox, writeDraft } = await import("/composer/box.js");
    document.querySelector(".workspace").hidden = true;
    document.querySelector("#box-host")?.remove();
    const host = document.createElement("div");
    host.id = "box-host";
    host.className = "conversation-footer";
    document.body.append(host);
    window.calls = [];
    const note = name => (...args) => { window.calls.push([name, ...args]); };
    if (kind === "room") writeDraft(viewId, draft);
    const actions = menu ? html`<button type="button" class="icon-button" aria-label="Add">+</button>` : null;
    window.drawBox = extra => render(html`<${ComposerBox} viewId=${viewId} kind=${kind} onSubmit=${note("submit")}
      controls=${{
        text: draft, ...controls, actions, onStop: note("stop"), onInput: note("input"),
        onRefusedLine: note("refused"),
      }} ...${extra ?? {}} />`, host);
    window.drawBox();
    if (kind === "session") host.querySelector("textarea").value = draft;
  }, { kind, viewId, draft, controls, menu });
}

async function checkLayout(page, form, name) {
  const { inner, text, buttons, right, scroll } = await form.evaluate(node => {
    const style = getComputedStyle(node);
    const rect = item => {
      const { left, top, right, bottom, width, height } = item.getBoundingClientRect();
      return { name: item.getAttribute("aria-label") ?? item.textContent, left, top, right, bottom, width, height };
    };
    return {
      inner: node.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
      text: rect(node.querySelector("textarea")),
      buttons: [...node.querySelectorAll("button")].filter(item => item.getClientRects().length).map(rect),
      right: node.getBoundingClientRect().right,
      scroll: document.documentElement.scrollWidth,
    };
  });
  assert.ok(inner > 250, `${name}: the box is drawn`);
  assert.ok(text.width >= inner * 0.75, `${name}: the text has ${text.width} of ${inner} px`);
  for (const button of buttons) {
    assert.ok(button.top >= text.bottom, `${name}: ${button.name} is below the text`);
    assert.ok(button.right <= right && button.left >= 0, `${name}: ${button.name} fits the box`);
    assert.ok(button.height >= 44 && button.width >= 44, `${name}: ${button.name} keeps its tap area`);
    const middle = item => item.top + item.height / 2;
    assert.ok(Math.abs(middle(button) - middle(buttons[0])) <= 1, `${name}: the controls share one row`);
  }
  for (const [index, button] of buttons.entries()) {
    if (index) assert.ok(button.left >= buttons[index - 1].right, `${name}: ${button.name} covers no other control`);
  }
  assert.ok(scroll <= 360, `${name}: the page does not scroll sideways`);
  return buttons.map(button => button.name);
}

const stop = { disabled: false };
const states = [
  ["session, idle, empty", { kind: "session", }, ["Send"]],
  ["session, idle, draft", { kind: "session", draft: "A draft" }, ["Send"]],
  ["session, busy, empty", { kind: "session", controls: { stop } }, ["Stop"]],
  ["session, busy, draft", { kind: "session", draft: "A draft", controls: { stop } }, ["Send"]],
  ["session, blocked", { kind: "session", controls: { stop, reason: "Connecting…" } }, ["Stop"]],
  ["session, read only", { kind: "session", controls: { disabled: true } }, ["Send"]],
  ["session, long draft", { kind: "session", draft: "Line\n".repeat(20), controls: { stop } }, ["Send"]],
  ["session, takes pictures", { kind: "session", controls: { pictures: { offered: true, items: [] } } }, ["Add a picture", "Send"]],
  ["session, busy, takes pictures", { kind: "session", controls: { stop, pictures: { offered: true, items: [] } } },
    ["Add a picture", "Stop"]],
  ["room, idle, empty", { kind: "room" }, ["Send"]],
  ["room, idle, draft", { kind: "room", draft: "A draft" }, ["Send"]],
  ["room, busy", { kind: "room", draft: "A draft", controls: { stop } }, ["Send"]],
  ["room, blocked", { kind: "room", draft: "A draft", controls: { reason: "Connecting…" } }, ["Send"]],
  ["room, with a menu", { kind: "room", draft: "A draft", menu: true }, ["Add", "Send"]],
];

test("the text keeps its width and the controls stay in one row below it, in every state and text size", async () => {
  await withPage([], async page => {
    for (const size of ["small", "standard", "large", "extra-large"]) {
      for (const [name, props, shown] of states) {
        await mount(page, props);
        await page.evaluate(value => { document.documentElement.dataset.textSize = value; }, size);
        const label = `${name}, ${size} text`;
        assert.deepEqual(await checkLayout(page, page.locator("#box-host form"), label), shown, label);
      }
    }
  });
});

test("the page's own session box keeps the phone layout while idle, busy and after a send", async () => {
  await withPage([session], async (page, sends) => {
    await page.waitForFunction(() => window.testStream);
    const emit = extra => page.evaluate(data => window.testEmit(data), { ...ready, ...extra });
    const form = page.locator("#composer");
    const input = page.locator("#message");
    await emit({});
    assert.deepEqual(await checkLayout(page, form, "idle"), ["Send"]);
    assert.ok((await form.boundingBox()).width >= 360 * 0.85, "the box of a one-on-one chat, as in a room (test_room_feed.js)");
    const row = (await input.boundingBox()).y;
    await emit({ status: "Working", controls: { active: true, stop: "demo-stop" } });
    assert.deepEqual(await checkLayout(page, form, "busy"), ["Stop"]);
    assert.equal((await input.boundingBox()).y, row, "the text does not move when a turn starts");
    await input.fill("A message");
    assert.deepEqual(await checkLayout(page, form, "busy with a draft"), ["Send"]);
    // Enter makes a line on a phone (#307). Ctrl+Enter sends on every device.
    await input.press("Control+Enter");
    await page.locator('.message.user .receipt[data-word="Sent"]').waitFor({ state: "attached" });
    assert.deepEqual(await checkLayout(page, form, "after the press"), ["Stop"]);
    assert.equal(await input.inputValue(), "");
    assert.equal((await input.boundingBox()).y, row, "nothing moves");
    assert.equal(await page.getByText("Sending", { exact: false }).count(), 0);
    while (!sends.length) await new Promise(resolve => setTimeout(resolve, 10));
    await sends[0].fulfill({ json: { ok: true, delivery: "confirmed" } });
    await page.locator('.message.user .receipt[data-word="Received"]').waitFor({ state: "attached" });
    assert.equal(await page.locator("form.composer").count(), 1, "the box takes over the form of index.html");
  });
});

const working = token => ({ status: "Working", controls: { active: true, ...(token ? { stop: token } : {}) } });
const second = 1100; // A little more than the guard of Stop.

for (const width of [360, 1280]) {
  test(`one round button in one place at ${width} px: Stop while a turn can be stopped and the text is blank`, async () => {
    await withPage([session], async page => {
      await page.waitForFunction(() => window.testStream);
      const input = page.locator("#message");
      let place;
      for (const [name, snapshot, text, label, gray] of [
        ["idle, empty", {}, "", "Send", true],
        ["idle, text", {}, "Hello", "Send", false],
        ["works with a token, empty", working("one"), "", "Stop", false],
        ["works with a token, blank", working("one"), "   ", "Stop", false],
        ["works with a token, text", working("one"), "Hello", "Send", false],
        ["works with no token, empty", working(), "", "Send", true],
        ["works with no token, text", working(), "Hello", "Send", false],
      ]) {
        await page.evaluate(data => window.testEmit(data), { ...ready, ...snapshot });
        await input.fill(text);
        const seen = page.locator("#composer button:visible");
        assert.equal(await seen.count(), 1, name);
        assert.equal(await seen.getAttribute("aria-label"), label, name);
        assert.equal(await seen.getAttribute("aria-disabled"), gray ? "true" : null, name);
        const now = [await input.boundingBox(), await seen.boundingBox()];
        place ??= now;
        assert.deepEqual(now, place, `${name}: neither the text nor the button moves`);
        assert.ok(now[1].width >= 44 && now[1].height >= 44, name);
      }
    }, width);
  });

  test(`Stop takes only a press that began a second after it came, at ${width} px`, async () => {
    await withPage([session], async (page, sends) => {
      await page.waitForFunction(() => window.testStream);
      const emit = extra => page.evaluate(data => window.testEmit(data), { ...ready, ...extra });
      const focused = () => page.evaluate(() => document.activeElement.id);
      const notice = page.locator("#notice");
      const asked = async (count, why) => {
        for (let round = 0; sends.length < count && round < 200; round += 1) await page.waitForTimeout(10);
        await page.waitForTimeout(100); // For one request too many.
        assert.equal(sends.length, count, why);
        return new URL(sends.at(-1).request().url()).pathname;
      };
      await emit(working("one"));
      await page.locator("#message").fill("Hello");
      const { x, y, width: wide, height } = await page.locator("#send").boundingBox();
      const spot = [x + wide / 2, y + height / 2];
      const press = () => width < 700 ? page.touchscreen.tap(...spot) : page.mouse.click(...spot);

      await press();
      await press();
      assert.equal(await asked(1, "a double tap on Send sends once and stops nothing"), "/api/send");
      await sends[0].fulfill({ json: { ok: true } });
      await page.waitForFunction(() => document.querySelector("#message").placeholder !== "Sending…");

      // The arrow is back for longer than the guard, and Stop comes late: its second counts from its own drawing.
      await emit({});
      await page.locator("#message").focus();
      await page.waitForTimeout(second);
      await emit(working("two"));
      await press();
      await page.mouse.move(...spot);
      await page.mouse.down();
      await page.waitForTimeout(second);
      await page.mouse.up();
      await asked(1, "a press in the first second does nothing, also when it is held");
      // The key that sends: on a phone Enter makes a line (#307).
      await page.locator("#message").press(width < 700 ? "Control+Enter" : "Enter");
      await asked(1, "the sending key in the empty box stops nothing");
      assert.equal(await notice.isVisible(), true, "the sending key in the empty box says why");
      await emit({});
      await emit(working("two"));
      await press();
      await asked(1, "a Stop that comes back has a new first second");
      await page.waitForTimeout(second);
      await emit(working("two"));
      await press();
      assert.equal(await asked(2, "a new press after it stops, also after a redraw"), "/api/control");
      assert.equal(await focused(), "message", "a press leaves the focus in the text");
      assert.match(await notice.textContent(), /^Stopping/);
      await press();
      await sends[1].fulfill({ json: { ok: true } });
      await emit({});
      await page.waitForFunction(() => document.querySelector("#notice").textContent.startsWith("Stopped"));
      await asked(2, "one press for one turn");

      // The keyboard: the focus goes from one button to the other, and a key has the same guard.
      await page.locator("#send").focus();
      await emit(working("three"));
      assert.equal(await focused(), "stop-turn");
      await page.keyboard.press("Enter");
      await asked(2, "a key in the first second does nothing");
      await page.waitForTimeout(second);
      await page.keyboard.press("Space");
      assert.equal(await asked(3, "a key after it stops"), "/api/control");
      const sentence = "The turn ended.";
      await sends[2].fulfill({ status: 422, json: { error: sentence } });
      await page.waitForFunction(text => document.querySelector("#notice").textContent === text, sentence);
      assert.equal(await focused(), "stop-turn", "a gray Stop keeps the focus");
      await emit({});
      assert.equal(await focused(), "send");
    }, width);
  });
}

test("ComposerBox passes on what the person does, and a blocked Send still answers", async () => {
  await withPage([], async page => {
    const calls = () => page.evaluate(() => window.calls.splice(0));
    const field = page.locator("#box-host textarea");
    const send = page.locator("#box-host button[type=submit]");

    await mount(page, { kind: "session", draft: "Hello", controls: { stop, multiline: false } });
    assert.equal(await send.getAttribute("title"), "Send");
    assert.equal(await send.getAttribute("aria-disabled"), null);
    await field.press("Enter");
    assert.deepEqual(await calls(), [["submit", "Hello"]]);
    assert.equal(await field.inputValue(), "Hello", "the box leaves the text to its view");
    await field.press("Shift+Enter");
    assert.deepEqual(await calls(), [["refused"]]);
    assert.equal(await field.inputValue(), "Hello");

    // An empty box keeps its Send, in gray.
    await mount(page, { kind: "session" });
    assert.equal(await send.isVisible(), true);
    assert.equal(await send.getAttribute("aria-disabled"), "true");
    assert.equal(await send.getAttribute("title"), "Type a message to send.");

    const reason = "The terminal has a draft.";
    await mount(page, { kind: "session", draft: "Hello", controls: { reason } });
    assert.equal(await send.getAttribute("aria-disabled"), "true");
    assert.equal(await send.getAttribute("title"), reason);
    assert.equal(await send.getAttribute("data-reason"), reason);
    assert.equal(await send.evaluate(node => node.disabled), false, "Send is never natively disabled");
    await field.focus();
    // Playwright will not tap a button marked aria-disabled; a person can, so the tap is forced.
    await send.tap({ force: true });
    assert.deepEqual(await calls(), [["submit", "Hello"]]);
    assert.equal(await field.evaluate(node => node === document.activeElement), true, "a press on Send keeps the focus");
  });
});

// The main pointer is what the test says: `window.setFinger(true)` is a phone, `false` a mouse. The page asks with the
// media query `(pointer: coarse)`, and a change reaches those that listen, as when a tablet gets a mouse.
async function choosePointer(page) {
  await page.evaluate(() => {
    const real = window.matchMedia.bind(window);
    const lists = new Set();
    let finger = false;
    window.matchMedia = query => {
      if (query !== "(pointer: coarse)") return real(query);
      const list = new EventTarget();
      Object.defineProperties(list, { matches: { get: () => finger }, media: { value: query } });
      lists.add(list);
      return list;
    };
    window.setFinger = value => {
      finger = value;
      for (const list of lists) list.dispatchEvent(new Event("change"));
    };
  });
}

test("Enter makes a line under a finger and sends with a mouse; Ctrl+Enter and Cmd+Enter send everywhere", async () => {
  await withPage([], async page => {
    await choosePointer(page);
    const field = page.locator("#box-host textarea");
    const calls = () => page.evaluate(() => window.calls.splice(0).filter(([name]) => name !== "input"));
    const setFinger = value => page.evaluate(finger => window.setFinger(finger), value);
    const hint = () => field.getAttribute("enterkeyhint");
    const sent = [["submit", "Hello"]];

    for (const finger of [true, false]) {
      await setFinger(finger);
      for (const kind of ["session", "room"]) {
        for (const [key, sends] of [["Enter", !finger], ["Shift+Enter", false], ["Control+Enter", true], ["Meta+Enter", true]]) {
          const name = `${finger ? "a finger" : "a mouse"}, ${kind}, ${key}`;
          await mount(page, { kind, viewId: name, draft: "Hello" });
          assert.equal(await hint(), finger ? "enter" : "send", name);
          await field.evaluate(node => { node.focus(); node.setSelectionRange(node.value.length, node.value.length); });
          await field.press(key);
          assert.deepEqual(await calls(), sends ? sent : [], name);
          assert.equal(await field.inputValue(), sends ? "Hello" : "Hello\n", name);
        }
        await mount(page, { kind, viewId: `arrow ${finger} ${kind}`, draft: "Hello\nRivet" });
        await page.locator("#box-host button[type=submit]").click();
        assert.deepEqual(await calls(), [["submit", "Hello\nRivet"]]);
      }
    }

    // The pointer is asked at the press, not at the start: the same box, and a mouse that came since.
    await setFinger(true);
    await mount(page, { kind: "session", draft: "Hello" });
    await setFinger(false);
    await field.press("Enter");
    assert.deepEqual(await calls(), sent);
    await page.waitForFunction(() => document.querySelector("#box-host textarea").getAttribute("enterkeyhint") === "send");

    // A view that takes one line: no key makes a line, so Enter sends under a finger too.
    await setFinger(true);
    await mount(page, { kind: "session", draft: "Hello", controls: { multiline: false } });
    assert.equal(await hint(), "send");
    await field.press("Enter");
    assert.deepEqual(await calls(), sent);
    await field.press("Shift+Enter");
    assert.deepEqual(await calls(), [["refused"]]);

    for (const finger of [true, false]) {
      await setFinger(finger);
      // An input method in the middle of a word: its Enter takes the word, and the box does nothing.
      await mount(page, { kind: "room", viewId: `word ${finger}`, draft: "Hello" });
      await field.evaluate(node => { node.focus(); node.setSelectionRange(2, 2); });
      for (const extra of [{ isComposing: true }, { keyCode: 229 }, { isComposing: true, ctrlKey: true }]) {
        const stopped = await field.evaluate((node, init) => {
          const event = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true, ...init });
          node.dispatchEvent(event);
          return event.defaultPrevented;
        }, extra);
        assert.deepEqual([stopped, await calls()], [false, []], JSON.stringify(extra));
      }
      // An open mention list takes Enter on the way down and marks it (room-feed/mention-picker.js): the box
      // neither sends nor makes a line.
      await page.evaluate(() => document.querySelector("#box-host form").addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.shiftKey && !event.ctrlKey && !event.metaKey) event.preventDefault();
      }, true));
      await field.press("Enter");
      assert.deepEqual([await calls(), await field.inputValue()], [[], "Hello"], `an open list, finger ${finger}`);
    }
  });
});

test("a text of several lines that the server refuses comes back into the box, with the server's sentence", async () => {
  await withPage([session], async (page, sends) => {
    await page.waitForFunction(() => window.testStream);
    await page.evaluate(data => window.testEmit(data), ready);
    const input = page.locator("#message");
    const sentence = "An invented sentence of the server.";
    const refuse = async (index, text) => {
      await input.fill(text);
      await input.press("Control+Enter");
      for (let round = 0; sends.length <= index && round < 500; round += 1) await page.waitForTimeout(10);
      assert.equal(sends[index].request().postDataJSON().text, text);
      await sends[index].fulfill({ status: 422, json: { error: sentence } });
    };

    await refuse(0, "One\n\nTwo");
    await page.waitForFunction(text => document.querySelector("#message").value === text, "One\n\nTwo");
    assert.equal(await page.locator("#notice").textContent(), sentence);
    assert.equal(await page.locator(".message.user").count(), 0, "no row for a text that is back in the box");

    // One line that the server refuses stays a row that was not sent, as before.
    await refuse(1, "One line");
    await page.getByText("Not sent.", { exact: false }).first().waitFor();
    assert.equal(await input.inputValue(), "");
    assert.equal(await page.locator(".message.user").count(), 1);
  });
});

test("a room keeps one text for each view in the store, and shows no Stop", async () => {
  await withPage([], async page => {
    const drafts = () => page.evaluate(async () => (await import("/core/store.js")).getState().drafts);
    const field = page.locator("#box-host textarea");
    await mount(page, { kind: "room", viewId: "side table", controls: { stop } });
    assert.equal(await page.locator("#box-host .stop-turn").count(), 0);
    assert.equal(await page.locator("#message").count(), 1, "a room's field does not repeat the id of the session's");
    await field.fill("For the side table");
    await field.press("Shift+Enter");
    assert.equal(await field.inputValue(), "For the side table\n");
    assert.deepEqual(await drafts(), { "side table": "For the side table\n" });

    await page.evaluate(() => window.drawBox({ viewId: "long table" }));
    assert.equal(await field.inputValue(), "");
    assert.equal(await page.locator("#box-host .send-button").getAttribute("aria-disabled"), "true");
    await page.evaluate(() => window.drawBox());
    assert.equal(await field.inputValue(), "For the side table\n");

    // Another part of the room view changes the text, and the box draws it.
    await page.evaluate(async () => {
      const { writeDraft } = await import("/composer/box.js");
      writeDraft("side table", text => `@everyone ${text.trim()}`);
    });
    await page.waitForFunction(() => document.querySelector("#box-host textarea").value === "@everyone For the side table");
  });
});
