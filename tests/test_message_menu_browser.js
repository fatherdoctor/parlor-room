// The menu at "Check options" while the list of messages is drawn anew under it, in a chat and in a room, and the one
// highlight of its entries, which the menu of a face has too.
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

// The place and the look of each entry of the open menu, and what the picker of names has for its selected row.
const drawn = (page, title) => menu(page).evaluate((node, selector) => {
  const look = one => {
    const { backgroundColor, boxShadow, outlineStyle, outlineWidth } = getComputedStyle(one);
    return { ground: backgroundColor, shadow: boxShadow, outline: outlineStyle === "none" ? "none" : `${outlineStyle} ${outlineWidth}` };
  };
  const probe = document.createElement("div");
  probe.style.cssText = "background: var(--current); box-shadow: inset 4px 0 var(--signal)";
  node.append(probe);
  const wanted = look(probe);
  probe.remove();
  const inside = node.getBoundingClientRect().left + node.clientLeft;
  return {
    wanted, width: node.clientWidth, title: node.querySelector(selector).getBoundingClientRect().left - inside,
    color: getComputedStyle(node).color,
    entries: [...node.querySelectorAll("[role=menuitem]")].map(entry => {
      const words = document.createRange();
      words.selectNodeContents(entry);
      const box = entry.getBoundingClientRect(), style = getComputedStyle(entry);
      return { look: look(entry), left: box.left - inside, width: box.width, words: words.getBoundingClientRect().left - inside,
        frame: [style.borderTopLeftRadius, style.borderTopStyle, style.borderTopWidth, style.color] };
    }),
  };
}, title);

async function oneHighlight(page, title) {
  await menu(page).waitFor();
  const plain = { ground: "rgba(0, 0, 0, 0)", shadow: "none", outline: "none" };
  const entry = index => menu(page).locator("[role=menuitem]").nth(index);
  const point = async index => {
    const { x, y, width, height } = await entry(index).boundingBox();
    await page.mouse.move(x + width / 2, y + height / 2);
  };
  const { wanted, ...place } = await drawn(page, title);
  assert.ok(place.entries.length > 2);
  assert.notEqual(wanted.ground, plain.ground);
  for (const { left, width, words, frame } of place.entries) {
    assert.ok(Math.abs(left) <= 1 && Math.abs(width - place.width) <= 1, `an entry of ${width} px at ${left} in a menu of ${place.width}`);
    assert.ok(words >= 8 && Math.abs(words - place.title) <= 1, `the words start at ${words}, the title at ${place.title}`);
    assert.deepEqual(frame, ["0px", "solid", "1px", place.color]);
  }
  for (const [what, act, lit] of [
    ["the menu opens", () => {}, 0],
    ["the mouse is over the first entry", () => point(0), 0],
    ["a touch moves over the second entry", () => entry(1).dispatchEvent("pointermove", { pointerType: "touch" }), 0],
    ["the mouse moves to the second entry", () => point(1), 1],
    ["arrow down, with the mouse still there", () => page.keyboard.press("ArrowDown"), 2],
    ["arrow up", () => page.keyboard.press("ArrowUp"), 1],
  ]) {
    await act();
    const { entries } = await drawn(page, title);
    assert.deepEqual(entries.map(({ look }) => look), entries.map((_, index) => index === lit ? wanted : plain), what);
  }
  await page.emulateMedia({ forcedColors: "active" });
  const outlines = (await drawn(page, title)).entries.map(({ look }) => look.outline !== "none");
  assert.deepEqual(outlines, outlines.map((_, index) => index === 1), "forced colors keep the outline");
}

for (const [at, size] of VIEWS) {
  for (const colorScheme of ["light", "dark"]) {
    const scheme = page => page.evaluate(() => document.documentElement.dataset.scheme);
    test(`the menu in a chat has one highlight, as wide as the menu: ${at}, ${colorScheme}`, async () => {
      await withChat(async chat => {
        const { page } = chat;
        await failInChat(chat, false);
        assert.equal(await scheme(page), colorScheme);
        await again(page).click();
        await oneHighlight(page, ".menu-why > strong");
      }, { size: { ...size, colorScheme }, send: refuse });
    });

    test(`the menu of a face in a room has the same highlight: ${at}, ${colorScheme}`, async () => {
      // This harness needs Playwright when it is loaded.
      const { withRoom: withFaces } = require("./room_menu_page.js");
      await withFaces(async ({ page }) => {
        assert.equal(await scheme(page), colorScheme);
        await page.locator(size.isMobile ? ".face-row button" : ".room-side .member[data-color]:not([data-role]) button.name").first().click();
        await oneHighlight(page, ".member");
      }, { viewport: size.viewport, touch: Boolean(size.hasTouch), colorScheme });
    });
  }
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
