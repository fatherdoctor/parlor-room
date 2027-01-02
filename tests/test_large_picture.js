// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The large view of a picture: its size, its button, the zoom with fingers, mouse and keys, and what closes it. Every route is
// answered here, and no request leaves the test. The pictures are made here; every message is invented.
// tests/test_chat_pictures.js has the button, Escape and the back key, and tests/test_room_image.js the same view in a room.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const policy = /"Content-Security-Policy", "([^"]+)"/.exec(
  fs.readFileSync(path.join(__dirname, "../parlor_room/server.py"), "utf8"))[1];
const VIEWS = [
  { viewport: { width: 390, height: 844 }, colorScheme: "light" },
  { viewport: { width: 844, height: 390 }, colorScheme: "dark" },
  { viewport: { width: 1280, height: 720 }, colorScheme: "light" },
];
const WIDE = [1600, 400], TALL = [600, 2400], SMALL = [60, 48];

const pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

// Not page.waitForFunction: the page's header can block the way it runs a check.
async function until(check, words) {
  for (const end = Date.now() + 10000; Date.now() < end; await pause(20)) if (await check()) return;
  assert.fail(`not in time: ${words}`);
}

const near = (value, expected, words, off = 1) =>
  assert.ok(Math.abs(value - expected) <= off, `${words}: ${value}, not ${expected}`);

// Opens a chat with one message for each picture of `sizes`.
async function withPictures(sizes, { viewport, colorScheme }, run) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport, colorScheme, isMobile: true, hasTouch: true });
    const page = await context.newPage();
    const problems = [];
    page.on("pageerror", error => problems.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(address) {
          super();
          this.address = address;
          this.readyState = 1;
          window.testStream = this;
        }

        close() {}
      };
    });
    const idOf = index => String(index).padStart(32, "0");
    await page.route(`${origin}/**`, route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/") {
        return route.fulfill({ path: path.join(web, "index.html"), contentType: "text/html",
          headers: { "Content-Security-Policy": policy } });
      }
      if (url.pathname === "/api/sessions") {
        return route.fulfill({ json: { sessions: [{ id: "rivet", label: "Rivet", send: true }] } });
      }
      if (url.pathname === "/api/picture") {
        const [width, height] = sizes[Number(url.searchParams.get("id"))];
        return route.fulfill({ contentType: "image/svg+xml", body: `<svg xmlns="http://www.w3.org/2000/svg" width="${width}"
          height="${height}"><rect width="100%" height="100%" fill="white"/></svg>` });
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(`${origin}/#s=rivet`);
    await until(() => page.evaluate(() => Boolean(window.testStream?.address.endsWith("=rivet"))), "the stream");
    await until(() => page.evaluate(() => Boolean(document.documentElement.dataset.look)), "the look");
    await page.evaluate(events => {
      window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify({ status: "Connected", send: true,
        generation: "gen-1", pictures: true, submissions: [], events }) }));
    }, sizes.map(([width, height], index) => ({ id: `e${index}`, kind: "message", role: "assistant", text: "One",
      timestamp: 1797724800, pictures: [{ id: idOf(index), width, height, removed: false }] })));

    const view = page.locator("dialog.image-view[open]");
    const look = () => page.evaluate(() => {
      const box = node => node.getBoundingClientRect().toJSON();
      const dialog = document.querySelector("dialog.image-view[open]");
      const button = dialog.querySelector("button");
      const at = box(button);
      return { dialog: box(dialog), picture: box(dialog.querySelector("img")), button: at,
        onTop: button.contains(document.elementFromPoint(at.x + at.width / 2, at.y + at.height / 2)),
        page: { zoom: window.visualViewport.scale, box: box(document.querySelector("#composer")),
          scroll: document.querySelector(".history").scrollTop } };
    });
    const client = await context.newCDPSession(page);
    const touch = (type, ...points) => client.send("Input.dispatchTouchEvent", { type,
      touchPoints: points.map(([x, y], id) => ({ x, y, id })) });
    const tools = { page, view, look, touch,
      picture: async () => (await look()).picture,
      open: async index => {
        await page.locator(`[data-message-id="e${index}"] .picture-open`).click();
        await until(() => view.locator("img").evaluate(node => node.naturalWidth > 0).catch(() => false), "the picture");
        // Longer than the time of a double tap.
        await pause(400);
      },
      close: async () => {
        await view.getByRole("button", { name: "Close" }).click();
        await view.waitFor({ state: "detached" });
        await until(() => page.evaluate(() => !window.history.state?.largePicture), "the history");
      },
      tap: async point => {
        await touch("touchStart", point);
        await touch("touchEnd");
      },
      drag: async (from, to) => {
        await touch("touchStart", from);
        await touch("touchMove", [(from[0] + to[0]) / 2, (from[1] + to[1]) / 2]);
        await touch("touchMove", to);
        await touch("touchEnd");
      },
      grown: (width, words) => until(async () => Math.abs((await look()).picture.width - width) <= 1, words),
    };
    await run(tools);
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
}

// Which part of the picture is at a point of the window.
const partAt = (box, [x, y]) => [(x - box.x) / box.width, (y - box.y) / box.height];
const samePart = (before, one, after, two, words) => partAt(after, two).forEach((part, index) =>
  near(part, partAt(before, one)[index], words, .01));

test("the sums keep the point between the fingers, the limits of the size and the edges", async () => {
  const { WHOLE, movedPlace, wholeSize } = await import(pathToFileURL(path.join(web, "lib/pictures.js")).href);
  const space = { width: 400, height: 800 };
  const at = (x, y, spread = 1) => ({ x, y, spread });
  for (const [name, size, from, start, now, expected] of [
    ["twice around a point", [800, 1600], WHOLE, at(100, 50, 50), at(100, 50, 100), { scale: 2, x: -100, y: -50 }],
    ["the fingers go on together", [800, 1600], WHOLE, at(100, 50, 50), at(120, 60, 100), { scale: 2, x: -80, y: -40 }],
    ["four times at most", [800, 1600], WHOLE, at(0, 0), at(0, 0, 99), { scale: 4, x: 0, y: 0 }],
    ["the natural size when that is larger", [4000, 8000], WHOLE, at(0, 0), at(0, 0, 99), { scale: 10, x: 0, y: 0 }],
    ["the middle at the smallest size", [800, 1600], { scale: 2, x: 200, y: 400 }, at(0, 0, 100), at(90, 9, 1), WHOLE],
    ["no further than the edge", [800, 1600], { scale: 2, x: 0, y: 0 }, at(0, 0), at(900, -900), { scale: 2, x: 200, y: -400 }],
    ["a side that fits stays in the middle", [800, 200], { scale: 2, x: 0, y: 0 }, at(0, 0), at(50, 50), { scale: 2, x: 50, y: 0 }],
  ]) {
    const moved = movedPlace(from, start, now, wholeSize({ width: size[0], height: size[1] }, space), space);
    for (const key of ["scale", "x", "y"]) near(moved[key], expected[key], `${name}, ${key}`, 1e-6);
  }
});

for (const options of VIEWS) {
  const { width, height } = options.viewport;
  const middle = [width / 2, height / 2];
  // Twice the window, so that the whole picture covers it: no edge limits a zoom around a point.
  const FULL = [width * 2, height * 2];

  test(`a picture is whole, and the button lies in the corner of the window: ${width} by ${height}`, async () => {
    await withPictures([WIDE, TALL, SMALL, FULL], options, async ({ page, view, look, open, close }) => {
      for (const [index, [name, size]] of [["wide", WIDE], ["tall", TALL], ["small", SMALL], ["full", FULL]].entries()) {
        await open(index);
        const { dialog, picture, button, onTop } = await look();
        assert.deepEqual([dialog.x, dialog.y, dialog.width, dialog.height], [0, 0, width, height], `${name}: the whole window`);
        assert.equal(await view.getByRole("heading").count(), 0, "there is no head");
        const part = Math.min(1, width / size[0], height / size[1]);
        near(picture.width, size[0] * part, `${name}, the width`);
        near(picture.height, size[1] * part, `${name}, the height`);
        near(picture.x + picture.width / 2, middle[0], `${name}, the middle`);
        near(picture.y + picture.height / 2, middle[1], `${name}, the middle`);
        assert.deepEqual([button.width, button.height], [44, 44]);
        assert.ok(button.top >= 0 && button.top <= 16 && button.right <= width && button.right >= width - 16, "in the corner");
        assert.ok(onTop, `${name}: the button is over the picture`);
        await close();
      }

      await open(0);
      const ground = await view.evaluate(node => {
        const pen = document.createElement("canvas").getContext("2d");
        pen.fillStyle = getComputedStyle(node).backgroundColor;
        pen.fillRect(0, 0, 1, 1);
        return [...pen.getImageData(0, 0, 1, 1).data];
      });
      assert.ok(ground.slice(0, 3).every(value => value < 40) && ground[3] === 255, `near black: ${ground}`);
      await page.keyboard.press("0");
      const ring = await view.getByRole("button", { name: "Close" }).evaluate(node => {
        // It has the focus since the opening with the mouse; a new one counts as one of the keyboard.
        node.blur();
        node.focus();
        const { outlineStyle, outlineWidth } = getComputedStyle(node);
        return [outlineStyle, outlineWidth];
      });
      assert.deepEqual(ring, ["solid", "2px"], "the focus is seen");
      await view.locator("img").evaluate(node => { node.dispatchEvent(new Event("error")); });
      const words = view.getByText("Picture not available");
      await words.waitFor();
      assert.equal(await words.evaluate(node => getComputedStyle(node).color), "rgb(255, 255, 255)");
    });
  });

  test(`fingers zoom and move the picture, and only the picture: ${width} by ${height}`, async () => {
    await withPictures([FULL, WIDE, SMALL], options, async ({ page, view, look, picture, touch, open, close, tap, drag, grown }) => {
      await open(0);
      const before = await look();
      const still = async words => {
        const now = await look();
        assert.deepEqual([now.button, now.page, now.dialog], [before.button, before.page, before.dialog], words);
        assert.ok(now.onTop, `${words}: the button is over the picture`);
      };
      const [x, y] = [middle[0] + 40, middle[1] + 20];

      // The fingers go apart, and on together by 30 and 10 px.
      await touch("touchStart", [x - 40, y], [x + 40, y]);
      await touch("touchMove", [x - 60, y + 5], [x + 90, y + 5]);
      await touch("touchMove", [x - 70, y + 10], [x + 130, y + 10]);
      await grown(width * 2.5, "the fingers enlarge it");
      samePart(before.picture, [x, y], await picture(), [x + 30, y + 10], "the point between the fingers");
      await still("after the zoom");
      await touch("touchEnd");

      // One finger moves it, and stops at its edges.
      const placed = await picture();
      await drag([x, y], [x - 50, y - 30]);
      await until(async () => Math.abs((await picture()).x - placed.x + 50) <= 1, "one finger moves it");
      for (const [from, to, edges] of [
        [[20, 80], [width - 20, height - 20], box => [box.left, box.top]],
        [[width - 20, height - 20], [20, 80], box => [box.right - width, box.bottom - height]],
      ]) {
        for (let times = 0; times < 6; times++) await drag(from, to);
        await until(async () => edges(await picture()).every(edge => Math.abs(edge) <= 1), "it stops at its edges");
      }
      await still("after the moves");

      // Back to the smallest size: the whole picture in the middle.
      await touch("touchStart", [20, y], [width - 20, y]);
      await touch("touchMove", [middle[0] - 60, y], [middle[0] + 60, y]);
      await touch("touchMove", [middle[0] - 10, y], [middle[0] + 10, y]);
      await touch("touchEnd");
      await grown(width, "the smallest size");
      near((await picture()).x, 0, "in the middle again");

      await pause(400);
      await tap([x, y]);
      await pause(400);
      assert.deepEqual(await picture(), before.picture, "a single tap does nothing");
      await tap([x, y]);
      await tap([x, y]);
      await grown(width * 2.5, "a double tap enlarges");
      samePart(before.picture, [x, y], await picture(), [x, y], "the spot of the double tap");
      await pause(400);
      await tap([x, y]);
      await tap([x, y]);
      await grown(width, "the next double tap shows the whole picture");
      await still("after the double taps");
      await close();

      // The small one leaves the ground free. The end of a pinch there is no tap on it.
      await open(2);
      const beside = [30, height - 30];
      await touch("touchStart", [middle[0] - 10, middle[1]], [middle[0] + 10, middle[1]]);
      await touch("touchMove", beside, [middle[0] + 10, middle[1]]);
      await touch("touchMove", beside);
      await touch("touchEnd");
      await pause(400);
      assert.equal(await view.count(), 1, "the end of a pinch closes nothing");
      await page.keyboard.press("0");
      await grown(SMALL[0], "the small one is whole");
      await tap(beside);
      await view.waitFor({ state: "detached" });
      await pause(400);
      assert.equal(await page.locator("dialog[open], .show-actions").count(), 0, "the tap does not reach the conversation");
      assert.equal(await page.locator(".picture-open").last().evaluate(node => node === document.activeElement), true);
    });
  });

  test(`the mouse and the keys zoom and move the picture: ${width} by ${height}`, async () => {
    await withPictures([FULL, WIDE], options, async ({ page, view, look, picture, open, close, grown }) => {
      await open(0);
      const before = await look();
      const point = [middle[0] - 50, middle[1] + 30];
      await page.mouse.move(...point);
      await page.mouse.wheel(0, -200);
      await until(async () => (await picture()).width > width * 1.2, "the wheel enlarges");
      samePart(before.picture, point, await picture(), point, "the point under the mouse");
      await page.mouse.wheel(0, 5000);
      await grown(width, "the wheel ends at the whole picture");

      await page.mouse.dblclick(...point);
      await grown(width * 2.5, "a double click enlarges");
      samePart(before.picture, point, await picture(), point, "the spot of the double click");
      const placed = await picture();
      await page.mouse.down();
      await page.mouse.move(point[0] + 40, point[1] - 30, { steps: 4 });
      await page.mouse.up();
      await until(async () => Math.abs((await picture()).x - placed.x - 40) <= 1, "a drag moves");
      near((await picture()).y, placed.y - 30, "a drag moves");

      await page.keyboard.press("0");
      await grown(width, "0 shows the whole picture");
      await page.keyboard.press("-");
      await page.keyboard.press("ArrowRight");
      await pause(100);
      assert.deepEqual(await picture(), before.picture, "the whole picture gets no smaller and stays in the middle");
      await page.keyboard.press("+");
      await page.keyboard.press("+");
      await until(async () => (await picture()).width > width * 1.2, "+ enlarges");
      for (const [key, side, sign] of [["ArrowRight", "x", -1], ["ArrowLeft", "x", 1], ["ArrowDown", "y", -1], ["ArrowUp", "y", 1]]) {
        const from = (await picture())[side];
        await page.keyboard.press(key);
        await until(async () => ((await picture())[side] - from) * sign > 5, key);
      }
      const large = (await picture()).width;
      await page.keyboard.press("-");
      await until(async () => (await picture()).width < large - 5, "- makes it smaller");
      const { button, page: under } = await look();
      assert.deepEqual([button, under], [before.button, before.page], "the page and the button stay");
      await close();

      // The largest size: four times the whole picture, or the natural size when that is larger.
      for (const [index, size] of [FULL, WIDE].entries()) {
        await open(index);
        for (let times = 0; times < 12; times++) await page.keyboard.press("+");
        await grown(Math.max(4 * Math.min(size[0], width), size[0]), "the largest size");
        await close();
      }
      assert.equal(await view.count(), 0);
    });
  });
}
