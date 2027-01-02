// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The operator's post and the row in the chat list: these checks moved, unchanged, from
// tests/test_room_feed_more.js, so that each file stays at most 600 working lines. This file needs the playwright
// module like the one it moved from. The shared helpers (withRoom, the message builders and the rest) come from
// tests/test_room_feed.js, and that file runs its own checks only when it is started itself. The snapshot is
// tests/fixtures/room_snapshot.json; every other message is invented, and no request leaves the test.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { desk, fixture, fromEnd, lookLoaded, message, scrollTo, span, snapshotOf, waitForSeq,
  withRoom } = require("./test_room_feed.js");

const chat = { id: "demo", label: "Demo chat", provider: "claude", kind: "session" };
const draftOf = page => page.locator(".room .composer textarea").inputValue();

// --- The operator's post ---

// The person's own messages: the text, the word of the mark, and the line below, if there is one.
const ownRows = page => page.locator('.feed .message[data-role="operator"]').evaluateAll(rows => rows.map(row =>
  [row.querySelector(".copy").textContent, row.querySelector(".receipt")?.dataset.word ?? null, row.querySelector(".again")?.textContent ?? null]));
const ownMark = (page, text, word) => page.locator('.feed .message[data-role="operator"]').filter({ hasText: text })
  .locator(`.receipt[data-word="${word}"]`).waitFor({ state: "attached" });
const again = page => page.locator(".receipt .again");
const menu = page => page.locator("dialog.member-menu[open]");
const retry = page => menu(page).getByRole("menuitem", { name: "Send again" }).click();
const stored = (seq, body) => message(seq, { role: "user", sender_id: "operator", text: body.text, client_msg_id: body.client_msg_id,
  timestamp: Math.floor(Date.now() / 1000) }); // The room dates the copy today, as the page dated the post.
const sendsReach = async (sends, count) => {
  const end = Date.now() + 10000;
  while (sends.length < count) {
    assert.ok(Date.now() < end, `${sends.length} of ${count} posts went out`);
    await new Promise(resolve => setTimeout(resolve, 10));
  }
};

test("a post stands in the feed at once, is filled when the room has it, and never shows twice", async () => {
  let answer = null;
  await withRoom(async ({ page, emit, sends }) => {
    await emit(snapshotOf(span(1, 30)));
    await waitForSeq(page, 30);
    await lookLoaded(page);
    await scrollTo(page, 200);
    const field = page.locator(".room .composer textarea");
    await field.fill("@claude-a\u00a0please look\u200d");
    await page.locator(".room .composer").getByRole("button", { name: "Send" }).tap(); // Enter makes a line under a finger.
    await ownMark(page, "please look", "Sent");
    assert.equal(await draftOf(page), "", "the box is empty and ready");
    assert.equal(await field.evaluate(node => node === document.activeElement), true);
    assert.equal(await page.getByText("Sending").count(), 0);
    assert.ok(await fromEnd(page) <= 1, "the person sees the own message");
    await sendsReach(sends, 1);
    assert.equal(sends[0].room, "desk");
    assert.equal(sends[0].text, "@claude-a please look");
    assert.match(sends[0].client_msg_id, /^[0-9a-f]{32}$/);
    assert.deepEqual(Object.keys(sends[0]).sort(), ["client_msg_id", "room", "text"]);

    // The same element from the press to the copy of the room, at the same place: nothing flickers and nothing moves.
    const row = page.locator('.feed .message[data-role="operator"]');
    await row.evaluate(node => { window.ownRow = node; });
    const places = () => row.evaluate(node => [".body", ".sign"].map(name => {
      const { left, top, width, height } = node.querySelector(name).getBoundingClientRect();
      return [left, top, width, height].map(Math.round);
    }));
    const before = await places();
    await answer();
    await ownMark(page, "please look", "Received");
    assert.deepEqual(await places(), before);
    await emit(snapshotOf([...span(1, 30), stored(31, sends[0])]));
    await waitForSeq(page, 31);
    assert.deepEqual((await ownRows(page)).map(([, word]) => word), ["Received"]);
    assert.equal(await row.evaluate(node => node === window.ownRow), true);
    assert.deepEqual(await places(), before);
  }, { viewport: { width: 390, height: 844 }, touch: true,
    send: route => new Promise(resolve => { answer = async () => { await route.fulfill({ json: { ok: true } }); resolve(); }; }) });
});

test("two grouped posts keep their order and show the last mark and any failure", async () => {
  const answers = [];
  await withRoom(async ({ page, emit, sends }) => {
    await emit(snapshotOf(span(1, 3)));
    const field = page.locator(".room .composer textarea");
    for (const text of ["One", "Two"]) {
      await field.fill(text);
      await field.press("Enter");
    }
    await ownMark(page, "Two", "Sent");
    const signs = page.locator('.feed .message[data-role="operator"] .sign');
    const visibleSigns = () => signs.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().width > 0));
    assert.deepEqual(await visibleSigns(), [false, true]);
    assert.deepEqual(await ownRows(page), [["One", "Sent", null], ["Two", "Sent", null]]);
    await sendsReach(sends, 1);
    await new Promise(resolve => setTimeout(resolve, 100));
    assert.deepEqual(sends.map(body => body.text), ["One"], "the second one waits for the answer of the first");
    await answers[0].fulfill({ status: 409, json: { error: "other" } });
    await ownMark(page, "One", "Not sent");
    await sendsReach(sends, 2);
    await answers[1].fulfill({ json: { ok: true } });
    await ownMark(page, "Two", "Received");
    assert.deepEqual(await visibleSigns(), [true, true]);
    assert.deepEqual(await ownRows(page), [["One", "Not sent", "Not sent. Check options"], ["Two", "Received", null]]);
    await again(page).click();
    await retry(page);
    await sendsReach(sends, 3);
    await ownMark(page, "One", "Sent");
    assert.deepEqual(await visibleSigns(), [false, true]);
    await answers[2].fulfill({ status: 409, json: { error: "other" } });
    await ownMark(page, "One", "Not sent");
    assert.deepEqual(await visibleSigns(), [true, true]);
  }, { send: route => { answers.push(route); } });
});

for (const [width, touch] of [[360, true], [390, true], [900, false], [1024, true], [1440, false]]) {
  test(`at ${width} px the mark of a post lies on the lower right edge of its bubble, as in a chat, and covers nothing`, async () => {
    const answers = [];
    await withRoom(async ({ page, emit, sends }) => {
      await emit(snapshotOf(span(1, 3)));
      await waitForSeq(page, 3);
      await lookLoaded(page);
      const field = page.locator(".room .composer textarea");
      // Two groups: the first two name nobody, and the last two name one member.
      for (const text of ["First", "Yes", "@claude-a No", "@claude-a Later"]) {
        await field.fill(text);
        await field.press(touch ? "Control+Enter" : "Enter"); // Enter makes a line under a finger.
      }
      await ownMark(page, "Later", "Sent");
      const ownPosts = page.locator('.feed .message[data-role="operator"]');
      const pendingGaps = await ownPosts.evaluateAll(nodes => [0, 1, 2].map(index =>
        nodes[index + 1].getBoundingClientRect().top - nodes[index].getBoundingClientRect().bottom));
      const close = (inside, between) => inside > 0 && Math.abs(inside * 4 - between) <= 1;
      for (const index of [0, 2]) {
        assert.ok(close(pendingGaps[index], pendingGaps[1]),
          `pending posts stand close within each group: ${pendingGaps}`);
      }
      for (const [index, reply] of [{ json: { ok: true } }, { json: { ok: true } }, { status: 409, json: { error: "other" } }].entries()) {
        await sendsReach(sends, index + 1);
        await answers[index].fulfill(reply);
      }
      await sendsReach(sends, 4);
      for (const [text, word] of [["First", "Received"], ["Yes", "Received"], ["No", "Not sent"], ["Later", "Sent"]]) await ownMark(page, text, word);
      const rows = await page.locator('.feed .message[data-role="operator"]').evaluateAll(nodes => nodes.map(node => Object.fromEntries(
        [["sign", ".sign"], ["bubble", ".body"], ["face", ".face"], ["time", "time"], ["text", ".copy > p"], ["line", ".again"]]
          .map(([name, part]) => {
            const element = node.querySelector(part);
            return [name, element && getComputedStyle(element).clipPath === "none"
              ? element.getBoundingClientRect().toJSON() : null];
          }))));
      assert.equal(rows.length, 4);
      const gap = index => rows[index + 1].bubble.top - rows[index].bubble.bottom;
      assert.ok(close(gap(0), gap(1)), `own posts of a group stand close: ${gap(0)} and ${gap(1)}`);
      for (const [index, { sign, bubble, face, time, text, line }] of rows.entries()) {
        const name = `${index}: ${JSON.stringify({ sign, bubble })}`;
        assert.ok(time?.width > 0, `each post shows its time, ${name}`);
        if (index === 0) {
          assert.equal(sign.width, 0, `the next message of the group shows the mark, ${name}`);
          continue;
        }
        assert.deepEqual([sign.width, sign.height], [18, 18], name);
        assert.ok(Math.abs(sign.top + 9 - bubble.bottom) <= 1, `half over the edge, ${name}`);
        assert.ok(Math.abs(bubble.right - sign.right - 12) <= 1, `at the right, ${name}`);
        // The ring around the mark has 2 px.
        for (const above of [face, time, text].filter(Boolean)) {
          assert.ok(above.bottom <= sign.top - 1, `${name}: ${JSON.stringify(above)}`);
        }
        const next = rows[index + 1]?.bubble;
        if (next) assert.ok(next.top >= sign.bottom + 2 && next.top >= (line?.bottom ?? 0), `the next bubble is free, ${name}`);
      }
    }, { viewport: { width, height: 844 }, touch, send: route => { answers.push(route); } });
  });
}

test("a 429 keeps the text and its client_msg_id, and says when to try again", async () => {
  const send = (route, body, count) => count === 1
    ? route.fulfill({ status: 429, json: { error: "rate_limited", retry_after: 2 } })
    : route.fulfill({ json: { ok: true } });
  await withRoom(async ({ page, emit, sends }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    await field.fill("One too many");
    await field.press("Enter");
    await again(page).waitFor();
    await again(page).click();
    await menu(page).getByText(/Too many messages.*2 seconds/).waitFor();
    await retry(page);
    await menu(page).getByRole("status").filter({ hasText: /Too many messages/ }).waitFor();
    assert.equal(sends.length, 1, "Send again waits for the limit");
    await page.keyboard.press("Escape");
    await field.fill("Another text");
    await field.press("Enter");
    assert.equal(sends.length, 1, "nothing goes out before the time");
    assert.equal(await draftOf(page), "Another text");
    await page.waitForFunction(() => document.querySelector(".send-line").textContent === "");
    await again(page).click();
    await retry(page);
    await ownMark(page, "One too many", "Received");
    assert.equal(sends[1].client_msg_id, sends[0].client_msg_id);
  }, { send });
});

test("a post with no answer is repeated with one client_msg_id, then unsure, and a press tries again", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    await field.fill("Is anybody there?");
    await field.press("Enter");
    await ownMark(page, "Is anybody there?", "Sent");
    await again(page).waitFor({ timeout: 20000 });
    assert.equal(await again(page).textContent(), "Not sure it arrived. Check options");
    assert.equal(sends.length, 4, "one try and three repeats");
    assert.equal(await draftOf(page), "");
    assert.equal(await page.locator(".send-line").textContent(), "", "one line about it, at the message");

    await again(page).click();
    await menu(page).waitFor();
    assert.equal(sends.length, 4, "opening the menu sends nothing");
    await retry(page);
    await ownMark(page, "Is anybody there?", "Not sent");
    await again(page).click();
    await retry(page);
    await ownMark(page, "Is anybody there?", "Received");
    assert.equal(new Set(sends.map(body => body.client_msg_id)).size, 1, "the room can never store it twice");
  }, { send: (route, body, count) => count <= 4 ? route.abort()
    : count === 5 ? route.fulfill({ status: 409, json: { error: "other" } }) : route.fulfill({ json: { ok: true } }) });
});

test("a reload keeps each post with its client_msg_id, and sends nothing by itself", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    const field = page.locator(".room .composer textarea");
    const reload = async (messages = span(1, 3)) => {
      await page.reload();
      await page.waitForFunction(() => window.testStream);
      await emit(snapshotOf(messages));
      await waitForSeq(page, 3);
    };
    await emit(snapshotOf(span(1, 3)));
    for (const text of ["Is anybody there?", "And here?"]) {
      await field.fill(text);
      await field.press("Enter");
    }
    await sendsReach(sends, 1);
    await reload();
    await again(page).first().waitFor();
    assert.deepEqual(await ownRows(page), [["Is anybody there?", "Not sure", "Not sure it arrived. Check options"],
      ["And here?", "Not sent", "Not sent. Check options"]]);
    assert.equal(await draftOf(page), "");
    assert.equal(sends.length, 1);
    await again(page).first().click();
    await retry(page);
    await ownMark(page, "Is anybody there?", "Received");
    assert.equal(sends[1].client_msg_id, sends[0].client_msg_id);

    // The room has the first one now, so only the other one comes back.
    await emit(snapshotOf([...span(1, 3), stored(4, sends[0])]));
    await waitForSeq(page, 4);
    await reload([...span(1, 3), stored(4, sends[0])]);
    await again(page).waitFor();
    assert.deepEqual((await ownRows(page)).map(([text, word]) => [text, word]), [["Is anybody there?", null], ["And here?", "Not sent"]]);
  }, { send: (route, body, count) => count === 1 ? new Promise(() => {}) : route.fulfill({ json: { ok: true } }) });
});

test("a message on the stream answers the post that is still waiting", async () => {
  await withRoom(async ({ page, emit, sends }) => {
    await emit(snapshotOf(span(1, 3)));
    const field = page.locator(".room .composer textarea");
    await field.fill("Hello all");
    await field.press("Enter");
    await sendsReach(sends, 1);
    await emit(snapshotOf([...span(1, 3), stored(4, sends[0])]));
    await waitForSeq(page, 4);
    assert.deepEqual(await ownRows(page), [["Hello all", "Received", null]]);
    // Longer than the wait before the first repeat.
    await new Promise(resolve => setTimeout(resolve, 1500));
    assert.equal(sends.length, 1, "nothing is repeated");
    assert.equal(await page.getByText("Hello all").count(), 1);
  }, { send: route => new Promise(resolve => setTimeout(resolve, 300)).then(() => route.abort()) });
});

// --- The row in the chat list ---

test("the row counts what this device has not shown, and opening the room ends the count", async () => {
  let last = 10;
  const summary = () => ({ room_generation: fixture.room_generation, last_seq: last, new_to_person: last - 10, member_count: 2, paused: false, muted: false });
  await withRoom(async ({ page, emit }) => {
    const row = page.locator('#session-list [data-session="desk"]');
    // A wide page has the state as the label of the dot. The drawer of a phone shows the whole line.
    await row.getByRole("img", { name: "Connected", exact: true }).waitFor();
    assert.match(await row.textContent(), /^\s*Desk.*2 agents/);
    assert.match(await page.locator('#mobile-session-list [data-session="desk"]').textContent(), /Desk.*Connected · 2 agents/);
    assert.equal(await row.locator(".unread").count(), 0, "an old history is not news on a new device");
    last = 13;
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await row.getByText("3 unread messages for you").waitFor();

    await row.click();
    await page.waitForFunction(() => window.testStream.url.startsWith("/api/room/events"));
    await emit(snapshotOf(span(1, 13)));
    await waitForSeq(page, 13);
    await row.locator(".unread").waitFor({ state: "detached" });
    const seen = await page.evaluate(() => JSON.parse(localStorage.getItem("parlor-room:room-seen:desk")));
    assert.deepEqual(seen, { generation: fixture.room_generation, seq: 13 });
  }, { sessions: [chat, desk], summary, hash: "#s=demo" });
});
