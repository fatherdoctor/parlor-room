// The page tests below run with Playwright and Chromium (set CHROMIUM_PATH for a system browser) and are skipped
// without them, as in tests/test_access_devices.js; the tests that read the page's own modules in a vm run in any case.
// A file in a chat with one agent: the "+", the box before the send, the request and the bubble. Every route is answered here,
// and no request leaves the test. Every file and message is invented. The page has the security header of server.py.
// tests/test_chat_files_split.js takes the shared harness below from here; the checks here run only when this file is started itself.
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

module.exports = {
  HOSTILE, MIB, NOTES, SIZES, add, blocked, choose, event, field, first, fits, fold, hexId, mine, pause, png, press,
  review, served, snapshot, test, text, until, withChat,
};

if (require.main === module) {
  // The two tests below read the page's own modules in a vm, as tests/test_queue_focus.js does: no browser, and they
  // turn red when the sentence of a not_unsure refusal or the press on its row changes.
  const outboxSource = moduleScript("messages/ui-outbox.js");
  // The sentence ui-outbox.js exports as NOT_REPEATED, written out as the rows show it.
  const MAY_HAVE_ARRIVED = "Not sent once more. Look whether the first one arrived.";

  runTest("a not_unsure refusal says the first send may have arrived, for a picture and for a file", () => {
    const env = {};
    vm.runInNewContext(outboxSource + declarations(["attachedSendFailed"]), env);
    const one = { clientId: "client-1", id: hexId(1), at: 1, file: null };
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
    assert.equal(other.line, "The picture did not reach the agent. Nothing was sent.");
    const worded = withPictures(null);
    env.attachedSendFailed(worded, { status: 422, error: "The agent has ended." });
    assert.equal(worded.line, "The agent has ended.");
    const unknown = withPictures(null);
    env.attachedSendFailed(unknown, { status: 503 });
    assert.deepEqual([unknown.delivery, unknown.line], ["unsure", "Not sure it arrived. Look before you send it again"]);
  });

  runTest("an upload that the server cannot take now says what to do, keeps the file and sends nothing", async () => {
    const refused = (status, body) => () => new Response(JSON.stringify(body), { status });
    const limited = wait => refused(429, { error: "rate_limited", retry_after: wait });
    for (const [name, answer, words] of [
      ["a short wait", limited(45), /45 seconds/],
      ["one second", limited(1), /1 second\b/],
      ["a long wait", limited(601), /11 minutes/],
      ["no known wait", limited(null), /later/],
      ["a full storage", refused(507, { error: "files_full", retry_after: null }), /storage.*full.*operator/i],
      ["a dropped connection", () => { throw new TypeError("Failed to fetch"); }, /did not reach the agent/],
    ]) {
      const uploads = [], sends = [];
      const state = { id: "rivet", outbox: [] };
      const env = { AbortController, Blob, URLSearchParams, setTimeout, clearTimeout, message: {},
        followSessions: take => take({ id: "rivet" }, new Map([["rivet", state]])),
        upcalls: () => ({ accessRequired() {}, renderFooter() {} }), browserSession: () => null,
        fetch: async address => { uploads.push(address); return answer(); },
        request: async (...sent) => { sends.push(sent); }, answered: promise => promise };
      vm.runInNewContext([outboxSource, moduleScript("composer/ui-composer-parts.js"),
        declarations(["UPLOAD_TIMEOUT_MS", "postPicture"], moduleScript("lib/pictures.js"))].join("\n"), env);
      const bytes = new Blob([NOTES]);
      const copy = { id: "sent-1", text: "Look", pictures: [], repeats: null, delivery: "sent", stage: "queued", line: "",
        before: new Set(), file: { clientId: "client-1", id: null, at: 0, file: bytes, name: "notes.txt", kind: "txt" } };
      state.outbox.push(copy);
      await env.putAttached({ id: "rivet" }, state, copy);
      env.reconcileOutbox(state);
      const [row] = env.outboxRows(state, () => {});
      assert.match(row.line, words, name);
      assert.deepEqual([row.delivery, row.canResend, typeof row.again], ["unsent", true, "function"], name);
      assert.equal(row.file.file, bytes, `${name}: the file stays in the row`);
      assert.deepEqual([uploads.length, sends.length], [1, 0], `${name}: no second try and no text alone`);
    }
  });

  runTest("a file name at a limit is taken, and one over it says which limit, and the question stays", () => {
    for (const [what, name, guidance] of [
      ["120 characters", `${"n".repeat(116)}.pdf`, null],
      ["121 characters", `${"n".repeat(117)}.pdf`, /\b121 characters\b.*extension.*\b120\b.*shorten/i],
      ["200 bytes", `${"é".repeat(98)}.pdf`, null],
      ["201 bytes", `${"é".repeat(98)}n.pdf`, /\b201 bytes\b.*extension.*\b200\b.*shorten/i],
      ["a forbidden character", "a\"b.pdf", /character that cannot be sent/],
    ]) {
      const session = { id: "rivet", send: true };
      const state = { draft: "Look at this", files: FILES };
      const env = { TextEncoder, message: {}, newPictureId: () => "client-1",
        followSessions: take => take(session, new Map([["rivet", state]])),
        upcalls: () => ({ accessRequired() {}, renderFooter() {} }) };
      vm.runInNewContext(moduleScript("composer/ui-composer-parts.js"), env);
      env.addChosen(session, state, [{ name, size: 5, type: "" }]);
      const { file, refusal: refused } = env.waitingPictures();
      assert.equal(file?.name, guidance ? undefined : name, what);
      if (guidance) assert.match(refused.reason, guidance, what);
      else assert.equal(refused, null, what);
      assert.equal(state.draft, "Look at this", what);
    }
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
    assert.equal(typeof rows[2].again, "function", "an unsure row offers options");
    assert.equal(rows[3].again, undefined, "a row on its way has no press");
    rows[0].again("send");
    rows[2].again("send");
    assert.deepEqual(presses, ["sent-1", "sent-3"], "each press goes to the row it stands on");
  });

  test("editing a failed file keeps the question and attachment for an explicit send", async () => {
    const question = "Which bed needs water?";
    for (const situation of ["empty draft", "occupied draft", "reload"]) {
      await withChat(async ({ page, emit, ready, count, sent }) => {
        const options = page.getByRole("button", { name: /Check options/ });
        const menu = page.locator("dialog.member-menu[open]");
        const edit = async () => {
          await options.click();
          await menu.getByRole("menuitem", { name: "Edit" }).click();
          assert.deepEqual([count("upload"), count("send")], [1, 1], situation);
        };
        await emit(snapshot());
        await field(page).fill(question);
        await add(page, text("notes.txt"));
        await press(page);
        await options.waitFor();
        if (situation === "occupied draft") {
          await add(page, text("other.txt"));
          await edit();
          await menu.getByRole("status").filter({ hasText: /draft/ }).waitFor();
          await review(page).getByText("other.txt", { exact: true }).waitFor();
          assert.equal(await options.count(), 1);
          await page.keyboard.press("Escape");
          await review(page).getByRole("button", { name: "Remove the file" }).click();
        }
        if (situation === "reload") {
          await page.reload();
          await ready("rivet");
          await emit(snapshot());
        }
        await edit();
        if (situation === "reload") {
          await menu.getByRole("status").filter({ hasText: /add.*file/i }).waitFor();
          assert.equal(await field(page).inputValue(), "");
          await menu.getByRole("menuitem", { name: "Send again" }).click();
        } else {
          await options.waitFor({ state: "detached" });
          assert.equal(await field(page).inputValue(), question);
          await review(page).getByText("notes.txt", { exact: true }).waitFor();
          await press(page);
        }
        await menu.waitFor({ state: "detached" });
        await until(() => count("send") === 2, "the explicit send");
        assert.equal(count("upload"), 1);
        assert.deepEqual(sent().map(body => [body.text, body.file]), [[question, hexId(1)], [question, hexId(1)]]);
      }, { send: (route, count) => count === 1 ? route.fulfill({ json: { state: "unsent" } }) : delivered(route) });
    }
  });

  test("Edit and Remove handle the local row and draft without sending", async () => {
    const { fixture, withRoom } = require("./test_room_feed.js");
    const refusal = route => route.fulfill({ status: 409, json: { error: "other" } });
    const cases = async (page, box, submit, sends) => {
      const failed = "Check this text";
      const options = page.getByRole("button", { name: /Check options/ });
      const menu = page.locator("dialog.member-menu[open]");
      for (const [action, draft, next, kept] of [
        ["Edit", "Another draft", "Another draft", true],
        ["Edit", "", failed, false],
        ["Remove", "Another draft", "Another draft", false],
      ]) {
        if (!await options.count()) {
          await box.fill(failed);
          await submit();
        }
        await options.waitFor();
        const before = sends();
        await box.fill(draft);
        await options.click();
        await menu.getByRole("menuitem", { name: action, exact: true }).click();
        if (kept) await menu.getByRole("status").filter({ hasText: /draft/ }).waitFor();
        else await options.waitFor({ state: "detached" });
        assert.equal(await options.count(), Number(kept));
        assert.equal(await box.inputValue(), next);
        assert.equal(sends(), before);
        if (kept) await page.keyboard.press("Escape");
        await menu.waitFor({ state: "detached" });
      }
    };
    await withChat(async ({ page, emit, count }) => {
      await emit(snapshot());
      await cases(page, field(page), () => press(page), () => count("send"));
    }, { send: refusal });
    await withRoom(async ({ page, emit, sends }) => {
      await emit(fixture);
      const box = page.locator(".room .composer textarea");
      await cases(page, box, () => box.press("Enter"), () => sends.length);
    }, { send: refusal });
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
          [{ name: `${"n".repeat(117)}.txt`, content: "x" }, /\b121 characters\b.*\b120\b.*shorten/i],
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
}
