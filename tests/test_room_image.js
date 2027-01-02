// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The image of a room message and of a draft. The two image routes are answered here, and no request leaves the test.
// The pictures are the page's own icons; every message is invented. The page has the security header of server.py,
// because a preview that needs a blob: address would work only without it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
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
      const words = `${width}x${height}: ${JSON.stringify(box)}`;
      assert.ok(box.width > 20 && box.width <= Math.min(width, 22 * 16 * width / height) + 1, words);
      assert.ok(Math.abs(box.height - Math.min(12 * 16, box.width * height / width)) <= 1, words);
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

for (const [viewport, limit] of [[{ width: 390, height: 844 }, 130], [{ width: 1280, height: 800 }, 192]]) {
  test(`an image has a low height and its full width, sent or on its way: ${viewport.width} px`, async () => {
    const near = (value, expected, words) => assert.ok(Math.abs(value - expected) <= 1, `${words}: ${value}, not ${expected}`);
    // `kept` is the width that the image had before its height got a limit; without it the bubble decides.
    const table = [
      { name: "a tall screenshot", size: [390, 844], kept: 22 * 16 * 390 / 844 },
      { name: "a wide photo", size: [1600, 400] },
      { name: "a tiny picture", size: [60, 48], kept: 60 },
    ].flatMap(shape => [{ ...shape, make: own }, { ...shape, make: message }]);
    await withRoom(async ({ page, emit }) => {
      await until(() => page.evaluate(() => Boolean(document.documentElement.dataset.look)), "the look");
      const messages = table.map(({ make }, index) => make(index + 1));
      await emit(snapshotOf(messages, Object.fromEntries(table.map(({ size }, index) =>
        [messages[index].id, record(index + 1, ...size)]))));
      for (const [index, { name, size: [width, height], kept }] of table.entries()) {
        const words = `${name}, ${messages[index].role}`;
        const box = await page.locator(`[data-seq="${index + 1}"] .image img`).boundingBox();
        if (kept) near(box.width, kept, `${words}, the width`);
        else assert.ok(box.width > viewport.width / 2, `${words}, the width: ${box.width}`);
        near(box.height, Math.min(limit, box.width * height / width), `${words}, the height`);
      }

      // The picture of a message that the room does not have yet: a square of 160 pixels.
      await addImage(page, large);
      await field(page).fill("Look at this");
      await field(page).press("Enter");
      const local = page.locator('.message[data-role="operator"] .image canvas');
      await local.waitFor();
      const box = await local.boundingBox();
      near(box.width, 160, "on its way, the width");
      near(box.height, Math.min(limit, 160), "on its way, the height");
    }, { viewport });
  });
}

// The view is the one of a chat: tests/test_large_picture.js has the rest of it.
test("an image opens whole in a view that covers the window, and closing it returns to the image", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([own(1)], { [hexId("aa", 1)]: record(1) }));
    const view = page.locator("dialog.image-view[open]");
    const image = view.locator("img");
    const width = async () => Math.round((await image.boundingBox()).width);
    for (const [name, close] of [
      ["the button", () => view.getByRole("button", { name: "Close" }).click()],
      ["Escape", () => page.keyboard.press("Escape")],
      ["the back key", () => page.evaluate(() => window.history.back())],
      ["a click beside the image", () => page.mouse.click(20, 820)],
    ]) {
      await page.getByRole("button", { name: "Image from You" }).click();
      await view.waitFor();
      assert.equal(await view.getAttribute("aria-label"), "Image from You");
      assert.equal(await view.getByRole("heading").count(), 0, "there is no head");
      assert.deepEqual(await view.boundingBox(), { x: 0, y: 0, width: 390, height: 844 });
      await until(() => image.evaluate(node => node.naturalWidth > 0), "the image");
      const whole = await image.boundingBox();
      assert.deepEqual([whole.x, whole.y, whole.width, whole.height].map(Math.round), [0, 227, 390, 390]);
      assert.equal(await image.evaluate(node => getComputedStyle(node).borderTopLeftRadius), "0px", "no corner is cut");
      const button = await view.getByRole("button", { name: "Close" }).boundingBox();
      assert.deepEqual([button.width, button.height], [44, 44]);
      await page.mouse.dblclick(195, 422);
      await until(async () => await width() === 975, "the double click");
      assert.deepEqual(await view.getByRole("button", { name: "Close" }).boundingBox(), button);
      await page.mouse.dblclick(195, 422);
      await until(async () => await width() === 390, "the next double click");
      await close();
      await view.waitFor({ state: "detached" });
      await until(() => page.evaluate(() => !window.history.state?.largePicture), "the history");
      assert.equal(await page.locator(".image-open").evaluate(node => node === document.activeElement), true, name);
    }
    await page.getByRole("button", { name: "Image from You" }).click();
    await view.waitFor();
    await image.evaluate(node => node.dispatchEvent(new Event("error")));
    const missing = view.getByText("Picture not available");
    await missing.waitFor();
    assert.equal(await missing.evaluate(node => getComputedStyle(node).color), "rgb(255, 255, 255)");
    await view.getByRole("button", { name: "Close" }).click();
  }, { viewport: { width: 390, height: 844 } });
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

// After an upload that worked and a send that the room refused, Edit looks at the box. One table of its three
// shapes: a photo of the next message alone, a text alone, and an empty box. Edit sends nothing in every one.
test("Edit keeps a photo and its caption together, and a box that holds either stays", async () => {
  const table = [
    { box: "a second photo alone", put: async page => {
      await addImage(page, large);
      await draft(page).locator("canvas").waitFor();
    } },
    { box: "text alone", put: async page => { await field(page).fill("A text of its own"); } },
    { box: "an empty box", put: async () => {} },
  ];
  for (const { box, put } of table) {
    await withRoom(async ({ page, emit, count }) => {
      await emit(fixture);
      await addImage(page, small);
      await field(page).fill("The first caption");
      await field(page).press("Enter");
      await until(() => count("send") === 1, "the send");
      await again(page).waitFor();
      await put(page);
      await again(page).click();
      const menu = page.getByRole("dialog", { name: "Not sent" });
      await menu.getByRole("menuitem", { name: "Edit" }).click();
      if (box === "an empty box") {
        await menu.waitFor({ state: "detached" });
        await until(() => field(page).inputValue().then(value => value === "The first caption"), "the caption");
        await draft(page).getByRole("button", { name: "Remove the image" }).waitFor();
        assert.equal(await again(page).count(), 0, "the row of the message goes");
      } else {
        await menu.getByText("Send or clear your draft first.").waitFor();
        assert.equal(await field(page).inputValue(), box === "text alone" ? "A text of its own" : "", box);
        assert.equal(await draft(page).locator("canvas").count(), box === "a second photo alone" ? 1 : 0, box);
        assert.equal(await again(page).count(), 1, "the row of the message stays");
      }
      assert.deepEqual([count("upload"), count("send")], [1, 1], `${box}: Edit sends nothing`);
    }, { send: route => route.fulfill({ status: 409, json: { error: "other" } }) });
  }
});

// A message with text and no photo: its refusal has no photo to bring back, so Edit leaves the box with no image group.
test("Edit of a refused text-only message brings the caption back and leaves no image in the box", async () => {
  await withRoom(async ({ page, emit, count }) => {
    await emit(fixture);
    await field(page).fill("Just words");
    await field(page).press("Enter");
    await until(() => count("send") === 1, "the send");
    await again(page).waitFor();
    await again(page).click();
    const menu = page.getByRole("dialog", { name: "Not sent" });
    await menu.getByRole("menuitem", { name: "Edit" }).click();
    await menu.waitFor({ state: "detached" });
    await until(() => field(page).inputValue().then(value => value === "Just words"), "the caption");
    assert.equal(await draft(page).count(), 0, "no image group at all");
    assert.equal(await again(page).count(), 0, "the row of the message goes");
    assert.deepEqual([count("upload"), count("send")], [0, 1], "Edit sends nothing");
  }, { send: route => route.fulfill({ status: 409, json: { error: "other" } }) });
});

// A reload loses the local picture. Whether the room can have the message is another question, and only a message whose
// request got no answer warns about it. `leave` brings the message with the photo to the state that the reload meets.
test("a reload keeps the text of a message with a photo, and warns only when the room may have it", async () => {
  const caption = "What is on this one?";
  const row = page => page.locator('.feed .message[data-role="operator"]').filter({ hasText: caption });
  const post = async (page, text) => {
    await field(page).fill(text);
    await field(page).press("Enter");
  };
  const postPhoto = async page => {
    await addImage(page, small);
    await post(page, caption);
  };
  const silent = () => new Promise(() => {});
  const table = [
    { name: "a pending send", warns: true, send: silent, leave: async ({ page, count }) => {
      await postPhoto(page);
      await until(() => count("send") === 1, "the send");
    } },
    { name: "a new try that waits behind another post", warns: true,
      send: (route, count) => count <= 4 ? route.abort() : silent(), leave: async ({ page, count }) => {
        await postPhoto(page);
        await again(row(page)).waitFor({ timeout: 20000 });
        await post(page, "Another post");
        await until(() => count("send") === 5, "the other post");
        await again(row(page)).click();
        await page.getByRole("menuitem", { name: "Send again" }).click();
        await again(row(page)).waitFor({ state: "detached" });
      } },
    { name: "a queued post that never left", warns: false, send: silent, leave: async ({ page, count }) => {
      await post(page, "Another post");
      await until(() => count("send") === 1, "the other post");
      await postPhoto(page);
      await row(page).waitFor();
      assert.equal(count("upload"), 0, "the photo waits");
    } },
    { name: "a definite refusal", warns: false,
      send: route => route.fulfill({ status: 409, json: { error: "other" } }), leave: async ({ page }) => {
        await postPhoto(page);
        await again(row(page)).waitFor();
      } },
  ];
  for (const { name, warns, send, leave } of table) {
    await withRoom(async ({ page, emit, calls, count }) => {
      await emit(fixture);
      await leave({ page, count });
      const sends = count("send");
      // The second reload reads what the first one wrote.
      for (let reload = 0; reload < 2; reload++) {
        await page.reload();
        await until(() => page.evaluate(() => Boolean(window.testStream)), "the stream");
        await emit(fixture);
        await again(row(page)).waitFor();
      }
      const title = warns ? "Not sure it arrived" : "Not sent";
      assert.equal(await again(row(page)).textContent(), `${title}. Check options`, name);
      assert.equal(await row(page).locator(".receipt").getAttribute("data-word"), warns ? "Not sure" : "Not sent", name);
      await again(row(page)).click();
      const menu = page.getByRole("dialog", { name: title, exact: true });
      const reason = await menu.locator("#not-sent-reason").textContent();
      assert.match(reason, /picture/i, name);
      assert.equal(/look at the room/i.test(reason), warns, `${name}: ${reason}`);
      assert.equal(await menu.getByRole("menuitem", { name: "Send again" }).count(), 0, name);
      assert.equal(await field(page).inputValue(), "", name);
      assert.equal(count("send"), sends, `${name}: a reload sends nothing`);
      if (!warns) return;

      // The room took the first request after all.
      const { client_msg_id } = calls.find(([kind, body]) => kind === "send" && body.text === caption)[1];
      const seq = fixture.messages.at(-1).seq + 1;
      const late = own(seq, { text: caption, client_msg_id });
      await emit({ ...fixture, messages: [...fixture.messages, late], images: { ...fixture.images, [late.id]: record(seq) } });
      await again(row(page)).waitFor({ state: "detached" });
      assert.equal(await row(page).count(), 1, `${name}: one message`);
    }, { send });
  }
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
