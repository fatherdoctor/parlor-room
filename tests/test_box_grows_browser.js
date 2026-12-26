// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The message box has the same height with `field-sizing: content` and in a browser without it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");

const { assets, serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const session = { id: "demo-session", label: "Demo session", send: true };
const ready = { status: "Ready", send: true, generation: "demo-generation", events: [], pending: [] };

// `styled`: the stylesheets keep the property. `supported`: what CSS.supports says about it.
async function openPage(browser, { styled, supported }) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 740 } });
  await page.addInitScript(supported => {
    window.EventSource = class extends EventTarget {
      constructor() {
        super();
        window.testStream = this;
      }

      close() {}
    };
    const supports = CSS.supports.bind(CSS);
    CSS.supports = (...query) => query[0] === "field-sizing" ? supported : supports(...query);
  }, supported);
  await page.route(`${origin}/**`, route => {
    const file = new URL(route.request().url()).pathname;
    if (file === "/api/sessions") return route.fulfill({ json: { sessions: [session] } });
    const sheet = !styled && file.endsWith(".css") && assets.find(asset => asset.route === file);
    if (!sheet) return serveApp(route, file);
    const text = fs.readFileSync(path.join(web, sheet.name), "utf8").replaceAll("field-sizing: content;", "");
    return route.fulfill({ contentType: "text/css", body: text });
  });
  await page.goto(origin);
  await page.waitForFunction(() => window.testStream);
  await page.evaluate(data => window.testStream.dispatchEvent(
    new MessageEvent("snapshot", { data: JSON.stringify(data) })), ready);
  await page.waitForFunction(() => !document.querySelector("#message").disabled);
  return page;
}

// Long enough for the observer of the box and the frame after it.
const drawn = page => page.evaluate(async () => {
  for (let turn = 0; turn < 5; turn += 1) await new Promise(resolve => requestAnimationFrame(resolve));
});

async function wrappedHeight(page) {
  await page.addStyleTag({ content: `
    #message { width: 167px; font: 16px/24px monospace; }
    #message::-webkit-scrollbar { width: 20px; }
  ` });
  const input = page.locator("#message");
  await input.fill("a\n" + "x".repeat(15));
  await drawn(page);
  return (await input.boundingBox()).height;
}

const long = "Some words ".repeat(20);
// A step without a text changes only the width.
const steps = [
  ["one line", 1280, "Hello"],
  ["three lines", 1280, "a\nb\nc"],
  ["past the largest height", 1280, "a\n".repeat(40)],
  ["empty again", 1280, ""],
  ["a long line", 1280, long],
  ["the same line on a phone", 360, null],
  ["three lines on a phone", 360, "a\nb\nc"],
  ["past the largest height on a phone", 360, "a\n".repeat(40)],
];

async function heights(page) {
  const input = page.locator("#message");
  const found = [];
  for (const [, width, text] of steps) {
    await page.setViewportSize({ width, height: 740 });
    if (text !== null) await input.fill(text);
    await drawn(page);
    found.push((await input.boundingBox()).height);
  }
  return found;
}

test("the box has the same heights without the property, and the history keeps its end", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const nativePage = await openPage(browser, { styled: true, supported: true });
    const native = await heights(nativePage);
    assert.ok(native[1] > native[0] && native[2] > native[1], `the box grows: ${native}`);

    // With neither the property nor the script the box stays at one line, so the script is needed.
    const still = await heights(await openPage(browser, { styled: false, supported: true }));
    assert.deepEqual(still, still.map(() => still[0]));

    const page = await openPage(browser, { styled: false, supported: false });
    const measured = await heights(page);
    for (const [index, [name]] of steps.entries()) {
      assert.ok(Math.abs(measured[index] - native[index]) <= 1, `${name}: ${measured[index]}, not ${native[index]}`);
    }

    // One more letter on the same line moves nothing above the box.
    await page.locator("#message").fill("a\nb\nc");
    const left = () => page.locator("#history").evaluate(node => node.scrollHeight - node.scrollTop - node.clientHeight);
    await page.evaluate(() => {
      document.querySelector("#events").style.minHeight = "2200px";
      const history = document.querySelector("#history");
      history.scrollTop = history.scrollHeight;
    });
    assert.ok(await left() <= 1);
    await page.locator("#message").press("d");
    await drawn(page);
    assert.ok(await left() <= 1, "the history is still at its end");

    const nativeWrapped = await wrappedHeight(nativePage);
    assert.ok(nativeWrapped > native[0] && nativeWrapped < native[1]);
    assert.ok(Math.abs(await wrappedHeight(page) - nativeWrapped) <= 1, "a temporary scrollbar adds no line");
  } finally {
    await browser.close();
  }
});
