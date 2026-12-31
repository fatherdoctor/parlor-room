// The menu at "Check options" while the list of messages is drawn anew under it, in a chat and in a room.
// Runs with playwright and Chromium (set CHROMIUM_PATH for a system browser) and is skipped without them, as in
// tests/test_chat_files.js. The shared harnesses answer every route, and every message is invented.
const assert = require("node:assert/strict");
const { add, event, field, first, press, snapshot, test, text, until, withChat } = require("./test_chat_files.js");
const { message, snapshotOf, span, waitForSeq, withRoom } = require("./test_room_feed.js");

const VIEWS = [
  ["390x844", { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true }],
  ["1280x800", { viewport: { width: 1280, height: 800 } }],
];
const again = page => page.locator(".receipt .again");
const menu = page => page.locator("dialog.member-menu[open]");
const refuse = route => route.fulfill({ status: 409, json: { error: "other" } });

// Opens the menu, draws the rows anew with `refresh(round)`, and closes it: once with Escape, once with a press beside it.
async function staysOnTop(page, refresh) {
  const ways = [["Escape", () => page.keyboard.press("Escape")], ["a press beside it", () => page.mouse.click(5, 100)]];
  for (const [round, [way, close]] of ways.entries()) {
    await again(page).click();
    await menu(page).waitFor();
    await refresh(round);
    assert.equal(await menu(page).count(), 1, "the menu is still open");
    assert.equal(await menu(page).evaluate(node => node.matches(":modal")), true, "still modal");
    for (const name of ["Send again", "Edit", "Remove"]) {
      // A trial does everything of a click but the press: it fails when something covers the entry.
      await menu(page).getByRole("menuitem", { name, exact: true }).click({ trial: true, timeout: 3000 });
    }
    await close();
    await menu(page).waitFor({ state: "detached", timeout: 3000 });
    await until(() => again(page).evaluate(node => node === document.activeElement), `the focus on the button after ${way}`);
  }
}

// A chat with one message that was refused.
async function failInChat({ page, emit }, file) {
  await emit(snapshot());
  await field(page).fill("Look at this");
  if (file) await add(page, text("notes.txt"));
  await press(page);
  await again(page).waitFor();
}

// A room with two posts: it refused the first one, and it has the second one.
async function failInRoom({ page, emit }) {
  await emit(snapshotOf(span(1, 3)));
  await waitForSeq(page, 3);
  for (const words of ["Post one", "Post two"]) {
    await page.locator(".room .composer textarea").fill(words);
    await page.locator(".room .composer").getByRole("button", { name: "Send" }).click();
  }
  await again(page).waitFor();
  await page.locator('.receipt[data-word="Received"]').waitFor({ state: "attached" });
}
const sendInRoom = (route, body, count) => count === 1 ? refuse(route) : route.fulfill({ json: { ok: true } });
const stored = (seq, body) => message(seq, { role: "user", sender_id: "operator", text: body.text, client_msg_id: body.client_msg_id });

for (const [at, size] of VIEWS) {
  // The row of a text is built anew. The row of a file is the same one, taken out and put in again.
  for (const [kind, file] of [["a text", false], ["a file", true]]) {
    test(`the menu of ${kind} in a chat stays on top when the rows are put in anew: ${at}`, async () => {
      await withChat(async chat => {
        const { page, emit } = chat;
        await failInChat(chat, file);
        const events = [first];
        await staysOnTop(page, async round => {
          events.push(event(`new-${round}`, "assistant", `New line ${round}`));
          await emit(snapshot({ events }));
          await page.locator(`[data-message-id="new-${round}"]`).waitFor({ state: "attached" });
        });
      }, { size, send: refuse });
    });
  }

  test(`the menu in a room stays on top when its row moves: ${at}`, async () => {
    await withRoom(async room => {
      const { page, emit, sends } = room;
      await failInRoom(room);
      const last = () => page.locator(".feed .message .copy").last().textContent();
      assert.equal(await last(), "Post two");
      await staysOnTop(page, async round => {
        // The room shows the second post, so it goes above the first one, which is still on its way.
        await emit(snapshotOf([...span(1, 3), stored(4, sends[1]), ...span(5, 5 + round)]));
        await waitForSeq(page, 5 + round);
        assert.equal(await last(), "Post one", "the row moved");
      });
    }, { viewport: size.viewport, touch: Boolean(size.hasTouch), send: sendInRoom });
  });
}

test("the menu closes when its message arrived, and when another chat opens", async () => {
  await withChat(async chat => {
    const { page, emit, open, sent } = chat;
    await failInChat(chat, false);
    await again(page).click();
    await menu(page).waitFor();
    await open("moss");
    await emit(snapshot());
    await menu(page).waitFor({ state: "detached" });
    await open("rivet");
    await emit(snapshot());
    await again(page).click();
    await menu(page).waitFor();
    await emit(snapshot({ events: [first, event("e2", "user", "Look at this")], sent_as: { e2: sent()[0].id } }));
    await menu(page).waitFor({ state: "detached" });
    assert.equal(await again(page).count(), 0);
  }, { send: refuse });
  await withRoom(async room => {
    const { page, emit, sends } = room;
    await failInRoom(room);
    await again(page).click();
    await menu(page).waitFor();
    await emit(snapshotOf([...span(1, 3), stored(4, sends[0]), stored(5, sends[1])]));
    await menu(page).waitFor({ state: "detached" });
    assert.equal(await again(page).count(), 0);
  }, { send: sendInRoom });
});
