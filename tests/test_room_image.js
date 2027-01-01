// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The image of a room message and of a draft. The two image routes are answered here, and no request leaves the test.
// The pictures are the page's own icons; every message is invented. The page has the security header of server.py,
// because a preview that needs a blob: address would work only without it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const zlib = require("node:zlib");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const policy = /"Content-Security-Policy", "([^"]+)"/.exec(
  fs.readFileSync(path.join(__dirname, "../parlor_room/server.py"), "utf8"))[1];
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const small = { name: "small.png", mimeType: "image/png", buffer: fs.readFileSync(path.join(web, "icon-192.png")) };
const large = { name: "large.png", mimeType: "image/png", buffer: fs.readFileSync(path.join(web, "icon-512.png")) };

const hexId = (prefix, seq) => `${prefix}${String(seq).padStart(30, "0")}`;
const message = (seq, extra = {}) => ({
  id: hexId("aa", seq), seq, kind: "message", role: "assistant", text: `Message ${seq}`,
  timestamp: 1797724800 + seq, sender_id: "claude-a", mentions: [], ...extra,
});
const own = (seq, extra = {}) => message(seq, { role: "user", sender_id: "operator", ...extra });
const record = (seq, width = 512, height = 512) => ({
  image_id: hexId("5f", seq), type: "image/png", bytes: large.buffer.length, width, height,
});
const snapshotOf = (messages, images = {}) => ({ ...fixture, earlier: null, receipts: {}, images, messages });

const pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

// Not page.waitForFunction: the page's header can block the way it runs a check.
async function until(check, words) {
  for (const end = Date.now() + 10000; Date.now() < end; await pause(20)) if (await check()) return;
  assert.fail(`not in time: ${words}`);
}

const accept = (route, count) => route.fulfill({ json: { ...record(count), sha256: "ab".repeat(32) } });
const picture = route => route.fulfill({ contentType: "image/png", body: large.buffer });
const stored = route => route.fulfill({ json: { ok: true } });

async function withRoom(run, { upload = accept, serve = picture, send = stored, ...options } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 720 }, ...options });
    const problems = [];
    page.on("pageerror", error => problems.push(error.message));
    page.on("console", entry => {
      if (/content security policy/i.test(entry.text())) problems.push(entry.text());
    });
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          window.testStream = this;
        }

        close() {}
      };
    });
    // Each request of the page in its order: ["upload", query, type] or ["send", body].
    const calls = [];
    const count = kind => calls.filter(([name]) => name === kind).length;
    await page.route(`${origin}/**`, route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.pathname === "/") {
        return route.fulfill({ path: path.join(web, "index.html"), contentType: "text/html",
          headers: { "Content-Security-Policy": policy } });
      }
      if (url.pathname === "/api/sessions") return route.fulfill({ json: { sessions: [desk] } });
      if (url.pathname === "/api/room/image" && request.method() === "POST") {
        calls.push(["upload", Object.fromEntries(url.searchParams), request.headers()["content-type"]]);
        return upload(route, count("upload"));
      }
      if (url.pathname === "/api/room/image") return serve(route, url.searchParams);
      if (url.pathname === "/api/room/send") {
        calls.push(["send", request.postDataJSON()]);
        return send(route, count("send"));
      }
      return serveApp(route, url.pathname);
    });
    await page.goto(origin);
    await until(() => page.evaluate(() => Boolean(window.testStream)), "the stream");
    const emit = async data => {
      await page.evaluate(value => {
        window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) }));
      }, data);
      await page.locator(`.feed [data-seq="${data.messages.at(-1).seq}"]`).waitFor({ state: "attached" });
    };
    await run({ page, emit, calls, count });
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
}

const field = page => page.locator(".room .composer textarea");
const draft = page => page.locator(".draft-image");
const note = (page, hasText) => page.locator(".draft-image [role=alert]", { hasText });

async function addImage(page, file) {
  const opened = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Add an image" }).click();
  const chooser = await opened;
  assert.equal(await chooser.element().getAttribute("accept"), "image/png,image/jpeg,image/webp");
  await chooser.setFiles(file);
}

// Pastes into the text field, or drops onto it, files that are made in the page. Answers whether the page took them.
const hand = (page, kind, files, text = "") => field(page).evaluate((node, { kind, files, text }) => {
  const data = new DataTransfer();
  for (const { type, size } of files) data.items.add(new File([new Uint8Array(size)], "file", { type }));
  if (text) data.setData("text/plain", text);
  const options = { bubbles: true, cancelable: true };
  const event = kind === "paste" ? new ClipboardEvent("paste", { ...options, clipboardData: data })
    : new DragEvent("drop", { ...options, dataTransfer: data });
  return !node.dispatchEvent(event);
}, { kind, files, text });

// --- The image of a message ---

test("an image has its words and its place before it loads, and the feed does not jump", async () => {
  const waiting = [];
  await withRoom(async ({ page, emit }) => {
    // One wider than the feed, one taller than the limit and one that fits.
    const sizes = [[2000, 1000], [600, 3000], [120, 90]];
    // The look has type sizes of its own, so the rows move once when it arrives.
    await until(() => page.evaluate(() => Boolean(document.documentElement.dataset.look)), "the look");
    const messages = [...Array(9).keys()].map(index => own(index + 1));
    await emit(snapshotOf(messages, Object.fromEntries(sizes.map(([width, height], index) =>
      [messages[index + 5].id, record(index + 6, width, height)]))));
    const images = page.locator(".message .body > figure.image img");
    assert.equal(await images.count(), 3);
    for (const [index, [width, height]] of sizes.entries()) {
      const image = images.nth(index);
      assert.equal(await image.getAttribute("alt"), "Image from You");
      assert.equal(await image.getAttribute("width"), String(width));
      assert.equal(await image.getAttribute("height"), String(height));
      assert.equal(await image.getAttribute("loading"), "lazy");
      assert.equal(await image.getAttribute("src"), `/api/room/image?room=desk&id=${hexId("5f", index + 6)}`);
      const box = await image.boundingBox();
      const tall = Math.min(box.width, width) / (width / height) > 12 * 16;
      assert.ok(box.width > 20 && box.width <= width && box.height <= 12 * 16 + 1, `${width}x${height}: ${JSON.stringify(box)}`);
      assert.ok(tall ? Math.abs(box.height - 12 * 16) <= 1 : Math.abs(box.width / box.height - width / height) < 0.1,
        `${width}x${height}: ${JSON.stringify(box)}`);
    }
    const layout = () => page.locator(".feed").evaluate(node => [node.scrollHeight, node.scrollTop,
      ...Array.from(node.querySelectorAll(".message"), row => row.getBoundingClientRect().top)]);
    await images.last().scrollIntoViewIfNeeded();
    await until(() => waiting.length > 0, "the first request for an image");
    const before = await layout();
    let open = true;
    const answering = (async () => {
      while (open) {
        for (const route of waiting.splice(0)) await picture(route);
        await pause(10);
      }
    })();
    try {
      await until(() => images.last().evaluate(node => node.complete && node.naturalWidth > 0), "the image");
      assert.deepEqual(await layout(), before);
    } finally {
      open = false;
      await answering;
    }
  }, { serve: route => { waiting.push(route); } });
});

test("the room viewer fits the window and keeps zoom and movement on the picture", async () => {
  const sizes = [[2000, 500], [300, 3600], [120, 90]];
  const pictures = sizes.map(([width, height]) => solidPng(width, height));
  const rows = sizes.map((_, index) => own(index + 1));
  const images = Object.fromEntries(rows.map((row, index) => [row.id, record(index + 1, ...sizes[index])]));
  const near = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1, `${actual} should be near ${expected}`);

  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(rows, images));
    const view = page.getByRole("dialog", { name: "Image from You" });
    const image = view.getByRole("img");
    const close = view.getByRole("button", { name: "Close" });
    const openers = page.getByRole("button", { name: "Image from You" });
    const open = async index => {
      await until(() => page.evaluate(() => !history.state?.largePicture), "the previous view history");
      await openers.nth(index).click();
      await until(() => image.evaluate((node, width) => node.naturalWidth === width, sizes[index][0]), "the opened image");
    };
    for (const [width, height, colorScheme] of [[390, 844, "light"], [844, 390, "dark"], [1280, 720, "light"]]) {
      await page.setViewportSize({ width, height });
      await page.emulateMedia({ colorScheme });
      for (const [index, [naturalWidth, naturalHeight]] of sizes.entries()) {
        await open(index);
        const fit = Math.min(1, width / naturalWidth, height / naturalHeight);
        assert.deepEqual(await view.boundingBox(), { x: 0, y: 0, width, height });
        const box = await image.boundingBox();
        near(box.width, naturalWidth * fit);
        near(box.height, naturalHeight * fit);
        near(box.x * 2 + box.width, width);
        near(box.y * 2 + box.height, height);
        assert.equal(await view.getByRole("heading").count(), 0);
        const surface = await view.evaluate(node => {
          const style = getComputedStyle(node);
          // Drawn, because the browser can write a mixed color in more than one form.
          const pen = document.createElement("canvas").getContext("2d");
          pen.fillStyle = style.backgroundColor;
          pen.fillRect(0, 0, 1, 1);
          return { edge: [style.borderTopWidth, style.borderRadius, style.padding, style.margin].map(parseFloat),
            shade: [...pen.getImageData(0, 0, 1, 1).data] };
        });
        assert.deepEqual(surface.edge, [0, 0, 0, 0]);
        assert.ok(surface.shade[3] === 255 && surface.shade.slice(0, 3).every(channel => channel < 32), String(surface.shade));
        const button = await close.boundingBox();
        assert.deepEqual([button.width, button.height], [44, 44]);
        assert.ok(button.y >= 0 && button.y <= 16 && width - button.x - button.width <= 16);
        await close.click();
        await view.waitFor({ state: "detached" });
        assert.ok(await openers.nth(index).evaluate(node => node === document.activeElement));
      }
    }

    await open(0);
    const start = await image.boundingBox();
    const button = await close.boundingBox();
    const feedPosition = () => page.locator(".feed").evaluate(node => node.scrollTop);
    const scroll = await feedPosition();
    const touch = steps => page.evaluate(steps => {
      for (const [type, pointerId, clientX, clientY] of steps) {
        document.elementFromPoint(clientX, clientY).dispatchEvent(new PointerEvent(`pointer${type}`, {
          bubbles: true, pointerType: "touch", pointerId, button: 0, clientX, clientY,
        }));
      }
    }, steps);
    await touch([
      ["down", 1, 550, 360], ["down", 2, 650, 360],
      ["move", 1, 520, 360], ["move", 2, 720, 360],
    ]);
    let box = await image.boundingBox();
    near(box.width, start.width * 2);
    near(box.x + box.width / 2, 700);
    assert.deepEqual(await close.boundingBox(), button);
    assert.ok(await close.evaluate(node => {
      const { x, y } = node.getBoundingClientRect();
      return node.contains(document.elementFromPoint(x + 22, y + 22));
    }));
    assert.equal(await feedPosition(), scroll);
    await touch([["up", 2, 720, 360], ["move", 1, 520, 30], ["up", 1, 520, 30]]);
    // Synthetic pointers make no click of their own.
    await page.locator(".image-stage").dispatchEvent("click", { clientX: 520, clientY: 30 });
    assert.equal(await view.count(), 1);
    await page.keyboard.press("0");
    assert.deepEqual(await image.boundingBox(), start);

    const taps = [["down", 1, 600, 360], ["up", 1, 600, 360]];
    await touch(taps);
    assert.deepEqual(await image.boundingBox(), start);
    // Start a separate pair after the first tap has expired.
    await pause(350);
    await touch([...taps, ...taps]);
    near((await image.boundingBox()).width, start.width * 2.5);
    await touch([...taps, ...taps]);
    assert.deepEqual(await image.boundingBox(), start);

    await page.mouse.dblclick(600, 360);
    near((await image.boundingBox()).width, start.width * 2.5);
    await page.mouse.dblclick(600, 360);
    await page.keyboard.press("+");
    near((await image.boundingBox()).width, start.width * 1.25);
    await page.keyboard.press("ArrowRight");
    near((await image.boundingBox()).x, -208);
    await page.keyboard.press("Control+0");
    near((await image.boundingBox()).x, -208);
    await page.keyboard.press("-");
    assert.deepEqual(await image.boundingBox(), start);
    await page.mouse.move(600, 360);
    await page.mouse.wheel(0, -2000);
    await until(async () => (await image.boundingBox()).width === start.width * 4, "the wheel zoom limit");
    box = await image.boundingBox();
    near(box.x + box.width / 2, 760);
    for (let count = 0; count < 2; count++) {
      await page.mouse.move(50, 360);
      await page.mouse.down();
      await page.mouse.move(1250, 360);
      await page.mouse.up();
    }
    near((await image.boundingBox()).x, 0);
    await page.keyboard.press("0");
    await page.mouse.click(12, 12);
    await view.waitFor({ state: "detached" });
    assert.equal(await feedPosition(), scroll);

    await open(1);
    await page.mouse.move(640, 360);
    await page.mouse.wheel(0, -2000);
    await until(async () => Math.abs((await image.boundingBox()).height - 3600) < 1, "the natural size zoom limit");
    await page.keyboard.press("Escape");
    await view.waitFor({ state: "detached" });
    await open(2);
    await page.evaluate(() => history.back());
    await view.waitFor({ state: "detached" });
  }, { serve: (route, query) => {
    const index = rows.findIndex((_, index) => hexId("5f", index + 1) === query.get("id"));
    return route.fulfill({ contentType: "image/png", body: pictures[index] });
  } });
});

test("a removed image is words, and one that did not load can be loaded again", async () => {
  let gone = true;
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([own(1), own(2)], { [hexId("aa", 1)]: { removed: true }, [hexId("aa", 2)]: record(2) }));
    const removed = page.locator('[data-seq="1"] figure.image');
    assert.equal(await removed.textContent(), "Image removed");
    assert.equal(await removed.locator("img, button").count(), 0);

    const failed = page.locator('[data-seq="2"] figure.image');
    await failed.getByText("The image did not load.").waitFor();
    assert.equal(await failed.getAttribute("data-failed"), "true");
    gone = false;
    await failed.getByRole("button", { name: "Load again" }).click();
    await until(() => failed.locator("img").evaluate(node => node.complete && node.naturalWidth === 512), "the second try");
    assert.equal(await failed.getAttribute("data-failed"), null);
  }, { serve: route => gone ? route.fulfill({ status: 503, json: { error: "policy_unavailable" } }) : picture(route) });
});

test("a full-size image that did not load says what to do, and the next open can show it", async () => {
  let gone = true;
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([own(1)], { [hexId("aa", 1)]: record(1) }));
    // The image in the feed fails too, so the browser has no loaded copy and the view must ask for its own.
    await page.locator('figure.image[data-failed="true"]').waitFor();
    const opener = page.locator(".image-open");
    const view = page.locator("dialog.image-view[open]");
    await opener.click();
    await view.getByText(/close.*try again/i).waitFor();
    assert.equal(await view.locator("img").count(), 0, "no broken image stands beside the words");
    await view.getByRole("button", { name: "Close" }).click();
    await view.waitFor({ state: "detached" });
    assert.equal(await opener.evaluate(node => node === document.activeElement), true);

    gone = false;
    await opener.click();
    const image = view.locator("img");
    await image.waitFor();
    await until(() => image.evaluate(node => node.complete && node.naturalWidth === 512), "the image of the next open");
    assert.equal(await view.getByText(/try again/i).count(), 0);
  }, { serve: route => gone ? route.fulfill({ status: 503, json: { error: "policy_unavailable" } }) : picture(route) });
});

// --- The image of a draft ---

test("the image is uploaded before the send, with the client_msg_id of the send", async () => {
  await withRoom(async ({ page, emit, calls }) => {
    await emit(fixture);
    assert.equal(await draft(page).count(), 0);
    await addImage(page, small);
    await draft(page).locator("canvas").waitFor();
    assert.equal(await draft(page).locator(".draft-size").textContent(), `192 × 192, ${Math.ceil(small.buffer.length / 1024)} KiB`);
    assert.ok(await draft(page).locator("canvas").evaluate(node =>
      node.getContext("2d").getImageData(0, 0, node.width, node.height).data.some(value => value > 0)), "the preview is drawn");
    assert.equal(calls.length, 0, "nothing goes out before Send");
    await draft(page).getByText("Write a message to send with the image.").waitFor();

    await field(page).fill("@claude-a what is this?");
    await field(page).press("Enter");
    await draft(page).waitFor({ state: "detached" });
    assert.equal(await field(page).inputValue(), "");
    // The picture stands in the message at once, before the room has it.
    await page.locator('.message[data-role="operator"] .image canvas').last().waitFor();
    await until(() => calls.length === 2, "the send");
    assert.deepEqual(calls.map(([kind]) => kind), ["upload", "send"]);
    const [[, query, type], [, body]] = calls;
    assert.equal(type, "image/png");
    assert.match(query.client_msg_id, /^[0-9a-f]{32}$/);
    assert.deepEqual(query, { room: "desk", client_msg_id: body.client_msg_id });
    assert.equal(body.image, hexId("5f", 1));

    await field(page).fill("And without one");
    await field(page).press("Enter");
    await until(() => calls.length === 3, "the next send");
    assert.equal("image" in calls[2][1], false, "the image went out once");
  });
});

test("a refused upload puts the text and the image back into the box, and shows its reason", async () => {
  const refusals = [
    [413, { error: "body_too_large" }, "at most 10 MiB"],
    [415, { error: "image_type" }, "PNG, JPEG and WebP images only"],
    [422, { error: "invalid_image" }, "damaged"],
    [507, { error: "image_store_full" }, "no space"],
    [507, {}, "no space"],
  ];
  await withRoom(async ({ page, emit, count }) => {
    await emit(fixture);
    await addImage(page, small);
    await field(page).fill("Look at this");
    for (const [index, [status, , words]] of refusals.entries()) {
      await field(page).press("Enter");
      await until(() => count("upload") === index + 1, `upload ${index + 1}`);
      await note(page, words).waitFor();
      assert.equal(await field(page).inputValue(), "Look at this", String(status));
      assert.equal(await draft(page).getByRole("button", { name: "Remove the image" }).count(), 1);
    }
    // Longer than the wait before the first repeat of a post with no answer.
    await pause(1300);
    assert.equal(count("upload"), refusals.length, "a refusal is not repeated by itself");
    assert.equal(count("send"), 0, "no message goes out without its image");
  }, { upload: (route, count) => route.fulfill({ status: refusals[count - 1][0], json: refusals[count - 1][1] }) });
});

const again = page => page.locator(".receipt .again");

test("a second try keeps the client_msg_id and the upload; the next message has its own", async () => {
  await withRoom(async ({ page, emit, calls, count }) => {
    await emit(fixture);
    await addImage(page, small);
    await field(page).fill("The same words");
    await field(page).press("Enter");
    await until(() => count("send") === 1, "the send");
    await again(page).waitFor();
    assert.equal(await again(page).textContent(), "Not sent. Check options");
    const first = calls.at(-1)[1];
    await again(page).click();
    await page.getByRole("menuitem", { name: "Send again" }).click();
    await until(() => count("send") === 2, "the second try");
    assert.deepEqual(calls.at(-1)[1], first);
    assert.equal(count("upload"), 1);

    await again(page).waitFor();
    await addImage(page, large);
    await field(page).fill("The same words");
    await field(page).press("Enter");
    await until(() => count("send") === 3, "the next message");
    const next = calls.at(-1)[1];
    assert.notEqual(next.client_msg_id, first.client_msg_id);
    assert.equal(next.image, hexId("5f", 2));
    assert.equal(calls.at(-2)[1].client_msg_id, next.client_msg_id);
  }, { send: route => route.fulfill({ status: 409, json: { error: "other" } }) });
});

test("a reload during a send keeps the text and says that the picture is lost", async () => {
  await withRoom(async ({ page, emit, count }) => {
    await emit(fixture);
    await addImage(page, small);
    await field(page).fill("Look at this");
    await field(page).press("Enter");
    await until(() => count("send") === 1, "the send");
    await page.reload();
    await until(() => page.evaluate(() => Boolean(window.testStream)), "the stream");
    await emit(fixture);
    await again(page).waitFor();
    await again(page).click();
    const menu = page.getByRole("dialog", { name: "Not sent" });
    await menu.getByText("The picture is lost.").waitFor();
    assert.equal(await menu.getByRole("menuitem", { name: "Send again" }).count(), 0);
    assert.equal(await page.locator('.message[data-role="operator"]').last().locator(".copy").textContent(), "Look at this");
    assert.equal(await field(page).inputValue(), "");
  }, { send: () => new Promise(() => {}) });
});

test("a picture can be pasted or dropped, and a file that the room refuses is named at once", async () => {
  await withRoom(async ({ page, emit, calls }) => {
    await emit(fixture);
    const png = { type: "image/png", size: 2048 };
    assert.equal(await hand(page, "paste", [png], "Copied words"), false, "text with a picture of itself is text");
    assert.equal(await draft(page).count(), 0);

    assert.equal(await hand(page, "drop", [{ type: "image/gif", size: 2048 }]), true);
    await note(page, "PNG, JPEG and WebP images only").waitFor();
    assert.equal(await draft(page).locator("canvas").count(), 0);
    await draft(page).getByRole("button", { name: "Close the note" }).click();
    await draft(page).waitFor({ state: "detached" });

    assert.equal(await hand(page, "paste", [png]), true);
    // These bytes are no picture, so there is no preview; the size stands alone.
    await until(async () => await draft(page).locator(".draft-size").textContent() === "2 KiB", "the pasted image");
    assert.equal(await hand(page, "drop", [{ type: "image/jpeg", size: 10 * 1024 * 1024 + 1 }]), true);
    await note(page, /^The other file was not added\..*at most 10 MiB/).waitFor();
    assert.equal(await draft(page).locator(".draft-size").textContent(), "2 KiB", "the first image stays");
    assert.equal(await hand(page, "drop", [{ type: "image/webp", size: 1024 }, png]), true);
    await note(page, "A message holds one image.").waitFor();
    assert.equal(await draft(page).locator(".draft-size").textContent(), "1 KiB");
    assert.deepEqual(calls, []);
  });
});

test("on a phone the text keeps its width with an image in the draft and in the feed", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await addImage(page, large);
    await draft(page).locator("canvas").waitFor();
    await field(page).fill("A draft");
    const sizes = await page.locator(".room .composer").evaluate(form => {
      const box = node => node.getBoundingClientRect();
      return { inner: form.clientWidth, text: box(form.querySelector("textarea")).toJSON(),
        plus: box(form.querySelector(".add-button")).top, top: box(form).top,
        draft: box(document.querySelector(".draft-image")).bottom, page: document.documentElement.scrollWidth };
    });
    assert.ok(sizes.text.width >= sizes.inner * 0.85, `the text has ${sizes.text.width} of ${sizes.inner} px`);
    assert.ok(sizes.plus >= sizes.text.bottom, "the button for an image stands below the text");
    assert.ok(sizes.draft <= sizes.top, "the preview is above the box");
    assert.ok(sizes.page <= 360, "the page does not scroll sideways");
    const remove = await draft(page).getByRole("button").boundingBox();
    assert.ok(remove.width >= 44 && remove.height >= 44, "Remove keeps its tap area");
    const image = await page.locator(".message .image img").boundingBox();
    assert.ok(image.x + image.width <= 360 && image.width > 100, "the image fits the phone");
  }, { viewport: { width: 360, height: 740 }, isMobile: true, hasTouch: true });
});

function solidPng(width, height) {
  const crc = data => {
    let sum = 0xffffffff;
    for (const byte of data) {
      sum ^= byte;
      for (let bit = 0; bit < 8; bit++) sum = (sum >>> 1) ^ (sum & 1 ? 0xedb88320 : 0);
    }
    return (sum ^ 0xffffffff) >>> 0;
  };
  const part = (name, data) => {
    const body = Buffer.concat([Buffer.from(name, "latin1"), data]);
    const size = Buffer.alloc(4), sum = Buffer.alloc(4);
    size.writeUInt32BE(data.length);
    sum.writeUInt32BE(crc(body));
    return Buffer.concat([size, body, sum]);
  };
  const head = Buffer.alloc(13);
  head.writeUInt32BE(width, 0);
  head.writeUInt32BE(height, 4);
  head.set([8, 2, 0, 0, 0], 8);
  const line = Buffer.from([0, ...Array(width).fill([40, 80, 200]).flat()]);
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), part("IHDR", head),
    part("IDAT", zlib.deflateSync(Buffer.concat(Array(height).fill(line)))), part("IEND", Buffer.alloc(0))]);
}

test("a room image keeps its width and caps its height at phone and desktop widths, and a tap opens it whole", async () => {
  const tall = solidPng(300, 600);
  const rows = [own(1), message(2), own(3), own(4), own(5)];
  const images = {
    [rows[0].id]: record(1, 300, 600),
    [rows[1].id]: record(2, 300, 600),
    [rows[2].id]: record(3, 2000, 400),
    [rows[3].id]: record(4, 120, 90),
    // Lower than the button of a finger: it is not cut.
    [rows[4].id]: record(5, 2000, 100),
  };
  for (const [width, height, limit] of [[390, 844, 130], [1280, 800, 192]]) {
    await withRoom(async ({ page, emit }) => {
      await until(() => page.evaluate(() => Boolean(document.documentElement.dataset.look)), "the look");
      await emit(snapshotOf(rows, images));
      const boxes = await page.locator(".feed .message[data-seq]").evaluateAll(nodes => Object.fromEntries(nodes.map(row => {
        const img = row.querySelector("figure.image img");
        return [row.dataset.seq, img ? { ...img.getBoundingClientRect().toJSON(), fit: getComputedStyle(img).objectFit } : null];
      })));
      const capped = b => Math.abs(b.width - 176) <= 1 && Math.abs(b.height - limit) <= 1 && b.fit === "cover";
      for (const [seq, ok] of [
        ["1", capped],
        ["2", capped],
        ["3", b => Math.abs(b.width / b.height - 5) < 0.05 && b.height < limit && b.width > 300],
        ["4", b => Math.abs(b.width - 120) <= 1 && Math.abs(b.height - 90) <= 1],
        ["5", b => Math.abs(b.height - b.width / 20) <= 1],
      ])assert.ok(ok(boxes[seq]), `${width} seq ${seq}: ${JSON.stringify(boxes[seq])}`);
      await page.locator('.feed [data-seq="1"] .image-open').click();
      const full = await page.locator("dialog.image-view[open] img").boundingBox();
      assert.ok(Math.abs(full.width - 300) <= 1 && Math.abs(full.height - 600) <= 1, `${width} full: ${JSON.stringify(full)}`);
    }, { viewport: { width, height }, serve: route => route.fulfill({ contentType: "image/png", body: tall }) });
  }
});
