// More page tests for a file in a chat, split from tests/test_chat_files.js so each file stays at most 600 working lines.
// Runs with playwright and Chromium (set CHROMIUM_PATH for a system browser) and is skipped without them, as in
// tests/test_chat_files.js. Every route is answered by the shared harness, and every file and message is invented.
const assert = require("node:assert/strict");
const {
  HOSTILE, MIB, NOTES, SIZES, add, blocked, choose, event, field, first, fits, fold, hexId, mine, pause, png, press,
  review, served, snapshot, test, text, until, withChat,
} = require("./test_chat_files.js");

const silent = () => new Promise(() => {});
const again = page => page.locator(".receipt .again");
const menu = page => page.locator("dialog.member-menu[open]");
const chooseOption = (page, name) => menu(page).getByRole("menuitem", { name, exact: true }).click();

test("a refused upload keeps the question and says why, and a send that did not arrive is tried again", async () => {
  const refused = (status, error) => route => route.fulfill({ status, json: { error } });
  for (const [handlers, words, uploads] of [
    [{ upload: refused(413, "body_too_large") }, "It is too large. A file can be 20 MB at most.", 2],
    [{ upload: refused(415, "file_content") }, "It is not plain text.", 2],
    [{ upload: refused(415, "file_type") }, "Only text, Markdown, CSV, PDF and office files can be added.", 2],
    [{ upload: refused(422, "file_name") }, "Its name has a character that cannot be sent.", 2],
    [{ upload: refused(507, "files_full") }, "The storage for uploads is full. Nothing was sent. Contact the operator.", 2],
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
      assert.equal(await mine(page).locator(".copy").textContent(), "Look at this");
      assert.equal(await page.locator("#events .file-box").count(), 1);
      const asked = [count("upload"), count("send")];
      await emit(snapshot({ status: "Working" }));
      await pause(200);
      assert.deepEqual([count("upload"), count("send")], asked, "nothing goes out by itself");
      await again(page).click();
      await menu(page).getByText(words).waitFor();
      await chooseOption(page, "Send again");
      await until(() => count("upload") + count("send") > asked[0] + asked[1], "the second try");
      await again(page).waitFor();
      assert.equal(count("upload"), uploads, words);
      assert.equal(sent().some(body => "again" in body || "pictures" in body), false);
      assert.equal(new Set(sent().map(body => body.submission)).size, sent().length);
    }, handlers);
  }
});

test("a lost answer is uncertain, Send again repeats it, and a queued one says so", async () => {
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
    await menu(page).getByText("Look before you send it again.").waitFor();
    assert.equal(count("send"), 1, "opening the menu sends nothing");
    await chooseOption(page, "Send again");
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
    await chooseOption(page, "Send again");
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
      // The first send loses its answer, so the row is unsure, and the menu offers to send it once more.
      await again(page).waitFor();
      const { submission } = sent()[0];
      await emit(snapshot({ submissions: [{ id: submission, state: "asked", [ids]: [hexId(1)] }] }));
      await again(page).click();
      await menu(page).waitFor();
      assert.equal(count("send"), 1, `${name}: opening the menu sends nothing`);
      await chooseOption(page, "Send again");
      await page.getByText(LINE).waitFor();
      const row = mine(page).filter({ hasText: LINE });
      assert.equal(await row.count(), 1, `${name}: one row says it`);
      assert.equal(await row.locator(".receipt .again").count(), 0, `${name}: no press on the row`);
      assert.equal(await row.getByRole("button", { name: /Check options/ }).count(), 0, `${name}: no retry`);
      // The message sent first stays unsure, and only the new row loses its press: the press is on every other row.
      const first = mine(page).filter({ hasText: "Not sure it arrived. Check options" });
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
    await again(page).click();
    await menu(page).getByText("The file is lost.").waitFor();
    assert.equal(await menu(page).getByRole("menuitem", { name: "Send again" }).count(), 0);
    await chooseOption(page, "Edit");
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

    // Other messages: this is another conversation, not the same one after a restart.
    await emit(snapshot({ generation: "gen-2", events: [{ ...first, id: "after-gen-2" }] }));
    await press(page);
    await pause(200);
    assert.equal(count("upload"), 0, "the first press only keeps the draft");
    await press(page);
    await until(() => sent().length === 1, "the send");
    assert.deepEqual([sent()[0].session, sent()[0].generation], ["rivet", "gen-2"]);
  });
});
