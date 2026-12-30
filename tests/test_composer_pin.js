// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");


const { serveApp } = require("./web_source.js");

test("phone composer stays pinned during touch scrolling and keyboard resize", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
    // The box shows only with an agent. Its stream gives one snapshot and then a heartbeat each second, as the server does.
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          queueMicrotask(() => this.dispatchEvent(new MessageEvent("snapshot",
            { data: JSON.stringify({ status: "Connected", send: true, generation: "gen-1", events: [] }) })));
          this.beat = setInterval(() => this.dispatchEvent(new Event("heartbeat")), 1000);
        }

        close() { clearInterval(this.beat); }
      };
    });
    await page.route("http://parlor.test/**", route => {
      const file = new URL(route.request().url()).pathname;
      if (file === "/api/sessions") return route.fulfill({ json: { sessions: [{ id: "kite", label: "Kite", send: true }] } });
      return serveApp(route, file);
    });
    await page.goto("http://parlor.test");
    await page.waitForFunction(() => document.querySelector("#message").placeholder === "Message Kite");
    await page.evaluate(() => {
      document.querySelector("#events").style.minHeight = "2200px";
      const input = document.querySelector("#message");
      input.value = "A long draft\n".repeat(30);
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.scrollTop = 0;
      document.querySelector("#history").scrollTop = 0;
    });

    const composer = page.locator("#composer");
    const input = page.locator("#message");
    const header = page.locator(".topbar");
    const history = page.locator("#history");
    const box = await composer.boundingBox();
    const top = await header.boundingBox();
    const historyHeight = (await history.boundingBox()).height;
    const cdp = await page.context().newCDPSession(page);
    async function drag(y, distance) {
      const send = (type, dy) => cdp.send("Input.dispatchTouchEvent", {
        type, touchPoints: type === "touchEnd" ? [] : [{ x: 120, y: y - dy }],
      });
      await send("touchStart", 0);
      for (let i = 1; i <= 8; i++) await send("touchMove", distance * i / 8);
      await send("touchEnd", 0);
    }
    const field = await input.boundingBox();
    await drag(field.y + field.height / 2, 110);
    await page.waitForFunction(() => document.querySelector("#message").scrollTop > 0);
    await drag(box.y + box.height - 8, 120);
    assert.deepEqual(await composer.boundingBox(), box);
    assert.deepEqual(await header.boundingBox(), top);
    assert.equal(await history.evaluate(el => el.scrollTop), 0);
    assert.equal(await page.evaluate(() => window.scrollY), 0);
    await drag(360, 150);
    await page.waitForFunction(() => document.querySelector("#history").scrollTop > 0);
    assert.deepEqual(await composer.boundingBox(), box);

    // Simulate a keyboard changing only the visual viewport. Keep the layout at 844 px.
    async function visibleArea(height, offsetTop, scale = 1) {
      await page.evaluate(({ height, offsetTop, scale }) => {
        Object.defineProperties(window.visualViewport, {
          height: { configurable: true, value: height },
          offsetTop: { configurable: true, value: offsetTop },
          scale: { configurable: true, value: scale },
        });
        window.visualViewport.dispatchEvent(new Event("resize"));
        window.visualViewport.dispatchEvent(new Event("scroll"));
      }, { height, offsetTop, scale });
    }
    await input.focus();
    await visibleArea(500, 0);
    assert.deepEqual(await header.boundingBox(), top);
    const resized = await composer.boundingBox();
    assert.equal(resized.height, box.height);
    assert.equal(resized.y + resized.height, 500);
    assert.equal((await history.boundingBox()).height, historyHeight - 344);
    assert.equal(await history.evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight), 0);
    await visibleArea(500, 20);
    assert.equal((await header.boundingBox()).y, top.y + 20);
    const panned = await composer.boundingBox();
    assert.equal(panned.y + panned.height, 520);
    await visibleArea(250, 70, 2);
    assert.deepEqual(await composer.boundingBox(), panned);
    assert.equal((await header.boundingBox()).y, top.y + 20);
    await visibleArea(844, 0);
    assert.deepEqual(await composer.boundingBox(), box);
  } finally {
    await browser.close();
  }
});

test("pasted text replaces an inline completion and sends its trailing backslash", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const origin = "http://localhost";
    const session = { id: "test-session", label: "Test session", send: true, multiline: false };
    const snapshot = { status: "Ready", send: true, generation: "test-generation" };
    const page = await browser.newPage({ permissions: ["clipboard-read", "clipboard-write"] });
    await page.addInitScript(snapshot => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          queueMicrotask(() => this.dispatchEvent(
            new MessageEvent("snapshot", { data: JSON.stringify(snapshot) }),
          ));
        }

        close() {}
      };
    }, snapshot);
    const attempts = [];
    await page.route(`${origin}/**`, route => {
      const file = new URL(route.request().url()).pathname;
      if (file === "/api/sessions") return route.fulfill({ json: { sessions: [session] } });
      if (file === "/api/send") {
        attempts.push(route.request().postDataJSON());
        return route.fulfill({ status: 204 });
      }
      return serveApp(route, file);
    });

    await page.goto(origin);
    await page.waitForFunction(() => !document.querySelector("#message").disabled);

    const input = page.locator("#message");
    const prefix = "Describe ";
    const pasted = "two spaces  and one backslash\\";
    const expected = prefix + pasted;
    await input.fill(prefix + "inline completion");
    await input.evaluate((el, start) => el.setSelectionRange(start, el.value.length), prefix.length);
    await page.evaluate(text => navigator.clipboard.writeText(text), pasted);
    await input.press("Control+V");
    assert.equal(await input.inputValue(), expected);
    assert.deepEqual(attempts, []);

    const sent = page.waitForResponse(response => new URL(response.url()).pathname === "/api/send");
    await input.press("Enter");
    assert.equal((await sent).status(), 204);
    const [{ id, ...attempt }] = attempts;
    assert.match(id, /^[a-f0-9]{32}$/);
    assert.deepEqual([attempt, attempts.length], [{ session: session.id, text: expected, generation: snapshot.generation }, 1]);
  } finally {
    await browser.close();
  }
});
