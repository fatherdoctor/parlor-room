// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Pictures in a chat with one agent: the "+", the bubble and the large view. Every route is answered here, and no request
// leaves the test. The pictures are made here, small and in one color; every message is invented. The page has the security
// header of server.py, because a preview that needs a blob: address would work only without it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const zlib = require("node:zlib");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const policy = /"Content-Security-Policy", "([^"]+)"/.exec(
  fs.readFileSync(path.join(__dirname, "../parlor_room/server.py"), "utf8"))[1];
const sessions = ["Rivet", "Moss"].map(label => ({ id: label.toLowerCase(), label, send: true }));
const MIB = 1024 * 1024;

// --- The files of the test ---

function checksum(data) {
  let sum = 0xffffffff;
  for (const byte of data) {
    sum ^= byte;
    for (let bit = 0; bit < 8; bit++) sum = (sum >>> 1) ^ (sum & 1 ? 0xedb88320 : 0);
  }
  return (sum ^ 0xffffffff) >>> 0;
}

function chunk(name, data) {
  const body = Buffer.concat([Buffer.from(name, "latin1"), data]);
  const size = Buffer.alloc(4), sum = Buffer.alloc(4);
  size.writeUInt32BE(data.length);
  sum.writeUInt32BE(checksum(body));
  return Buffer.concat([size, body, sum]);
}

function png(width, height, color) {
  const head = Buffer.alloc(13);
  head.writeUInt32BE(width, 0);
  head.writeUInt32BE(height, 4);
  head.set([8, 2, 0, 0, 0], 8);
  const line = Buffer.from([0, ...Array(width).fill(color).flat()]);
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", head),
    chunk("IDAT", zlib.deflateSync(Buffer.concat(Array(height).fill(line)))), chunk("IEND", Buffer.alloc(0))]);
}

const COLORS = [[200, 40, 40], [40, 160, 60], [40, 80, 200], [200, 170, 30], [150, 60, 170]];
const files = count => COLORS.slice(0, count).map((color, index) =>
  ({ name: `picture-${index + 1}.png`, mimeType: "image/png", buffer: png(80 + index * 20, 60, color) }));
// One red pixel.
const gif = [71, 73, 70, 56, 57, 97, 1, 0, 1, 0, 128, 0, 0, 255, 0, 0, 0, 0, 0,
  44, 0, 0, 0, 0, 1, 0, 1, 0, 0, 2, 2, 68, 1, 0, 59];

// --- The page and its server ---

const pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

// Not page.waitForFunction: the page's header can block the way it runs a check.
async function until(check, words) {
  for (const end = Date.now() + 10000; Date.now() < end; await pause(20)) if (await check()) return;
  assert.fail(`not in time: ${words}`);
}

const hexId = (prefix, count) => `${prefix}${String(count).padStart(30, "0")}`;
const record = count => ({ id: hexId("5f", count), origin: "person", type: "image/png", size: 100, width: 80, height: 60,
  sha256: "ab".repeat(32), caption: "", removed: false });
const event = (id, role, text, extra = {}) => ({ id, kind: "message", role, text, timestamp: 1797724800, ...extra });
const first = event("e1", "assistant", "Hello, I am here.");
const snapshot = (extra = {}) => ({ status: "Connected", send: true, generation: "gen-1", pictures: true, submissions: [],
  events: [first], ...extra });
const shown = (count, width = 80, height = 60) => ({ id: hexId("5f", count), width, height, removed: false });

const accept = (route, count) => route.fulfill({ json: record(count) });
const serve = route => route.fulfill({ contentType: "image/png", body: png(80, 60, COLORS[0]) });
const delivered = route => route.fulfill({ json: { ok: true, state: "delivered" } });
const silent = () => new Promise(() => {});

// `agents` is the list that the server gives, and a test can change it. Null: the server refuses this browser.
async function withChat(run, { upload = accept, picture = serve, send = delivered, agents = sessions, ...options } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 720 }, ...options });
    const page = await context.newPage();
    const problems = [];
    page.on("pageerror", error => problems.push(error.message));
    page.on("console", entry => {
      if (/content security policy/i.test(entry.text())) problems.push(entry.text());
    });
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
      // What the page really uploads: the body of such a request does not always reach the test.
      window.uploads = [];
      const real = window.fetch.bind(window);
      window.fetch = async (address, init) => {
        if (String(address).startsWith("/api/picture?") && init?.body) {
          const bitmap = await createImageBitmap(init.body);
          const canvas = document.createElement("canvas");
          Object.assign(canvas, { width: bitmap.width, height: bitmap.height });
          const pen = canvas.getContext("2d");
          pen.drawImage(bitmap, 0, 0);
          const text = new TextDecoder("latin1").decode(await init.body.arrayBuffer());
          window.uploads.push({ type: init.body.type, size: init.body.size, width: bitmap.width, height: bitmap.height,
            place: text.includes("Exif"), top: [...pen.getImageData(Math.floor(bitmap.width / 2), 0, 1, 1).data] });
        }
        return real(address, init);
      };
    });
    // Each request in its order: ["upload", query] or ["send", body].
    const calls = [];
    const count = kind => calls.filter(([name]) => name === kind).length;
    await page.route(`${origin}/**`, route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.pathname === "/") {
        return route.fulfill({ path: path.join(web, "index.html"), contentType: "text/html",
          headers: { "Content-Security-Policy": policy } });
      }
      if (url.pathname === "/api/sessions") {
        return route.fulfill(agents ? { json: { sessions: agents } } : { status: 401, json: { error: "unauthorized" } });
      }
      if (url.pathname === "/api/picture" && request.method() === "POST") {
        calls.push(["upload", Object.fromEntries(url.searchParams)]);
        return upload(route, count("upload"));
      }
      if (url.pathname === "/api/picture") return picture(route, url.searchParams);
      if (url.pathname === "/api/send") {
        calls.push(["send", request.postDataJSON()]);
        return send(route, count("send"));
      }
      return serveApp(route, url.pathname);
    });
    const ready = id => until(() => page.evaluate(name => Boolean(window.testStream?.address.endsWith(`=${name}`)), id), `the stream of ${id}`);
    const emit = data => page.evaluate(value => {
      window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) }));
    }, data);
    await page.goto(`${origin}/#s=rivet`);
    if (agents?.length) await ready("rivet");
    await until(() => page.evaluate(() => Boolean(document.documentElement.dataset.look)), "the look");
    await run({ page, emit, ready, calls, count, sent: () => calls.filter(([name]) => name === "send").map(([, body]) => body) });
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
}

const plus = page => page.getByRole("button", { name: "Add a picture" });
const waiting = page => page.locator(".composer-pictures li");
const note = page => page.locator(".picture-note");
const field = page => page.locator("#message");
const again = page => page.locator(".receipt .again");
const mine = page => page.locator('.message[data-role="operator"]');
const word = (page, name) => page.locator(`.receipt[data-word="${name}"]`);

async function choose(page, chosen) {
  const opened = page.waitForEvent("filechooser");
  await plus(page).click();
  await (await opened).setFiles(chosen);
}

async function add(page, count) {
  await choose(page, files(count));
  await until(async () => await page.locator('.composer-pictures li:not([aria-busy="true"]) canvas').count() === count, `${count} pictures`);
}

const press = page => page.locator("#send").click();

// Pastes or drops files that are made in the page. Answers whether the page took them.
const hand = (page, kind, list, text = "") => field(page).evaluate((node, { kind, list, text }) => {
  const data = new DataTransfer();
  for (const { type, bytes } of list) data.items.add(new File([new Uint8Array(bytes)], "file", { type }));
  if (text) data.setData("text/plain", text);
  const options = { bubbles: true, cancelable: true };
  return !node.dispatchEvent(kind === "paste" ? new ClipboardEvent("paste", { ...options, clipboardData: data })
    : new DragEvent("drop", { ...options, dataTransfer: data }));
}, { kind, list, text });

const rows = page => page.locator("#events").evaluate(node => [node.scrollHeight,
  ...Array.from(node.querySelectorAll(".message, .activity, .picture-open"), row => {
    const { top, height, width } = row.getBoundingClientRect();
    return [top, height, width].map(Math.round);
  })]);

// --- The box and the bubble ---

for (const width of [360, 1280]) {
  for (const colorScheme of ["light", "dark"]) {
    test(`up to four pictures wait, go out in their order and stand in the bubble: ${width} px, ${colorScheme}`, async () => {
      const held = [];
      await withChat(async ({ page, emit, calls, sent }) => {
        await emit(snapshot());
        for (const count of [1, 2, 3, 4]) {
          await add(page, count);
          const boxes = await waiting(page).evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
          const text = await field(page).boundingBox();
          assert.ok(boxes.every(box => box.bottom <= text.y + 1 && box.left >= 0 && box.right <= width), `${count} stand above the text`);
          const remove = page.getByRole("button", { name: /^Remove picture/ });
          for (let left = count; left > 0 && count < 4; left--) {
            const box = await remove.first().boundingBox();
            assert.ok(box.width >= 44 && box.height >= 44, "the x has the target of a finger");
            await remove.first().click();
            assert.equal(await waiting(page).count(), left - 1);
          }
        }
        await choose(page, files(1));
        await until(() => note(page).count(), "the line about the fifth");
        assert.equal(await waiting(page).count(), 4, "the fifth is not added");
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);

        await field(page).fill("Look at these");
        await press(page);
        assert.equal(await waiting(page).count(), 0);
        await until(() => calls.length === 5, "four uploads and a send");
        await word(page, "Received").waitFor({ state: "attached" });
        const [body] = sent();
        assert.deepEqual(calls.map(([kind]) => kind), ["upload", "upload", "upload", "upload", "send"]);
        assert.match(body.submission, /^[0-9a-f]{32}$/);
        assert.deepEqual(body.pictures, [1, 2, 3, 4].map(count => hexId("5f", count)));
        assert.equal("again" in body, false);
        assert.equal(await mine(page).locator(".picture-open canvas").count(), 4);

        // The message of the transcript takes the place of the row, and a picture that arrives moves nothing.
        const before = await rows(page);
        await emit(snapshot({ submissions: [{ id: body.submission, state: "delivered", message_id: "prompt-two" }], events: [first,
          event("e2", "user", "Look at these", { message_id: "prompt-two", pictures: [1, 2, 3, 4].map(count => shown(count, 60 + count * 20)) })] }));
        await until(() => held.length === 4, "the four requests");
        assert.equal(await mine(page).count(), 1);
        assert.deepEqual((await rows(page)).slice(1).map(row => row.slice(1)), before.slice(1).map(row => row.slice(1)));
        const empty = await rows(page);
        for (const route of held.splice(0)) await serve(route);
        await until(() => mine(page).locator("img").evaluateAll(nodes => nodes.every(node => node.naturalWidth > 0)), "the pictures");
        assert.deepEqual(await rows(page), empty);
        const grid = await page.locator(".picture-open").evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
        assert.ok(grid[0].top === grid[1].top && grid[2].top > grid[0].top && grid[3].left === grid[1].left, "two columns");
        assert.ok(grid.every(box => box.left >= 0 && box.right <= width));
      }, { viewport: { width, height: 740 }, colorScheme, picture: route => { held.push(route); } });
    });
  }
}

test("a picture is pasted or dropped, a GIF becomes a still, and a broken file is named", async () => {
  await withChat(async ({ page, emit, count }) => {
    await emit(snapshot());
    const still = { type: "image/png", bytes: [...png(8, 8, COLORS[1])] };
    assert.equal(await hand(page, "paste", [still], "Copied words"), false, "text with a picture of itself is text");
    assert.equal(await hand(page, "paste", [still]), true);
    assert.equal(await hand(page, "drop", [{ type: "image/gif", bytes: gif }]), true);
    await until(async () => await waiting(page).locator("canvas").count() === 2, "both pictures");
    assert.equal(await hand(page, "drop", [{ type: "image/png", bytes: [1, 2, 3] }]), true);
    await note(page).getByText("This picture cannot be opened here.").waitFor();
    assert.equal(await waiting(page).count(), 2);
    await press(page);
    await until(() => count("send") === 1, "the send");
    assert.deepEqual((await page.evaluate(() => window.uploads)).map(({ type }) => type), ["image/png", "image/png"]);
  });
});

test("a large photo goes out turned, small and without its place", async () => {
  await withChat(async ({ page, emit, count }) => {
    await emit(snapshot());
    // Its left half is red and the rest is noise. The camera says: turn it by a quarter, so that the left side is on top.
    await field(page).evaluate(async node => {
      const canvas = document.createElement("canvas");
      Object.assign(canvas, { width: 3000, height: 1500 });
      const pen = canvas.getContext("2d");
      const noise = pen.createImageData(3000, 1500);
      for (let index = 0; index < noise.data.length; index++) noise.data[index] = index % 4 === 3 ? 255 : Math.random() * 256;
      pen.putImageData(noise, 0, 0);
      pen.fillStyle = "rgb(255, 0, 0)";
      pen.fillRect(0, 0, 1500, 1500);
      const photo = await new Promise(resolve => { canvas.toBlob(resolve, "image/jpeg", 0.9); });
      const camera = new Uint8Array([0xff, 0xe1, 0, 64, 0x45, 0x78, 0x69, 0x66, 0, 0, 0x4d, 0x4d, 0, 0x2a, 0, 0, 0, 8, 0, 2,
        1, 0x12, 0, 3, 0, 0, 0, 1, 0, 6, 0, 0, 0x88, 0x25, 0, 4, 0, 0, 0, 1, 0, 0, 0, 38, 0, 0, 0, 0,
        0, 1, 0, 1, 0, 2, 0, 0, 0, 2, 0x4e, 0, 0, 0, 0, 0, 0, 0]);
      const data = new DataTransfer();
      data.items.add(new File([photo.slice(0, 2), camera, photo.slice(2)], "photo.jpg", { type: "image/jpeg" }));
      node.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: data }));
    });
    await waiting(page).locator("canvas").waitFor();
    await press(page);
    await until(() => count("send") === 1, "the send");
    const [file] = await page.evaluate(() => window.uploads);
    assert.ok(file.size <= MIB && file.height <= 2000, JSON.stringify(file));
    assert.ok(Math.abs(file.height / file.width - 2) < 0.01, "it is turned");
    assert.ok(file.top[0] > 200 && file.top[1] < 60 && file.top[2] < 60, "the left side is on top");
    assert.equal(file.place, false);
  });
});

// --- What became of the message ---

test("a message that was not sent says why, and the menu can send it again", async () => {
  const unsent = more => route => route.fulfill({ json: { ok: true, state: "unsent", ...more } });
  const refused = (status, error, more) => route => route.fulfill({ status, json: { error, ...more } });
  for (const [name, handlers, words, uploads] of [
    ["an upload that fails", { upload: refused(503, "pictures_unavailable") }, ["The picture did not reach the agent. Nothing was sent."], 2],
    ["a full storage", { upload: refused(507, "pictures_full") }, [/storage.*full.*operator/i], 2],
    ["too many uploads", { upload: refused(429, "rate_limited", { retry_after: 600 }) }, [/10 minutes/], 2],
    ["an upload with no answer", { upload: route => route.abort() }, ["The picture did not reach the agent. Nothing was sent."], 2],
    ["the picture was not taken", { send: unsent() }, ["The picture did not reach the agent. Nothing was sent."], 1],
    ["a draft", { send: unsent({ reason: "draft" }) }, ["The terminal has a draft."], 1],
    ["a draft that is aside", { send: unsent({ reason: "draft", aside: true }) },
      ["The terminal has a draft.", "Your terminal draft was saved. Restore it in the terminal."], 1],
    ["a picture that is still in the terminal", { send: unsent({ reason: "attached" }) },
      ["A picture is still in the box of the terminal. Remove it there."], 1],
    ...[["codex", "Codex"], ["gemini", "Gemini"]].map(([provider, agent]) => [`a step of ${agent} without pictures`,
      { send: unsent({ reason: "picture_later" }), agents: [{ ...sessions[0], provider }] },
      [`${agent} takes no picture in this step. Send it again in a moment.`], 1]),
    ["an upload that is gone", { send: refused(409, "picture_unavailable") }, ["The picture did not reach the agent. Nothing was sent."], 2],
  ]) {
    await withChat(async ({ page, emit, count, sent }) => {
      await emit(snapshot());
      await add(page, 1);
      await field(page).fill("Look at this");
      await press(page);
      await again(page).waitFor();
      assert.equal(await mine(page).locator("canvas").count(), 1, `${name}: the picture stays in the row`);
      const asked = [count("upload"), count("send")];
      await emit(snapshot({ status: "Working" }));
      await pause(200);
      assert.deepEqual([count("upload"), count("send")], asked, `${name}: nothing goes out by itself`);
      await again(page).click();
      const menu = page.getByRole("dialog", { name: "Not sent" });
      for (const part of words) await menu.getByText(part, { exact: false }).waitFor();
      await menu.getByRole("menuitem", { name: "Send again" }).click();
      await until(() => count("upload") + count("send") > asked[0] + asked[1], `${name}: the second try`);
      await again(page).waitFor();
      assert.equal(count("upload"), uploads, name);
      if (handlers.upload) assert.equal(count("send"), 0, `${name}: the text does not go alone`);
      assert.equal(sent().some(body => "again" in body), false, name);
      assert.equal(new Set(sent().map(body => body.submission)).size, sent().length, `${name}: a new try has a new ID`);
    }, handlers);
  }
});

const VIEWS = [{ width: 390, height: 844 }, { width: 1280, height: 720 }];

for (const viewport of VIEWS) {
  test(`a draft that was put aside for a message that arrived is named under the conversation: ${viewport.width} px`, async () => {
    await withChat(async ({ page, emit }) => {
      await emit(snapshot());
      await add(page, 1);
      await press(page);
      await page.locator("#notice").getByText("Your terminal draft was saved. Restore it in the terminal.").waitFor();
    }, { viewport, send: route => route.fulfill({ json: { ok: true, state: "delivered", aside: true } }) });
  });
}

test("a lost answer is uncertain, and Send again sends the message once more", async () => {
  await withChat(async ({ page, emit, count, sent }) => {
    await emit(snapshot());
    await add(page, 1);
    await field(page).fill("Look at this");
    await press(page);
    await again(page).waitFor();
    assert.equal(count("send"), 1);
    const { submission } = sent()[0];
    await emit(snapshot({ submissions: [{ id: submission, state: "unsure" }] }));
    await pause(300);
    assert.equal(count("send"), 1, "no second request by itself");
    await again(page).click();
    const menu = page.getByRole("dialog", { name: "Not sure it arrived" });
    await menu.waitFor();
    assert.equal(count("send"), 1, "opening the menu sends nothing");
    await menu.getByRole("menuitem", { name: "Send again" }).click();
    await until(() => count("send") === 2, "the second send");
    await word(page, "Received").waitFor({ state: "attached" });
    const second = sent()[1];
    assert.equal(second.again, submission);
    assert.notEqual(second.submission, submission);
    assert.deepEqual(second.pictures, sent()[0].pictures);
    assert.equal(count("upload"), 1, "no picture goes up twice");

    // The first one arrived after all. The copies of the second one have IDs of their own.
    const states = [{ id: submission, state: "delivered", message_id: "prompt-two" },
      { id: second.submission, state: "delivered", message_id: "prompt-three" }];
    const unrelated = event("e4", "user", "Look at this", { message_id: "prompt-four", pictures: [shown(8)] });
    const early = event("e2", "user", "Look at this", { message_id: "prompt-two", pictures: [shown(1)] });
    await emit(snapshot({ submissions: states, events: [first, early, unrelated] }));
    assert.equal(await mine(page).count(), 3, "a similar picture from another submission leaves the pending row in place");
    const late = event("e3", "user", "Look at this", { message_id: "prompt-three", pictures: [shown(9)] });
    await emit(snapshot({ submissions: states, events: [first, early, unrelated, late] }));
    await until(async () => await mine(page).locator("img").count() === 3, "each bubble has its picture");
    assert.equal(await mine(page).count(), 3);
  }, { send: (route, count) => count === 1 ? route.abort() : delivered(route) });
});

test("after a reload or a new start of the server the page looks the submission up and sends nothing", async () => {
  for (const reload of [true, false]) {
    let end;
    await withChat(async ({ page, emit, ready, count, sent }) => {
      await emit(snapshot());
      await add(page, 1);
      await field(page).fill("Look at this");
      await press(page);
      await until(() => count("send") === 1, "the send");
      if (reload) {
        await page.reload();
        await ready("rivet");
      } else {
        await end.abort();
        await page.evaluate(() => { window.testStream.dispatchEvent(new Event("error")); });
      }
      const [{ submission }] = sent();
      await emit(snapshot({ submissions: [{ id: submission, state: "asked" }] }));
      await word(page, "Not sure").waitFor();
      assert.equal(await mine(page).locator(".copy").textContent(), "Look at this");
      await emit(snapshot({ submissions: [{ id: submission, state: "delivered" }] }));
      await word(page, "Received").waitFor({ state: "attached" });
      // The transcript's row ID and text can differ from the receipt.
      await emit(snapshot({ submissions: [{ id: submission, state: "delivered", message_id: "prompt-two" }],
        events: [first, event("e2", "user", "Look at  this", { message_id: "prompt-two", pictures: [shown(1)] })] }));
      await mine(page).locator("img").waitFor();
      assert.equal(await mine(page).count(), 1);
      await pause(300);
      assert.deepEqual([count("upload"), count("send")], [1, 1], `reload: ${reload}`);
    }, { send: route => { end = route; } });
  }
});

test("editing a message of pictures alone keeps their order and the uncertain receipt", async () => {
  await withChat(async ({ page, emit, count, sent }) => {
    await emit(snapshot());
    await add(page, 2);
    await press(page);
    await word(page, "Not sure").waitFor();
    await again(page).click();
    await page.getByRole("menuitem", { name: "Edit" }).click();
    await until(async () => await page.locator(".composer-pictures canvas").count() === 2, "the restored pictures");
    assert.equal(await field(page).inputValue(), "");
    assert.equal(await word(page, "Not sure").count(), 1);
    assert.deepEqual([count("upload"), count("send")], [2, 1]);
    await press(page);
    await word(page, "Received").waitFor({ state: "attached" });
    assert.deepEqual(sent().map(body => [body.text, body.pictures]), [
      ["", [record(1).id, record(2).id]],
      ["", [record(3).id, record(4).id]],
    ]);
    const widths = await page.evaluate(() => window.uploads.map(picture => picture.width));
    assert.deepEqual(widths, [80, 100, 80, 100]);
    assert.equal(await word(page, "Not sure").count(), 1);
  }, { send: (route, count) => count === 1 ? route.fulfill({ status: 500 }) : delivered(route) });
});

test("a reload during the upload keeps the text, and a press brings it back into the box", async () => {
  await withChat(async ({ page, emit, ready, count }) => {
    await emit(snapshot());
    await add(page, 1);
    await field(page).fill("Look at this");
    await press(page);
    await until(() => count("upload") === 1, "the upload");
    await page.reload();
    await ready("rivet");
    await emit(snapshot());
    await again(page).click();
    await page.getByRole("menuitem", { name: "Edit" }).click();
    assert.equal(await field(page).inputValue(), "Look at this");
    assert.equal(await mine(page).count(), 0);
    assert.equal(count("send"), 0);
  }, { upload: silent });
});

// --- The conversation ---

test("bubbles with one, three and a removed picture, and a picture of the agent between two groups of steps", async () => {
  const caption = "<b>Plan</b> **of** [Kite](https://example.com)";
  const step = id => ({ id, kind: "tool", role: "system", text: "Read a file", summary: "Read", timestamp: 1797724800 });
  await withChat(async ({ page, emit }) => {
    await emit(snapshot({ events: [first,
      event("e2", "user", "One", { pictures: [shown(1, 320, 160)] }),
      event("e3", "user", "Three", { pictures: [shown(2), shown(3), shown(4)] }),
      event("e4", "user", "Gone", { pictures: [{ ...shown(5), removed: true }] }),
      step("s1"), step("s2"),
      { id: "p1", kind: "picture", role: "system", text: caption, timestamp: 1797724800, pictures: [shown(6, 400, 300)] },
      step("s3")] }));
    const wide = await page.locator('[data-message-id="e2"] .picture-open').boundingBox();
    assert.ok(Math.abs(wide.width / wide.height - 2) < 0.05, "one picture has its own shape");
    assert.equal(await page.locator('[data-message-id="e3"] .picture-open').count(), 3);
    const gone = page.locator('[data-message-id="e4"]');
    assert.equal(await gone.locator(".picture-gone").textContent(), "Picture removed");
    assert.equal(await gone.locator(".copy").textContent(), "Gone");
    assert.equal(await gone.locator("img").count(), 0);

    assert.deepEqual(await page.locator("#events").evaluate(node => [...node.children].slice(-3).map(row =>
      row.classList.contains("activity") ? "steps" : row.dataset.role)), ["steps", "agent", "steps"]);
    const agent = page.locator('[data-message-id="p1"]');
    assert.equal(await agent.locator(".copy").textContent(), caption);
    assert.equal(await agent.locator(".copy *").count(), 0, "a caption is text");
    assert.equal(await agent.locator("img").isVisible(), true);
    assert.equal(await page.getByText("[Image #").count(), 0);
  });
});

test("a picture that is refused says so in its place, and nothing else changes", async () => {
  let refuse = false;
  const asked = [];
  await withChat(async ({ page, emit }) => {
    const one = event("e2", "user", "One", { pictures: [shown(1)] });
    await emit(snapshot({ events: [first, one] }));
    const image = page.locator('[data-message-id="e2"] img');
    await until(() => image.evaluate(node => node.naturalWidth > 0), "the picture");
    refuse = true;
    // Another text of an old message builds the list again. The picture that is there is not asked for a second time.
    await emit(snapshot({ events: [{ ...first, text: "Hello again." }, one] }));
    assert.equal(asked.length, 1);
    await emit(snapshot({ events: [{ ...first, text: "Hello again." }, one, event("e3", "user", "Two", { pictures: [shown(2)] })] }));
    const place = page.locator('[data-message-id="e3"] .picture-open');
    const before = await rows(page);
    await place.getByText("Picture not available").waitFor();
    assert.deepEqual(await rows(page), before);
    assert.ok(await image.evaluate(node => node.naturalWidth > 0));
    refuse = false;
    await place.click();
    await until(() => place.locator("img").evaluate(node => node.naturalWidth > 0).catch(() => false), "a tap tries again");
  }, { picture: (route, query) => {
    asked.push(query.get("id"));
    return refuse ? route.fulfill({ status: 404, json: { error: "no_picture" } }) : serve(route);
  } });
});

test("a tap opens the large view; the button, Escape and the back key close it and the focus comes back", async () => {
  await withChat(async ({ page, emit }) => {
    await emit(snapshot({ events: [first, event("e2", "user", "One", { pictures: [shown(1)] })] }));
    const opener = page.locator(".picture-open");
    const view = page.locator("dialog.image-view[open]");
    for (const [name, close] of [
      ["the button", () => view.getByRole("button", { name: "Close" }).click()],
      ["Escape", () => page.keyboard.press("Escape")],
      ["the back key", () => page.evaluate(() => window.history.back())],
    ]) {
      await opener.click();
      await view.waitFor();
      // The list can be built again while the view is open.
      await emit(snapshot({ events: [{ ...first, text: `Closed with ${name}` },
        event("e2", "user", "One", { pictures: [shown(1)] })] }));
      assert.equal(await view.count(), 1, name);
      await close();
      await view.waitFor({ state: "detached" });
      await until(() => opener.evaluate(node => node === document.activeElement), `the focus after ${name}`);
      await until(() => page.evaluate(() => !window.history.state?.largePicture), `the history after ${name}`);
      assert.equal(new URL(page.url()).hash, "#s=rivet", name);
    }
  });
});

test("a picture keeps its width and caps its height, and a tap opens it whole", async () => {
  const tall = png(300, 600, COLORS[0]);
  const items = [first, ...[["e-tall", [shown(1, 300, 600)]], ["e-wide", [shown(2, 1600, 400)]], ["e-tiny", [shown(3, 120, 90)]],
    ["e-four", [4, 5, 6, 7].map(n => shown(n, 300, 600))]].map(([id, pictures]) => event(id, "user", id, { pictures })),
    { id: "p-tall", kind: "picture", role: "system", text: "Agent", timestamp: 1797724800, pictures: [shown(8, 300, 600)] }];
  for (const [width, height, limit] of [[390, 844, 130], [1280, 800, 192]]) {
    await withChat(async ({ page, emit }) => {
      await emit(snapshot({ events: items }));
      const boxes = await page.locator("#events .message[data-message-id]").evaluateAll(rows => Object.fromEntries(rows.map(row => [
        row.dataset.messageId, [...row.querySelectorAll(".picture-open")].map(b => ({ ...b.getBoundingClientRect().toJSON(), fit: getComputedStyle(b.querySelector("img")).objectFit }))])));
      const capped = ([b]) => Math.abs(b.width - 176) <= 1 && Math.abs(b.height - limit) <= 1 && b.fit === "cover";
      for (const [id, ok] of [["e-tall", capped], ["p-tall", capped],
        ["e-wide", ([b]) => Math.abs(b.width / b.height - 4) < 0.05 && b.height < limit && b.width > 300],
        ["e-tiny", ([b]) => Math.abs(b.width - 120) <= 1 && Math.abs(b.height - 90) <= 1],
        ["e-four", list => list.length === 4 && list.every(b => Math.abs(b.height - limit) <= 1 && b.fit === "cover")]]) assert.ok(ok(boxes[id]), `${width} ${id}: ${JSON.stringify(boxes[id])}`);
      await page.locator('[data-message-id="e-tall"] .picture-open').click();
      const view = page.getByRole("dialog");
      const image = view.getByRole("img");
      await until(() => image.evaluate(node => node.naturalWidth > 0), "the opened picture");
      assert.deepEqual(await view.boundingBox(), { x: 0, y: 0, width, height });
      assert.deepEqual(await image.boundingBox(), { x: (width - 300) / 2, y: (height - 600) / 2, width: 300, height: 600 });
    }, { viewport: { width, height }, picture: route => route.fulfill({ contentType: "image/png", body: tall }) });
  }
});

// --- The chats and the sign-in ---

for (const viewport of VIEWS) {
  test(`the box and its arrow show with an agent and not without one: ${viewport.width} px`, async () => {
    const agents = [];
    await withChat(async ({ page, emit, ready }) => {
      const box = page.locator("#composer");
      const status = page.locator("#session-status-text");
      // The page asks for the list again when it comes into view.
      const relist = (check, words) => until(async () => {
        await page.evaluate(() => { document.dispatchEvent(new Event("visibilitychange")); });
        return check();
      }, words);
      const empty = async words => {
        assert.deepEqual([await box.isVisible(), await page.locator("#send").isVisible()], [false, false], words);
        assert.equal(await page.locator("#events").isVisible(), true, `${words}: the empty view`);
      };
      await until(async () => await status.textContent() === "No agents yet", "the empty view");
      await empty("no agent at the start");
      agents.push(sessions[0]);
      await relist(() => box.isVisible(), "the box of the first agent");
      await ready("rivet");
      await emit(snapshot());
      await until(async () => await field(page).getAttribute("placeholder") === "Message Rivet", "the words of the box");
      assert.deepEqual([await field(page).isEnabled(), await page.locator("#send").isVisible()], [true, true]);
      agents.pop();
      await relist(async () => await status.textContent() === "No agents yet", "the last agent is gone");
      await empty("the last agent is gone");
    }, { agents, viewport });
    await withChat(async ({ page }) => {
      await page.locator("#events").getByText("Ask the owner for a sign-in link.").waitFor();
      assert.equal(await page.locator("#composer").isVisible(), false, "a browser that is not signed in");
    }, { agents: null, viewport });
  });
}

test("each chat keeps its own pictures, and a session that takes none has no +", async () => {
  await withChat(async ({ page, emit, ready, calls, sent }) => {
    const open = async id => {
      await page.evaluate(name => { window.location.hash = `s=${name}`; }, id);
      await ready(id);
    };
    await emit(snapshot());
    await add(page, 2);
    await field(page).fill("For Rivet");
    await open("moss");
    await emit(snapshot({ pictures: false }));
    assert.equal(await plus(page).count(), 0);
    assert.equal(await waiting(page).count(), 0);
    assert.equal(await hand(page, "drop", [{ type: "image/gif", bytes: gif }]), false, "the box leaves the file alone");
    await emit(snapshot());
    await add(page, 1);
    await open("rivet");
    await emit(snapshot());
    assert.equal(await waiting(page).count(), 2);
    assert.equal(await field(page).inputValue(), "For Rivet");
    await press(page);
    await until(() => sent().length === 1, "the send");
    assert.deepEqual(calls.map(([, { session }]) => session), ["rivet", "rivet", "rivet"]);
    await open("moss");
    await emit(snapshot());
    assert.equal(await waiting(page).count(), 1);
  });
});

test("no picture stays in sight when the sign-in has ended", async () => {
  await withChat(async ({ page, emit, count }) => {
    await emit(snapshot({ events: [first, event("e2", "user", "One", { pictures: [shown(1)] })] }));
    await add(page, 1);
    await field(page).fill("Look at this");
    await press(page);
    await until(() => count("upload") === 1, "the upload");
    await page.locator("#events").getByText("Ask the owner for a sign-in link.").waitFor();
    assert.equal(await page.locator("#events :is(img, canvas), .composer-pictures, dialog.image-view").count(), 0);
    assert.equal(await page.locator("#recovered-drafts li").textContent(), "Look at this", "the text is not lost");
    assert.equal(count("send"), 0);
  }, { upload: route => route.fulfill({ status: 401, json: { error: "unauthorized" } }) });
});

test("a text that was refused because the sign-in has ended leaves no copy in the browser tab", async () => {
  await withChat(async ({ page, emit }) => {
    await emit(snapshot());
    await field(page).fill("Only words");
    await press(page);
    await page.locator("#events").getByText("Ask the owner for a sign-in link.").waitFor();
    assert.equal(await page.locator("#recovered-drafts li").textContent(), "Only words");
    assert.equal(await page.evaluate(() => sessionStorage.getItem("parlor-room:outbox:rivet")), null);
  }, { send: route => route.fulfill({ status: 401, json: { error: "unauthorized" } }) });
});
