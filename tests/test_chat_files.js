// The page tests below run with Playwright and Chromium (set CHROMIUM_PATH for a system browser) and are skipped
// without them, as in tests/test_access_devices.js; the tests that read the page's own modules in a vm run in any case.
// A file in a chat with one agent: the "+", the box before the send, the request and the bubble. Every route is answered here,
// and no request leaves the test. Every file and message is invented. The page has the security header of server.py.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test: runTest } = require("node:test");
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // The tests that read the page's modules in a vm need no browser.
}
// The page tests need Chromium; without Playwright they are skipped, so this file still runs where there is no browser.
const test = (name, fn) => runTest(name, chromium ? {} : { skip: "Playwright is not installed" }, fn);
const { serveApp, web, moduleScript, declarations } = require("./web_source.js");

const origin = "http://localhost";
const policy = /"Content-Security-Policy", "([^"]+)"/.exec(
  fs.readFileSync(path.join(__dirname, "../parlor_room/server.py"), "utf8"))[1];
// A row read back from the storage shows its picture from the server; the test answers that with this one-pixel PNG.
const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC", "base64");
const sessions = [["rivet", "Rivet", "claude"], ["moss", "Moss", "codex"], ["kite", "Kite", "gemini"]]
  .map(([id, label, provider]) => ({ id, label, provider, send: true }));
const MIB = 1024 * 1024;
const KINDS = ["txt", "md", "csv", "pdf", "docx", "xlsx", "pptx", "odt", "ods", "odp"];
const FILES = { kinds: KINDS, notes: { pdf: "asks", docx: "tool" }, asks_over: 200000 };

const SIZES = [
  ["390 px, touch", { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true }],
  ["2560 px", { viewport: { width: 2560, height: 1440 } }],
];

const NOTES = "Bed 1: tomatoes\nBed 2: peas\nBed 3: spinach\n";
const HOSTILE = "<img src=x onerror=window.hurt=1>";
const text = (name, content = NOTES, mimeType = "text/plain") => ({ name, mimeType, buffer: Buffer.from(content) });

const pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

async function until(check, words) {
  for (const end = Date.now() + 10000; Date.now() < end; await pause(20)) if (await check()) return;
  assert.fail(`not in time: ${words}`);
}

const hexId = count => `6e${String(count).padStart(30, "0")}`;
const event = (id, role, words, extra = {}) => ({ id, kind: "message", role, text: words, timestamp: 1797724800, ...extra });
const first = event("e1", "assistant", "Hello, I am here.");
const snapshot = (extra = {}) => ({ status: "Connected", send: true, generation: "gen-1", pictures: true, files: FILES,
  submissions: [], events: [first], ...extra });
const served = (extra = {}) => ({ id: hexId(1), name: "notes.txt", kind: "txt", size: NOTES.length, lines: 3,
  preview: NOTES, cut: false, removed: false, ...extra });

const accept = (route, count) => route.fulfill({ json: { id: hexId(count), name: "x", kind: "txt", size: 1, lines: 1, cut: false } });
const delivered = route => route.fulfill({ json: { ok: true, state: "delivered" } });
const sentOn = route => route.fulfill({ json: { ok: true, state: "sent" } });
const silent = () => new Promise(() => {});

async function withChat(run, { upload = accept, send = sentOn, size = SIZES[1][1], session = "rivet" } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext(size);
    const page = await context.newPage();
    const problems = [];
    page.on("pageerror", error => problems.push(error.message));
    page.on("console", entry => {
      if (/content security policy/i.test(entry.text())) problems.push(entry.text());
    });
    await page.addInitScript(() => {
      // Every route here is answered by the test, and no request leaves it. The page still reads the browser's network
      // state before every send: on a machine without a network the state can be "offline", and the page would then
      // never send at all. The state of the machine must not decide what this file tests.
      Object.defineProperty(navigator, "onLine", { get: () => true });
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
        if (String(address).startsWith("/api/file?") && init?.body) {
          window.uploads.push({ type: init.headers["Content-Type"], text: await init.body.text() });
        }
        return real(address, init);
      };
      // The read of a file waits while a test holds it.
      window.held = [];
      const read = Blob.prototype.arrayBuffer;
      Blob.prototype.arrayBuffer = async function arrayBuffer() {
        if (window.holdReads) await new Promise(resolve => window.held.push(resolve));
        return read.call(this);
      };
    });
    const calls = [];
    const count = kind => calls.filter(([name]) => name === kind).length;
    await page.route(`${origin}/**`, route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.pathname === "/") {
        return route.fulfill({ path: path.join(web, "index.html"), contentType: "text/html",
          headers: { "Content-Security-Policy": policy } });
      }
      if (url.pathname === "/api/sessions") return route.fulfill({ json: { sessions } });
      if (url.pathname === "/api/file") {
        assert.equal(request.method(), "POST", "no request reads a file back");
        calls.push(["upload", Object.fromEntries(url.searchParams)]);
        return upload(route, count("upload"));
      }
      if (url.pathname === "/api/picture") {
        if (request.method() !== "POST") return route.fulfill({ status: 200, contentType: "image/png", body: png });
        calls.push(["upload", Object.fromEntries(url.searchParams)]);
        return upload(route, count("upload"));
      }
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
    const open = async id => {
      await page.evaluate(name => { window.location.hash = `s=${name}`; }, id);
      await ready(id);
    };
    await page.goto(`${origin}/#s=${session}`);
    await ready(session);
    await until(() => page.evaluate(() => Boolean(document.documentElement.dataset.look)), "the look");
    await run({ page, emit, ready, open, calls, count, sent: () => calls.filter(([name]) => name === "send").map(([, body]) => body) });
    assert.equal(await page.evaluate(() => window.hurt), undefined, "no markup of a file ran");
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
}

const plus = page => page.getByRole("button", { name: /^Add a (picture|file)/ });
const field = page => page.locator("#message");
const review = page => page.locator("section.composer-file");
const refusal = page => page.locator(".composer-refusal");
const note = page => page.locator(".picture-note");
const mine = page => page.locator('.message[data-role="operator"]');
const fold = page => page.locator("#events details.file-box");
const again = page => page.locator(".receipt .again");
// Forced: Playwright waits on a button with aria-disabled, and a blocked Send must take a press to say why.
const press = page => page.locator("#send").click({ force: true });
const blocked = page => page.locator("#send").getAttribute("data-reason");

async function choose(page, chosen, button = plus(page)) {
  const opened = page.waitForEvent("filechooser");
  await button.click();
  await (await opened).setFiles(chosen);
}

async function add(page, chosen) {
  await choose(page, chosen);
  await until(async () => await review(page).count() === 1 && await review(page).getAttribute("aria-busy") === null, "the box");
}

// Drops or pastes files that are made in the page; a large one needs no transfer from the test.
const hand = (page, list, kind = "drop") => field(page).evaluate((node, { list, kind }) => {
  const data = new DataTransfer();
  for (const { name, type = "", content = "", size } of list) {
    data.items.add(new File([size === undefined ? content : new Uint8Array(size).fill(97)], name, { type }));
  }
  const options = { bubbles: true, cancelable: true };
  return !node.dispatchEvent(kind === "paste" ? new ClipboardEvent("paste", { ...options, clipboardData: data })
    : new DragEvent("drop", { ...options, dataTransfer: data }));
}, { list, kind });

const fits = async page => {
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, "no overflow");
  const wide = await page.evaluate(() => [...document.querySelectorAll(".composer-file, .file-box, .composer")]
    .filter(node => { const box = node.getBoundingClientRect(); return box.left < 0 || box.right > window.innerWidth; }).length);
  assert.equal(wide, 0, "every box is inside the window");
};

const target = async locator => {
  const box = await locator.boundingBox();
  assert.ok(box.height >= 44 && box.width >= 44, `a target of a finger: ${box.width} x ${box.height}`);
};

// Whether the focused element shows that it has the focus.
const visibleFocus = page => page.evaluate(() => {
  const style = getComputedStyle(document.activeElement);
  return style.outlineStyle !== "none" && parseFloat(style.outlineWidth) > 0 || style.boxShadow !== "none";
});

// The two tests below read the page's own modules in a vm, as tests/test_queue_focus.js does: no browser, and they
// turn red when the sentence of a not_unsure refusal or the press on its row changes.
const outboxSource = moduleScript("messages/ui-outbox.js");
// The sentence ui-outbox.js exports as NOT_REPEATED, written out as the rows show it.
const MAY_HAVE_ARRIVED = "Not sent once more. Look whether the first one arrived.";

runTest("a not_unsure refusal says the first send may have arrived, for a picture and for a file", () => {
  const env = {};
  vm.runInNewContext(outboxSource + declarations(["attachedSendFailed"]), env);
  const one = { clientId: "client-1", id: "00000000000000000000000000000001", at: 1, file: null };
  const withPictures = repeats => ({ text: "Look", pictures: [{ ...one, width: 1, height: 1 }], file: null,
    repeats, delivery: "sent", stage: "queued", line: "" });
  const withFile = repeats => ({ text: "Look", pictures: [], file: { ...one, name: "notes.txt", kind: "txt", size: 5,
    lines: 1, preview: "", cut: false }, repeats, delivery: "sent", stage: "queued", line: "" });
  // The first send of each is no longer uncertain there, so it can have arrived: the row says so and names no second send.
  for (const copy of [withPictures("mark-1"), withFile("mark-1")]) {
    env.attachedSendFailed(copy, { status: 409, error: "not_unsure" });
    assert.equal(copy.delivery, "unsent", "the message did not go out a second time");
    assert.equal(copy.line, MAY_HAVE_ARRIVED, "the row says the first send may have arrived");
    assert.equal(copy.repeats, null, "no second send names the first submission");
  }
  // Every other refusal stays as it is.
  const other = withPictures(null);
  env.attachedSendFailed(other, { status: 409, error: "rate_limited" });
  assert.equal(other.line, "The picture did not reach the agent. Nothing was sent. Tap to try again");
  const worded = withPictures(null);
  env.attachedSendFailed(worded, { status: 422, error: "The agent has ended." });
  assert.equal(worded.line, "Not sent. The agent has ended. Tap to try again");
  const unknown = withPictures(null);
  env.attachedSendFailed(unknown, { status: 503 });
  assert.deepEqual([unknown.delivery, unknown.line], ["unsure", "Not sure it arrived. Look before you send it again"]);
});

runTest("a row that says the first send may have arrived offers no press", () => {
  const env = {};
  vm.runInNewContext(outboxSource, env);
  const state = { id: "rivet", outbox: [
    { id: "sent-1", text: "Look", delivery: "unsent", line: "Not sent. Tap to try again", pictures: [], file: null },
    { id: "sent-2", text: "Look", delivery: "unsent", line: MAY_HAVE_ARRIVED, pictures: [], file: null },
    { id: "sent-3", text: "Look", delivery: "unsure", line: "Not sure it arrived. Look before you send it again",
      pictures: [], file: null },
    { id: "sent-4", text: "Look", delivery: "sent", line: "Queued: Codex reads it after this step", pictures: [], file: null },
  ] };
  const presses = [];
  const rows = env.outboxRows(state, (chat, copy) => presses.push(copy.id));
  assert.equal(typeof rows[0].again, "function", "a row that never left is pressed again");
  assert.equal(rows[1].again, undefined, "the row of a first send that may have arrived has no press");
  assert.equal(rows[1].line, MAY_HAVE_ARRIVED);
  assert.equal(typeof rows[2].again, "function", "an unsure row takes a press, then a second one");
  assert.equal(rows[3].again, undefined, "a row on its way has no press");
  rows[0].again();
  rows[2].again();
  assert.deepEqual(presses, ["sent-1", "sent-3"], "each press goes to the row it stands on");
});

for (const [at, size] of SIZES) {
  test(`a file is looked at, sent in two requests and shown in one row: ${at}`, async () => {
    await withChat(async ({ page, emit, calls, sent }) => {
      await emit(snapshot());
      const name = `${HOSTILE}.txt`;
      const content = `${HOSTILE}\r\nsecond line\r\n`;
      await field(page).fill("What is in it?");
      await add(page, text(name, content));
      assert.equal(await review(page).locator("b").textContent(), name);
      assert.equal(await review(page).locator("small").textContent(), `${content.length} bytes, 2 lines`);
      assert.equal(await review(page).locator("pre").textContent(), `${HOSTILE}\nsecond line\n`);
      assert.match(await review(page).textContent(), /can see this file's name and text\. Leave out anything secret\./);
      assert.equal(await page.locator(".composer img, .composer-file pre *").count(), 0, "text stays text");
      await target(review(page).getByRole("button", { name: "Remove the file" }));
      await target(plus(page));
      assert.equal(await field(page).evaluate(node => node === document.activeElement), true, "the focus after a choice");
      const above = await review(page).boundingBox();
      assert.ok(above.y + above.height <= (await field(page).boundingBox()).y + 1, "the box stands above the text");
      await fits(page);

      await press(page);
      await until(() => sent().length === 1, "the send");
      assert.deepEqual(calls.map(([kind]) => kind), ["upload", "send"]);
      const [[, query], [, body]] = calls;
      assert.deepEqual(Object.keys(query).sort(), ["client_id", "session"], "no name in the address");
      assert.deepEqual(await page.evaluate(() => window.uploads),
        [{ type: "application/octet-stream", text: `${encodeURIComponent(name)}\n${content}` }]);
      assert.deepEqual(Object.keys(body).sort(), ["file", "generation", "session", "submission", "text"]);
      assert.equal(body.file, hexId(1));
      assert.equal(body.text, "What is in it?");
      assert.equal(await review(page).count(), 0);
      await page.locator('.receipt[data-word="Sent"]').waitFor({ state: "attached" });

      assert.equal(await mine(page).count(), 1);
      assert.equal(await mine(page).locator(".copy").textContent(), "What is in it?");
      const summary = fold(page).locator("summary");
      assert.equal(await summary.locator("b").textContent(), name);
      assert.equal(await summary.locator(".file-facts").textContent(), `${content.length} bytes, 2 lines`);
      assert.equal(await fold(page).evaluate(node => node.open), false);
      await target(summary);
      await summary.click();
      assert.equal(await fold(page).locator("pre").textContent(), `${HOSTILE}\nsecond line\n`);
      assert.equal(await page.locator("#events :is(img, a), .file-box pre *").count(), 0);
      await fits(page);

      // A snapshot builds the list again, and the message of the transcript takes the place of the row.
      await emit(snapshot({ status: "Working" }));
      assert.equal(await fold(page).evaluate(node => node.open), true);
      const record = served({ name, preview: `${HOSTILE}\nsecond line\n`, size: content.length, lines: 2 });
      const shown = event("e2", "user", "What is in it?", { message_id: "e2", file: record });
      const submissions = [{ id: body.submission, state: "delivered", message_id: "e2" }];
      await emit(snapshot({ submissions, events: [first, shown] }));
      await until(async () => await page.locator('[data-message-id="e2"]').count() === 1, "the message");
      assert.equal(await mine(page).count(), 1, "one row");
      assert.equal(await fold(page).evaluate(node => node.open), true, "the fold stays open");
      await summary.focus();
      await page.keyboard.press("Shift+Tab");
      await page.keyboard.press("Tab");
      assert.equal(await visibleFocus(page), true);
      await emit(snapshot({ submissions, events: [{ ...first, text: "Hello again." }, shown] }));
      assert.equal(await fold(page).evaluate(node => node.open), true);
      assert.equal(await summary.evaluate(node => node === document.activeElement), true, "the focus stays on the fold");
      await page.keyboard.press("Enter");
      assert.equal(await fold(page).evaluate(node => node.open), false);
      assert.deepEqual(calls.map(([kind]) => kind), ["upload", "send"]);
    }, { size });
  });

  test(`a refused file says why, and the question does not go alone: ${at}`, async () => {
    await withChat(async ({ page, emit, calls }) => {
      await emit(snapshot());
      await field(page).fill("Look at this");
      for (const [file, why] of [
        [{ name: "big.txt", size: 38 * MIB }, "It is 38 MB. A file can be 20 MB at most."],
        [{ name: "over.pdf", size: 20 * MIB + 1 }, "It is 20.1 MB. A file can be 20 MB at most."],
        [{ name: "run.exe", content: "x" }, "Only text, Markdown, CSV, PDF and office files can be added."],
        [{ name: "photo.txt", content: "a\u0000b" }, "It is not plain text."],
        [{ name: "empty.md" }, "It is empty."],
        [{ name: "turned\u202etxt.csv", content: "x" }, "Its name has a character that cannot be sent."],
        [{ name: "a\"b.txt", content: "x" }, "Its name has a character that cannot be sent."],
        [{ name: ".hidden.txt", content: "x" }, "Its name has a character that cannot be sent."],
        [{ name: `${"n".repeat(117)}.txt`, content: "x" }, "Its name has a character that cannot be sent."],
      ]) {
        assert.equal(await hand(page, [file]), true);
        await refusal(page).getByText(why).waitFor();
        assert.equal(await refusal(page).locator("b").textContent(), `${file.name} was not added`);
        assert.equal(await review(page).count(), 0);
        assert.equal(await blocked(page), "The file was not added.", file.name);
      }
      // Latin-1 is no UTF-8.
      await choose(page, { name: "old.txt", mimeType: "text/plain", buffer: Buffer.from([0x63, 0x61, 0x66, 0xe9]) });
      await refusal(page).getByText("It is not plain text.").waitFor();
      await press(page);
      await page.keyboard.press("Control+Enter");
      await pause(200);
      assert.equal(calls.length, 0);
      assert.equal(await field(page).inputValue(), "Look at this");
      for (const name of ["Choose another file", "Go on without a file"]) {
        await target(refusal(page).getByRole("button", { name }));
      }
      await fits(page);
      await field(page).focus();
      await page.keyboard.press("Shift+Tab");
      assert.equal(await refusal(page).getByRole("button", { name: "Go on without a file" }).evaluate(node => node === document.activeElement), true);
      assert.equal(await visibleFocus(page), true);

      await choose(page, text("notes.txt"), refusal(page).getByRole("button", { name: "Choose another file" }));
      await review(page).waitFor();
      assert.equal(await refusal(page).count(), 0);
      await review(page).getByRole("button", { name: "Remove the file" }).click();
      assert.equal(await review(page).count(), 0);
      await hand(page, [{ name: "run.exe", content: "x" }], "paste");
      await refusal(page).getByRole("button", { name: "Go on without a file" }).click();
      assert.equal(await refusal(page).count(), 0);
      assert.equal(await blocked(page), null);
      assert.equal(await field(page).inputValue(), "Look at this");
    }, { size });
  });
}

test("a long name without a space does not widen a narrow window: 360 px", async () => {
  await withChat(async ({ page, emit, count }) => {
    await emit(snapshot());
    const name = `${"n".repeat(100)}.txt`;
    await hand(page, [{ name: `${"n".repeat(100)}.exe`, content: "x" }]);
    await refusal(page).waitFor();
    await fits(page);
    await hand(page, [{ name, content: "x".repeat(500) }]);
    await review(page).locator("pre").waitFor();
    await fits(page);
    await target(review(page).getByRole("button", { name: "Remove the file" }));
    await field(page).fill("What is this?");
    await press(page);
    await until(() => count("send") === 1, "the send");
    await fold(page).locator("summary").click();
    await fits(page);
  }, { size: { viewport: { width: 360, height: 640 }, hasTouch: true, isMobile: true } });
});

test("the + and its picker follow what the session takes, and a Gemini that takes neither says so", async () => {
  await withChat(async ({ page, emit, open, calls }) => {
    const picker = async () => {
      const opened = page.waitForEvent("filechooser");
      await plus(page).click();
      return (await opened).element().evaluate(node => [node.accept, node.multiple]);
    };
    const dots = KINDS.map(kind => `.${kind}`).join(",");
    for (const [extra, label, wanted] of [
      [{ files: undefined }, "Add a picture", ["image/*", true]],
      [{}, "Add a picture or a file", [`image/*,${dots}`, true]],
      [{ pictures: false }, "Add a file", [dots, false]],
    ]) {
      await emit(snapshot(extra));
      assert.equal(await plus(page).getAttribute("aria-label"), label);
      assert.deepEqual(await picker(), wanted);
    }
    // A session with files and no pictures takes an image for a file of an unknown kind.
    await hand(page, [{ name: "cat.png", type: "image/png", content: "x" }]);
    await refusal(page).getByText("Only text, Markdown, CSV, PDF and office files can be added.").waitFor();
    await refusal(page).getByRole("button", { name: "Go on without a file" }).click();
    await emit(snapshot({ pictures: false, files: undefined }));
    assert.equal(await plus(page).count(), 0);
    assert.equal(await hand(page, [{ name: "notes.txt", content: "x" }]), false);

    await open("kite");
    await emit(snapshot({ pictures: false, files: undefined }));
    let pickers = 0;
    page.on("filechooser", () => pickers++);
    await plus(page).click();
    await note(page).getByText("This agent takes no pictures or files yet.").waitFor();
    await field(page).fill("x");
    assert.equal(await note(page).count(), 0);
    assert.equal(await hand(page, [{ name: "notes.txt", content: "x" }]), true);
    await note(page).getByText("This agent takes no pictures or files yet.").waitFor();
    assert.deepEqual([pickers, calls.length, await review(page).count()], [0, 0, 0]);
    await emit(snapshot({ send: false, pictures: false, files: undefined }));
    assert.equal(await plus(page).count(), 0, "no + while the chat cannot send");
  });
});

test("a message holds pictures or one file", async () => {
  const MIXED = "A message holds pictures or one file.";
  const picture = { name: "dot.gif", type: "image/gif", content: "GIF89a" };
  await withChat(async ({ page, emit }) => {
    await emit(snapshot());
    await add(page, text("one.txt"));
    await hand(page, [{ name: "two.txt", content: "x" }]);
    await note(page).getByText(MIXED).waitFor();
    assert.equal(await review(page).locator("b").textContent(), "one.txt");
    await review(page).getByRole("button", { name: "Remove the file" }).click();
    await hand(page, [{ name: "one.txt", content: "x" }]);
    await hand(page, [picture]);
    await note(page).getByText(MIXED).waitFor();
    assert.equal(await page.locator(".composer-pictures li").count(), 0);
    await review(page).getByRole("button", { name: "Remove the file" }).click();
    await choose(page, [text("a.txt"), text("b.txt")]);
    await note(page).getByText(MIXED).waitFor();
    assert.equal(await review(page).locator("b").textContent(), "a.txt");
    await review(page).getByRole("button", { name: "Remove the file" }).click();
    const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC", "base64");
    await choose(page, { name: "dot.png", mimeType: "image/png", buffer: png });
    await page.locator(".composer-pictures li canvas").waitFor();
    await choose(page, text("late.txt"));
    await note(page).getByText(MIXED).waitFor();
    assert.equal(await review(page).count(), 0);
  });
});

test("what the box says before the send: the notes, the lines and a long text", async () => {
  const asks = "The agent may ask in its terminal before it reads this file.";
  const tool = "The agent needs a tool on its computer to read this kind of file.";
  await withChat(async ({ page, emit }) => {
    await emit(snapshot());
    const look = async file => {
      await hand(page, [file]);
      await until(async () => await review(page).count() === 1 && await review(page).getAttribute("aria-busy") === null, file.name);
      const words = await review(page).textContent();
      const facts = await review(page).locator("small").textContent();
      const preview = await review(page).locator("pre").count() ? await review(page).locator("pre").textContent() : null;
      await review(page).getByRole("button", { name: "Remove the file" }).click();
      return { words, facts, preview };
    };
    const pdf = await look({ name: "plan.PDF", size: 2 * MIB });
    assert.equal(pdf.facts, "PDF, 2 MB");
    assert.equal(pdf.preview, null);
    assert.ok(pdf.words.includes(asks) && !pdf.words.includes(tool));
    assert.match(pdf.words, /can see this file's name\. Leave out/);
    const office = await look({ name: "plan.docx", size: 14 * 1024 });
    assert.ok(office.words.includes(tool) && !office.words.includes(asks));
    const small = await look({ name: "a.csv", content: "a,b\nc,d" });
    assert.equal(small.facts, "7 bytes, 2 lines");
    assert.ok(!small.words.includes(asks) && !small.words.includes("The rest is not shown"));
    const long = await look({ name: "long.txt", content: "y\n".repeat(3000) });
    assert.equal(long.facts, "6 KB, 3000 lines");
    assert.equal(long.preview.length, 4000);
    assert.ok(long.words.includes("The rest is not shown here. The agent gets the whole file.") && !long.words.includes(asks));
    // The first 64 KB end within a character, and the lines of the whole text are not known.
    const huge = await look({ name: "huge.md", content: `a${"é".repeat(150000)}` });
    assert.equal(huge.facts, "293 KB");
    assert.ok(huge.words.includes(asks) && huge.words.includes("The rest is not shown here."));
  });
});

test("a file needs a question of at most 4,800 characters, and Send stands in the place of Stop", async () => {
  await withChat(async ({ page, emit, count }) => {
    const working = { controls: { active: true, queued: [], more: false, stop: "t1", run: null }, status: "Working" };
    await emit(snapshot(working));
    await until(() => page.locator("#stop-turn").isVisible(), "Stop");
    await add(page, text("notes.txt"));
    assert.equal(await page.locator("#stop-turn").isVisible(), false);
    await press(page);
    await page.locator("#notice, #session-activity, .activity-status").getByText("Type a question about the file.").first().waitFor();
    assert.equal(await blocked(page), "Type a question about the file.");
    await field(page).fill("q".repeat(4801));
    assert.equal(await blocked(page), "With a file the question can have 4,800 characters.");
    await press(page);
    await pause(200);
    assert.equal(count("upload"), 0);
    // The server makes four spaces of a tab before it counts.
    await field(page).fill(`${"a".repeat(4797)}\t`);
    assert.equal(await blocked(page), "With a file the question can have 4,800 characters.");
    await field(page).fill("🌱".repeat(4800));
    assert.equal(await blocked(page), null);
  });
});

test("a refused upload keeps the question and says why, and a send that did not arrive is tried again", async () => {
  const refused = (status, error) => route => route.fulfill({ status, json: { error } });
  for (const [handlers, words, uploads] of [
    [{ upload: refused(413, "body_too_large") }, "It is too large. A file can be 20 MB at most.", 2],
    [{ upload: refused(415, "file_content") }, "It is not plain text.", 2],
    [{ upload: refused(415, "file_type") }, "Only text, Markdown, CSV, PDF and office files can be added.", 2],
    [{ upload: refused(422, "file_name") }, "Its name has a character that cannot be sent.", 2],
    [{ upload: refused(507, "files_full") }, "The file did not reach the agent. Nothing was sent.", 2],
    [{ send: route => route.fulfill({ json: { ok: true, state: "unsent" } }) }, "The file did not reach the agent. Nothing was sent.", 1],
    [{ upload: refused(415, "file_content"), name: "plan.pdf" }, "Its content does not fit its name, or it is protected.", 2],
    [{ send: refused(409, "file_unavailable") }, "The file did not reach the agent. Nothing was sent.", 2],
  ]) {
    await withChat(async ({ page, emit, count, sent }) => {
      await emit(snapshot());
      await field(page).fill("Look at this");
      await add(page, text(handlers.name ?? "notes.txt"));
      await press(page);
      await again(page).waitFor();
      assert.ok((await again(page).textContent()).includes(words), await again(page).textContent());
      assert.equal(await mine(page).locator(".copy").textContent(), "Look at this");
      assert.equal(await page.locator("#events .file-box").count(), 1);
      const asked = [count("upload"), count("send")];
      await emit(snapshot({ status: "Working" }));
      await pause(200);
      assert.deepEqual([count("upload"), count("send")], asked, "nothing goes out by itself");
      await again(page).click();
      await until(() => count("upload") + count("send") > asked[0] + asked[1], "the second try");
      await again(page).waitFor();
      assert.equal(count("upload"), uploads, words);
      assert.equal(sent().some(body => "again" in body || "pictures" in body), false);
      assert.equal(new Set(sent().map(body => body.submission)).size, sent().length);
    }, handlers);
  }
});

test("a lost answer is uncertain, only two presses send again, and a queued one says so", async () => {
  const queued = route => route.fulfill({ json: { ok: true, state: "sent", queued: true } });
  await withChat(async ({ page, emit, count, sent }) => {
    await emit(snapshot());
    await field(page).fill("Look at this");
    await add(page, text("notes.txt"));
    await press(page);
    await again(page).waitFor();
    const { submission } = sent()[0];
    await emit(snapshot({ submissions: [{ id: submission, state: "unsure", file_ids: [hexId(1)] }] }));
    await pause(300);
    assert.equal(count("send"), 1);
    await again(page).click();
    await pause(200);
    assert.equal(count("send"), 1, "the first press only asks");
    await again(page).click();
    await page.getByText("Queued: Codex reads it after this step").waitFor();
    const second = sent()[1];
    assert.equal(second.again, submission);
    assert.equal(second.file, hexId(1));
    assert.notEqual(second.submission, submission);
    assert.equal(count("upload"), 1);
    assert.equal(await page.locator('.receipt[data-word="Sent"]').count(), 1);
  }, { send: (route, count) => count === 1 ? route.abort() : queued(route) });
});

test("a sent file that no transcript shows can be sent once more, and a refusal of that does not say that nothing went", async () => {
  await withChat(async ({ page, emit, count, sent }) => {
    await emit(snapshot());
    await field(page).fill("Look at this");
    await add(page, text("notes.txt"));
    await press(page);
    await again(page).waitFor();
    const { submission } = sent()[0];
    await emit(snapshot({ submissions: [{ id: submission, state: "asked", file_ids: [hexId(1)] }] }));
    await again(page).click();
    await pause(200);
    await again(page).click();
    await page.getByText("Not sent once more. Look whether the first one arrived.").waitFor();
    assert.deepEqual([sent()[1].again, sent()[1].file, count("upload")], [submission, hexId(1), 1]);
    assert.equal(await page.getByText("Nothing was sent").count(), 0);
  }, { send: (route, count) => count === 1 ? route.abort() : route.fulfill({ status: 409, json: { error: "not_unsure" } }) });
});

test("a picture or a file whose first send may have arrived says so and offers no second send", async () => {
  const LINE = "Not sent once more. Look whether the first one arrived.";
  for (const [name, prepare, ids] of [
    ["a picture", async page => {
      await choose(page, { name: "dot.png", mimeType: "image/png", buffer: png });
      await page.locator(".composer-pictures li canvas").waitFor();
    }, "picture_ids"],
    ["a file", async page => { await add(page, text("notes.txt")); }, "file_ids"],
  ]) {
    await withChat(async ({ page, emit, ready, count, sent }) => {
      await emit(snapshot());
      await field(page).fill("Look at this");
      await prepare(page);
      await press(page);
      // The first send loses its answer, so the row is unsure, and the two presses send it once more.
      await again(page).waitFor();
      const { submission } = sent()[0];
      await emit(snapshot({ submissions: [{ id: submission, state: "asked", [ids]: [hexId(1)] }] }));
      await again(page).click();
      await pause(200);
      assert.equal(count("send"), 1, `${name}: the first press only asks`);
      await again(page).click();
      await page.getByText(LINE).waitFor();
      const row = mine(page).filter({ hasText: LINE });
      assert.equal(await row.count(), 1, `${name}: one row says it`);
      assert.equal(await row.locator(".receipt .again").count(), 0, `${name}: no press on the row`);
      assert.equal(await page.getByText("Tap to try again").count(), 0, `${name}: no retry`);
      // The message sent first stays unsure, and only the new row loses its press: the press is on every other row.
      const first = mine(page).filter({ hasText: "Not sure it arrived. Look before you send it again" });
      assert.equal(await first.count(), 1, `${name}: the message sent first is still unsure`);
      assert.equal(await first.locator(".receipt .again").count(), 1, `${name}: its row keeps the press`);
      // The saved row keeps the mark, so a reload does not bring the button back.
      await page.reload();
      await ready("rivet");
      await emit(snapshot({ submissions: [{ id: submission, state: "asked", [ids]: [hexId(1)] }] }));
      const kept = mine(page).filter({ hasText: LINE });
      assert.equal(await kept.count(), 1, `${name}: the row is there after the reload`);
      assert.equal(await kept.locator(".receipt .again").count(), 0, `${name}: still no press after the reload`);
      assert.deepEqual([count("upload"), count("send")], [1, 2], `${name}: nothing goes out by itself`);
    }, { send: (route, asked) => asked === 1 ? route.abort() : route.fulfill({ status: 409, json: { error: "not_unsure" } }) });
  }
});

test("after a reload the page looks the submission up, and a file that is lost comes back as text", async () => {
  await withChat(async ({ page, emit, ready, count, sent }) => {
    await emit(snapshot());
    await field(page).fill("Look at this");
    await add(page, text("notes.txt"));
    await press(page);
    await until(() => count("send") === 1, "the send");
    const stored = await page.evaluate(() => sessionStorage.getItem("parlor-room:outbox:rivet"));
    assert.deepEqual(Object.keys(JSON.parse(stored)[0].file).sort(),
      ["at", "clientId", "cut", "id", "kind", "lines", "name", "preview", "size"]);
    await page.reload();
    await ready("rivet");
    const [{ submission }] = sent();
    await emit(snapshot({ submissions: [{ id: submission, state: "asked" }] }));
    await page.locator('.receipt[data-word="Not sure"]').waitFor();
    assert.equal(await fold(page).locator("summary b").textContent(), "notes.txt");
    await emit(snapshot({ submissions: [{ id: submission, state: "delivered", message_id: "e2" }],
      events: [first, event("e2", "user", "Look at this", { message_id: "e2", file: served() })] }));
    await until(async () => await page.locator('[data-message-id="e2"]').count() === 1, "the message");
    assert.equal(await mine(page).count(), 1);
    await pause(300);
    assert.deepEqual([count("upload"), count("send")], [1, 1]);
  }, { send: silent });

  await withChat(async ({ page, emit, ready, count }) => {
    await emit(snapshot());
    await field(page).fill("Look at this");
    await add(page, text("notes.txt"));
    await press(page);
    await until(() => count("upload") === 1, "the upload");
    await page.reload();
    await ready("rivet");
    await emit(snapshot());
    await page.getByText("Not sent. The file is lost. Tap to get the text back").click();
    assert.equal(await field(page).inputValue(), "Look at this");
    await page.getByText("The file is lost. Add it again.").first().waitFor();
    assert.equal(await mine(page).count(), 0);
    assert.equal(count("send"), 0);
  }, { upload: silent });
});

test("a message that left the queue unread comes back as text", async () => {
  await withChat(async ({ page, emit, count, sent }) => {
    await emit(snapshot());
    await field(page).fill("Look at this");
    await add(page, text("notes.txt"));
    await press(page);
    await until(() => count("send") === 1, "the send");
    await page.locator('.receipt[data-word="Sent"]').waitFor({ state: "attached" });
    await emit(snapshot({ taken_back: [sent()[0].submission] }));
    await page.getByText("Nobody read it. The text is back in the box, ready to change. Add the file again.").waitFor();
    assert.equal(await field(page).inputValue(), "Look at this");
    assert.equal(await mine(page).count(), 0);
  });
});

for (const [at, size] of SIZES) {
  test(`the records of the server: cut, another kind, removed and unknown: ${at}`, async () => {
    await withChat(async ({ page, emit, calls }) => {
      const message = (id, file) => event(id, "user", `Message ${id}`, { message_id: id, file });
      await emit(snapshot({ events: [first,
        message("e2", served({ cut: true, lines: 120, size: 14 * 1024 })),
        message("e3", served({ id: hexId(2), name: "plan.pdf", kind: "pdf", size: 3 * MIB, preview: "", lines: 0 })),
        message("e4", served({ id: hexId(3), name: "gone.txt", removed: true, preview: "" })),
        message("e5", { name: `${HOSTILE}.md`, kind: "md", unknown: true })] }));
      const box = id => page.locator(`[data-message-id="${id}"] .file-box`);
      assert.equal(await box("e2").locator(".file-facts").textContent(), "14 KB, 120 lines");
      await box("e2").locator("summary").click();
      assert.equal(await box("e2").locator("p").textContent(), "The rest is not shown. The agent has the whole file.");
      assert.equal(await box("e3").textContent(), "plan.pdf PDF, 3 MB");
      assert.equal(await box("e4").textContent(), "gone.txt File removed");
      assert.equal(await box("e5").textContent(), `${HOSTILE}.md Not known here`);
      assert.equal(await page.locator("#events details.file-box").count(), 1, "only a text has a fold");
      assert.equal(await page.locator("#events :is(a, img)").count(), 0);
      assert.equal(calls.length, 0);
      await fits(page);
    }, { size });
  });
}

test("a fold that is opened just before the list is built again stays open", async () => {
  await withChat(async ({ page, emit }) => {
    await emit(snapshot({ events: [first, event("e2", "user", "Look at this", { message_id: "e2", file: served() })] }));
    await fold(page).waitFor();
    // The browser says "toggle" in a later task than the click. The row is built anew before that.
    const open = await page.evaluate(() => {
      const box = document.querySelector("#events details.file-box");
      const early = event => event.stopImmediatePropagation();
      box.addEventListener("toggle", early, true);
      box.querySelector("summary").click();
      return box.open;
    });
    assert.equal(open, true);
    await emit(snapshot({ events: [first, event("e3", "user", "Look at this", { message_id: "e3", file: served() })] }));
    await until(async () => await page.locator('[data-message-id="e3"]').count() === 1, "the new row");
    assert.equal(await fold(page).evaluate(node => node.open), true);
    await fold(page).locator("summary").click();
    assert.equal(await fold(page).evaluate(node => node.open), false);
  });
});

test("another chat while a file is read, and a new generation of the conversation", async () => {
  await withChat(async ({ page, emit, open, count, sent }) => {
    await emit(snapshot());
    await field(page).fill("For Rivet");
    await page.evaluate(() => { window.holdReads = true; });
    await choose(page, text("notes.txt"));
    await review(page).waitFor();
    assert.equal(await review(page).getAttribute("aria-busy"), "true");
    assert.equal(await blocked(page), "Reading the file…");
    await open("moss");
    await emit(snapshot());
    assert.equal(await review(page).count(), 0);
    await page.evaluate(() => {
      window.holdReads = false;
      window.held.splice(0).forEach(resolve => resolve());
    });
    await pause(200);
    assert.equal(await review(page).count(), 0, "the file stays with its chat");
    await open("rivet");
    await emit(snapshot());
    assert.equal(await review(page).locator("pre").textContent(), NOTES);

    await emit(snapshot({ generation: "gen-2" }));
    await press(page);
    await pause(200);
    assert.equal(count("upload"), 0, "the first press only keeps the draft");
    await press(page);
    await until(() => sent().length === 1, "the send");
    assert.deepEqual([sent()[0].session, sent()[0].generation], ["rivet", "gen-2"]);
  });
});
