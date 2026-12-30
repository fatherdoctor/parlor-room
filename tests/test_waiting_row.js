// A message that waits in the queue of Codex: Edit and Remove on its row, and what becomes of its text when it left the queue.
// Runs with playwright and Chromium (set CHROMIUM_PATH for a system browser) and is skipped without them, as in
// tests/test_chat_files.js, whose harness it uses. Every route is answered here, and every message is invented.
const assert = require("node:assert/strict");
const { SIZES, event, field, first, fits, mine, pause, press, snapshot, test, until, withChat } = require("./test_chat_files.js");

const SAID = "Water the peas";
const OTHER = "Count the beans";
const NEW = "Water the peas twice";
const reference = count => `ab${String(count).padStart(30, "0")}`;
const WITHOUT_REFERENCE = "Check the soil";
const UNCONFIRMED = "Bring the spade";
const queued = (route, count) => {
  const { text } = route.request().postDataJSON();
  return route.fulfill({ json: { ok: true, queued: true, delivery: text === UNCONFIRMED ? "unconfirmed" : "confirmed",
    ...(text === WITHOUT_REFERENCE ? {} : { edit: reference(count) }) } });
};
// The turn runs in every case.
const live = (extra = {}) => snapshot({ status: "Working", controls: { active: true, stop: "one" }, ...extra });
const now = () => Math.floor(Date.now() / 1000);

// Each case starts with two messages that wait. The act is always on the first one, so the second one has to stay in place.
const CASES = [
  ["the actions follow the receipt, the right to write, the generation and a reload", async ({ page, emit, ready, actions }) => {
    const shown = async (count, words) => until(async () => await actions().count() === count, words);
    await shown(4, "two rows with Edit and Remove");
    for (const [text, receipt] of [[WITHOUT_REFERENCE, "Received"], [UNCONFIRMED, "Sent"]]) {
      await field(page).fill(text);
      await press(page);
      const row = mine(page).filter({ hasText: text });
      await row.locator(`.receipt[data-word="${receipt}"] .says`).waitFor();
      assert.equal(await row.locator(".waiting-change").count(), 0);
    }
    await emit(live({ send: false }));
    await shown(0, "no actions while the chat cannot write");
    await emit(live());
    await shown(4, "the actions are back");
    await page.reload();
    await ready("moss");
    await emit(live());
    await shown(4, "the reference outlives a reload");
    await emit(live({ generation: "gen-2" }));
    await shown(0, "no actions in another generation");
  }, [SAID, OTHER, WITHOUT_REFERENCE, UNCONFIRMED]],

  ["the keyboard edits, cancels, saves once and removes", async ({ page, emit, act, texts, replies, asked, focused }) => {
    await act("open").focus();
    await page.keyboard.press("Enter");
    assert.equal(await act("text").inputValue(), SAID, "the editor has the text");
    assert.equal(await focused(), "text");
    await page.keyboard.type(" not");
    await page.keyboard.press("Escape");
    assert.deepEqual([await texts(), await focused(), asked.length], [[SAID, OTHER], "open", 0], "Escape changes nothing");

    await page.keyboard.press("Enter");
    await act("text").fill(NEW);
    // A reply that grows draws the list again around the editor.
    for (const words of ["I am", "I am at it."]) await emit(live({ events: [first, event("e2", "assistant", words)] }));
    assert.deepEqual([await act("text").inputValue(), await focused()], [NEW, "text"], "the reply leaves the editor alone");
    let answer;
    replies.push(new Promise(resolve => { answer = resolve; }));
    await page.keyboard.press("Enter");
    await until(() => asked.length === 1, "the request");
    assert.equal(await act("text").evaluate(node => node.readOnly), true, "the row is locked");
    await page.keyboard.press("Enter");
    await page.keyboard.press("Escape");
    assert.deepEqual(await texts(), [SAID, OTHER], "nothing changes before the answer");
    answer([200, { ok: true, result: "edited" }]);
    await until(async () => (await texts())[0] === NEW, "the same row has the new text");
    assert.equal(await focused(), "open");

    replies.push([200, { ok: true, result: "removed" }]);
    await act("remove").focus();
    await page.keyboard.press("Enter");
    await until(async () => (await texts()).length === 1, "the row goes");
    assert.equal(await page.evaluate(() => document.activeElement.id), "history", "the focus stays in the conversation");
    const name = { session: "moss", edit: reference(1), generation: "gen-1" };
    assert.deepEqual(asked, [{ ...name, action: "edit", text: NEW }, { ...name, action: "remove" }]);
  }, [OTHER]],

  ["the agent took the message: the conversation shows it, and nothing is offered", async ({ page, emit, act, replies, actions }) => {
    replies.push([409, { error: "gone" }]);
    await act("remove").click();
    await until(async () => await actions().count() === 2, "the actions of this row are withdrawn");
    assert.equal(await field(page).inputValue(), "", "the conversation has the first chance");
    await emit(live({ events: [first, event("u1", "user", SAID, { timestamp: now() })] }));
    await pause(5500);
    assert.equal(await field(page).inputValue(), "");
    assert.equal(await page.locator('.message[data-message-id="u1"]').count(), 1);
  }, [SAID, OTHER]],

  ["a departed message comes back into an empty box", async ({ page, emit, act, replies }) => {
    replies.push([409, { error: "gone" }]);
    await act("remove").click();
    await emit(live()); // The stream is not silent, and it does not show the message.
    await until(async () => await field(page).inputValue() === SAID, "the text is in the box");
  }, [OTHER]],

  ["a reload keeps the time of the refusal", async ({ page, emit, ready, act, replies, actions }) => {
    await field(page).fill("Half a thought");
    replies.push([409, { error: "gone" }]);
    await act("remove").click();
    await until(async () => await actions().count() === 2, "the refusal arrived");
    await pause(3500);
    await page.reload();
    await ready("moss");
    await emit(live());
    await mine(page).nth(0).locator(".receipt .again").waitFor({ timeout: 4000 });
    assert.equal(await field(page).inputValue(), "Half a thought");
  }, [SAID, OTHER]],

  ["a departed message leaves an open draft alone and offers its text", async ({ page, emit, act, replies, menu, actions }) => {
    await field(page).fill("Half a thought");
    replies.push([409, { error: "gone" }]);
    await act("remove").click();
    await until(async () => await actions().count() === 2, "the row offers no change any more");
    assert.equal(await mine(page).nth(0).locator(".receipt .again").count(), 0, "no warning while the entry can still come");
    await emit(live());
    await mine(page).nth(0).locator(".receipt .again").waitFor();
    assert.equal(await field(page).inputValue(), "Half a thought");
    await field(page).fill("");
    await menu("Edit");
    await until(async () => await field(page).inputValue() === SAID, "the person takes the text back");
  }, [OTHER]],

  ["a lost reply keeps the text, and either text of the edit can arrive", async ({ page, emit, act, texts, replies, actions, sent }) => {
    replies.push([503, { error: "uncertain" }]);
    await act("open").click();
    await act("text").fill(NEW);
    await act("save").click();
    await mine(page).nth(0).locator(".receipt .again").waitFor();
    await emit(live({ delivery: "confirmed", delivery_id: sent()[0].id }));
    assert.equal(await mine(page).nth(0).locator(".receipt .again").count(), 1, "the send receipt leaves the change uncertain");
    assert.deepEqual([await texts(), await actions().count()], [[SAID, OTHER], 2], "no second change is offered");
    await emit(live({ events: [first, event("u1", "user", NEW, { timestamp: now() })] }));
    await until(async () => (await texts())[0] === NEW, "the entry takes the place of the row");
  }, [NEW, OTHER]],

  ["a refusal keeps the text and says so, and the editor keeps what was typed", async ({ page, act, replies }) => {
    replies.push([409, { error: "write_off" }]);
    await act("open").click();
    await act("text").fill(NEW);
    await act("save").click();
    await mine(page).nth(0).getByRole("status").filter({ hasText: "Not changed" }).waitFor();
    assert.equal(await act("text").inputValue(), NEW);
  }, [SAID, OTHER]],

  ["a reply for a departed chat is not used", async ({ page, emit, open, act, replies, asked }) => {
    let answer;
    replies.push(new Promise(resolve => { answer = resolve; }));
    await act("remove").click();
    await until(() => asked.length === 1, "the request");
    await open("kite");
    await emit(live());
    const response = page.waitForResponse("**/api/control");
    answer([200, { ok: true, result: "removed" }]);
    await response;
    await open("moss");
    await emit(live());
    await mine(page).nth(0).locator(".receipt .again").waitFor();
  }, [SAID, OTHER]],

  ["a reply for an earlier generation is not used", async ({ emit, act, replies, asked }) => {
    let answer;
    replies.push(new Promise(resolve => { answer = resolve; }));
    await act("remove").click();
    await until(() => asked.length === 1, "the request");
    await emit(live({ generation: "gen-2" }));
    answer([200, { ok: true, result: "removed" }]);
    await pause(300);
  }, [SAID, OTHER]],
];

for (const [at, size] of SIZES) {
  for (const [name, run, left] of CASES) {
    test(`${name}: ${at}`, async () => {
      await withChat(async ({ page, emit, ready, open, sent }) => {
        // The answers of the server to the changes, in their order, and what the page asked for.
        const replies = [];
        const asked = [];
        await page.route("**/api/control", async route => {
          asked.push(route.request().postDataJSON());
          const [status, json] = await replies.shift();
          await route.fulfill({ status, json });
        });
        const act = action => mine(page).nth(0).locator(`[data-action="${action}"]`);
        const texts = () => mine(page).evaluateAll(rows => rows.map(row => row.dataset.rawText));
        const actions = () => page.locator(".waiting-change button");
        const fingers = async () => {
          for (const box of await actions().evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()))) {
            assert.ok(box.width >= 44 && box.height >= 44, `a finger has ${box.width} x ${box.height} px`);
          }
          await fits(page);
        };
        await emit(live());
        for (const [index, text] of [SAID, OTHER].entries()) {
          await field(page).fill(text);
          await press(page);
          await until(async () => await actions().count() === 2 * (index + 1), "the message waits");
        }
        await fingers();
        await act("open").click();
        await fingers();
        await act("cancel").click();

        await run({
          page, emit, ready, open, sent, act, texts, actions, replies, asked,
          focused: () => page.evaluate(() => document.activeElement.dataset.action),
          menu: async words => {
            await mine(page).nth(0).locator(".receipt .again").click();
            await page.getByRole("menuitem", { name: words, exact: true }).click();
          },
        });
        await until(async () => JSON.stringify(await texts()) === JSON.stringify(left), `the rows at the end: ${left}`);
        assert.ok(asked.every(({ action }) => action !== "stop"), "the turn is never stopped");
      }, { send: queued, session: "moss", size });
    });
  }
}
