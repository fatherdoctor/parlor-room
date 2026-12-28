// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The picture of the room (its sizes and places with the look of the page), the operator's post, and the row in
// the chat list: these checks moved, unchanged, from tests/test_room_feed.js, so that each file stays under
// 1,000 lines. This file needs the playwright module like the one it moved from. The shared helpers (withRoom,
// the message builders and the rest) come from there, and that file runs its own checks only when it is started
// itself. The snapshot is tests/fixtures/room_snapshot.json; every other message is invented, and no request
// leaves the test.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { agents, desk, fixture, fromEnd, lookLoaded, message, scrollTo, span, snapshotOf, waitForDraft, waitForSeq,
  withRoom } = require("./test_room_feed.js");

const chat = { id: "demo", label: "Demo chat", provider: "claude", kind: "session" };
const draftOf = page => page.locator(".room .composer textarea").inputValue();

// --- The picture: sizes and places with the look of the page ---

const boxOf = (page, selector) => page.locator(selector).first().evaluate(node => {
  const { left, right, top, bottom, width, height } = node.getBoundingClientRect();
  return { left, right, top, bottom, width, height };
});

for (const [width, height] of [[1280, 720], [390, 844], [320, 640]]) {
  test(`at ${width} px a notice crosses the feed and the message box has its width`, async () => {
    await withRoom(async ({ page, emit }) => {
      await emit(fixture);
      await waitForSeq(page, 415);
      await lookLoaded(page);
      const feed = await boxOf(page, ".feed");
      const notice = await boxOf(page, '.message[data-kind="notice"] .body');
      const middle = box => (box.left + box.right) / 2;
      assert.ok(notice.width > feed.width * 0.7, `the notice has ${notice.width} of ${feed.width} px`);
      assert.ok(Math.abs(middle(notice) - middle(feed)) < 8, "the notice is centered");

      const panel = await boxOf(page, ".room .composer");
      const bubble = await boxOf(page, '.message[data-kind="message"][data-role="agent"] > .body');
      assert.ok(Math.abs(panel.left - bubble.left) <= 1 && Math.abs(panel.right - bubble.right) <= 1, "the box has the edges of the messages");
      const parts = await Promise.all([".composer textarea", ".at-button", ".add-button", ".send-button"].map(part => boxOf(page, `.room ${part}`)));
      const [text, at, , send] = parts;
      for (const part of parts) assert.ok(part.height >= 44 && part.width >= 44, JSON.stringify(parts));
      for (const [index, part] of parts.slice(2).entries()) {
        assert.ok(part.bottom === at.bottom && part.left >= parts[index + 1].right, "@, + and Send stand in one row");
      }
      if (width > 704) assert.ok(text.right <= at.left && text.bottom === at.bottom, "the text, then its buttons");
      else assert.ok(text.bottom <= at.top && text.width >= width * 0.8, "the text above its buttons");
      assert.ok(panel.right - send.right < 10 && panel.height < (width > 704 ? 60 : 110), `${panel.height} px`);
    }, { viewport: { width, height } });
  });
}

for (const width of [640, 704, 768, 1440]) {
  test(`at ${width} px "@", "+" and Send lie side by side at the end of the box, with one gap`, async () => {
    await withRoom(async ({ page, emit }) => {
      const one = { members: fixture.members.slice(0, 1), room: { ...fixture.room, needs_mention: false } };
      // The words about whom the text asks stand before the buttons, and a room with one agent has no "@".
      for (const [extra, text, names] of [[{}, "", [".at-button", ".add-button", ".send-button"]],
        [{}, "@claude-a please look", [".asks button", ".at-button", ".add-button", ".send-button"]],
        [one, "", [".add-button", ".send-button"]]]) {
        await emit({ ...fixture, ...extra });
        await waitForSeq(page, 415);
        await lookLoaded(page);
        await page.locator(".room .composer textarea").fill(text);
        await page.locator(`.room ${names[0]}`).waitFor();
        await page.waitForFunction(count => document.querySelectorAll(".room .at-button").length === count, names.includes(".at-button") ? 1 : 0);
        const parts = await Promise.all(names.map(name => boxOf(page, `.room ${name}`)));
        const words = `${text}: ${JSON.stringify(parts)}`;
        for (const [index, part] of parts.entries()) {
          if (index) assert.ok(part.left >= parts[index - 1].right && part.bottom === parts[0].bottom, words);
          if (names[index].startsWith(".asks")) continue;
          assert.ok(Math.abs(part.width - 44) <= .5, words);
          if (index && !names[index - 1].startsWith(".asks")) assert.ok(Math.abs(part.left - parts[index - 1].right - 4) <= .5, words);
        }
        assert.ok((await boxOf(page, ".room .composer")).right - parts.at(-1).right < 10, words);
      }
    }, { viewport: { width, height: 740 } });
  });
}

test("on a phone of 360 px the message box takes at least 85 % of the page, and the text grows to five lines", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    await waitForSeq(page, 415);
    await lookLoaded(page);
    const lines = async () => (await boxOf(page, ".room .composer textarea")).height - 44;
    assert.ok((await boxOf(page, ".room .composer")).width >= 360 * 0.85, "the box");
    const field = page.locator(".room .composer textarea");
    assert.ok((await boxOf(page, ".room .composer textarea")).width >= 360 * 0.85, "the text too");
    for (const [count, more] of [[1, 0], [3, 48], [5, 96], [9, 96]]) {
      await field.fill(Array(count).fill("A line").join("\n"));
      assert.ok(Math.abs(await lines() - more) <= 1, `${count} lines: ${await lines()}`);
    }
    const outline = await field.evaluate(node => getComputedStyle(node).outlineStyle);
    assert.equal(outline, "none", "the box has one line around it, not two");
  }, { viewport: { width: 360, height: 740 }, touch: true });
});

test("the person's own message is filled and as wide as the others, with the face and sharp corner at the right, on a phone and on a wide page", async () => {
  for (const width of [390, 1280]) {
    await withRoom(async ({ page, emit }) => {
      await emit(snapshotOf([message(1, { role: "user", sender_id: "operator", text: "Short." }), message(2, { text: "Short." }),
        message(3, { role: "user", sender_id: "operator", text: "A long line. ".repeat(40) }),
        message(4, { role: "user", sender_id: "operator", text: "Short." })]));
      await waitForSeq(page, 4);
      await lookLoaded(page);
      const [own, other, face, name, time] = await Promise.all(['[data-seq="1"] .body', '[data-seq="2"] .body', '[data-seq="1"] .face',
        '[data-seq="1"] .name', '[data-seq="1"] time'].map(part => boxOf(page, `.feed ${part}`)));
      const long = await boxOf(page, '.feed [data-seq="3"] .body');
      for (const box of [own, long]) {
        assert.ok(Math.abs(box.left - other.left) <= 1 && Math.abs(box.right - other.right) <= 1, `${box.width} and ${other.width}`);
      }
      assert.ok(name.width > 0 && name.left - own.left < 60, "the name is at the left");
      assert.ok(name.right <= time.left && time.right < face.left, "the time fits between the name and the face");
      assert.ok(face.width > 0 && face.right < own.right && own.right - face.right < 20, "the face is inside the right edge");
      assert.ok(face.top > own.top && face.top < name.bottom && time.top < name.bottom && time.bottom > name.top,
        "the face and time share the name line");
      const corners = await Promise.all([1, 2, 4].map(seq => page.locator(`.feed [data-seq="${seq}"] .body`)
        .evaluate(node => getComputedStyle(node).borderRadius)));
      assert.deepEqual(corners, ["14px 4px 14px 14px", "4px 14px 14px", "14px 4px 14px 14px"]);
      const rows = await Promise.all([2, 3, 4].map(seq => boxOf(page, `.feed [data-seq="${seq}"]`)));
      const groupGap = rows[1].top - rows[0].bottom;
      const insideGap = rows[2].top - rows[1].bottom;
      assert.ok(insideGap > 0 && Math.abs(insideGap * 4 - groupGap) <= 1, `${insideGap} and ${groupGap}`);
      const copies = await Promise.all([3, 4].map(seq => boxOf(page, `.feed [data-seq="${seq}"] .copy`)));
      assert.ok(Math.abs(copies[0].left - copies[1].left) <= 1, "the grouped text shares one left edge");
      assert.equal(await page.locator('.feed [data-seq="4"] .face').isVisible(), false);
      const [fill, plain] = await page.locator(".feed .body").evaluateAll(nodes => nodes.map(node => getComputedStyle(node).backgroundColor));
      assert.notEqual(fill, plain);
    }, { viewport: { width, height: 740 } });
  }
});

test("nothing scrolls the page sideways at 320 px or at twice the text size", async () => {
  await withRoom(async ({ page, emit }) => {
    const wide = `| ${"Column | ".repeat(12)}\n|${"---|".repeat(12)}\n| ${"value | ".repeat(12)}`;
    await emit(snapshotOf([message(1, { text: "x".repeat(300) }), message(2, { text: `https://example.org/${"a".repeat(300)}` }),
      message(3, { text: `\`\`\`\n${"code ".repeat(80)}\n\`\`\`` }), message(4, { text: wide })],
    { members: [...fixture.members, ...agents(10)] }));
    await waitForSeq(page, 4);
    await lookLoaded(page);
    for (const size of ["100%", "200%"]) {
      await page.evaluate(value => { document.documentElement.style.fontSize = value; }, size);
      const over = await page.evaluate(() => ["html", ".room", ".feed", ".room-head", ".room .composer"].filter(name => {
        const node = document.querySelector(name);
        return node.scrollWidth > node.clientWidth;
      }));
      assert.deepEqual(over, [], size);
      const head = await boxOf(page, ".room-head");
      const faces = await boxOf(page, ".open-members");
      assert.ok(faces.bottom <= head.bottom && faces.right <= head.right, "the head holds its button");
    }
    const table = await page.locator(".table-scroll").evaluate(node => [node.scrollWidth, node.clientWidth]);
    assert.ok(table[0] > table[1], "a wide table scrolls in its own box");
  }, { viewport: { width: 320, height: 640 } });
});

for (const width of [360, 412]) {
  test(`at ${width} px the faces of four agents all stand beside the title`, async () => {
    await withRoom(async ({ page, emit }) => {
      await emit(snapshotOf(span(1, 3), { room: { ...fixture.room, label: "House" }, members: agents(4) }));
      await waitForSeq(page, 3);
      await lookLoaded(page);
      const targets = await page.locator(".face-row button").evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
      const title = await page.locator(".room-title h1").evaluate(node => ({ ...node.getBoundingClientRect().toJSON(),
        cut: node.scrollWidth > node.clientWidth || node.offsetHeight > 1.5 * parseFloat(getComputedStyle(node).lineHeight) }));
      assert.equal(targets.length, 4);
      assert.equal(await page.locator(".open-members").count(), 0);
      assert.equal(title.cut, false, "the name is whole and has one line");
      for (const [index, box] of targets.entries()) {
        assert.ok(box.width >= 40 && box.height >= 44 && box.left >= (index ? targets[index - 1].right : title.right), JSON.stringify(targets));
        assert.equal(box.top, targets[0].top, "one row");
      }
      assert.ok(targets[3].right <= (await boxOf(page, "#open-menu")).left, "clear of the three dots");
      assert.ok((await boxOf(page, ".room-head")).height <= 56);
    }, { viewport: { width, height: 740 }, touch: true });
  });
}

test("an address too wide for a phone is one shortened line, whole for a reader and for a copy", async () => {
  await withRoom(async ({ page, emit }) => {
    const long = `https://example.org/${"tides/".repeat(30)}harbor`;
    await emit(snapshotOf([message(1, { text: `Look here: ${long}.` }), message(2, { text: "Short: https://example.org/a." })]));
    await waitForSeq(page, 2);
    const [wide, short] = await page.locator(".feed a.address").evaluateAll(list => list.map(node => {
      const { height, right } = node.getBoundingClientRect();
      const body = node.closest(".body").getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(node);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      return { text: node.textContent, copied: String(getSelection()), cut: node.scrollWidth > node.clientWidth, height, inside: right <= body.right };
    }));
    assert.deepEqual([wide.text, wide.copied, wide.cut, wide.inside], [long, long, true, true]);
    assert.deepEqual([short.text, short.cut, short.inside], ["https://example.org/a", false, true]);
    assert.ok(Math.abs(wide.height - short.height) < 1, "one line");
    assert.equal(await page.locator(".feed").evaluate(node => node.scrollWidth <= node.clientWidth), true);
  }, { viewport: { width: 360, height: 740 }, touch: true });
});

test("a member has one face and one color in every place, and no two members share them", async () => {
  await withRoom(async ({ page, emit }) => {
    const members = [{ ...agents(1)[0], profile: { name: "First", face: "owl", look: "rose" } }, ...agents(5).slice(1)];
    await emit(snapshotOf(members.map((member, index) => message(index + 1, { sender_id: member.id })), { members }));
    await waitForSeq(page, 5);
    await lookLoaded(page);
    const facesIn = selector => page.locator(`${selector} .face`).evaluateAll(nodes =>
      nodes.map(node => `${node.dataset.face} ${node.dataset.color}`));
    const side = await facesIn(".room-side .member[data-color]");
    assert.equal(side[0], "owl rose");
    assert.equal(new Set(side.map(words => words.split(" ")[0])).size, 5);
    assert.equal(new Set(side.map(words => words.split(" ")[1])).size, 5);
    assert.ok(side.every(words => !/blank|slate|undefined/.test(words)), side.join());
    assert.deepEqual(await facesIn(".feed"), side);
    assert.deepEqual(await facesIn(".face-row"), side);
    for (const [width, count, rest] of [[412, 3, "+2"], [360, 3, "+2"], [340, 2, "+3"]]) {
      await page.setViewportSize({ width, height: 740 });
      await page.waitForFunction(text => document.querySelector(".open-members")?.textContent === text, rest);
      assert.deepEqual(await facesIn(".face-row"), side.slice(0, count));
      const targets = await page.locator(".face-row button").evaluateAll(nodes => nodes.map(node => {
        const { left, right, width: wide, height } = node.getBoundingClientRect();
        return { left, right, wide, height };
      }));
      for (const [index, box] of targets.entries()) {
        assert.ok(box.wide >= 40 && box.height >= 44 && (!index || box.left >= targets[index - 1].right), JSON.stringify(targets));
      }
      assert.ok(targets[0].left >= (await boxOf(page, ".room-title")).right, "beside the title");
    }
  });
});

test("in the head of a phone the busy faces come first, and none moves while they are in use", async () => {
  await withRoom(async ({ page, emit }) => {
    const five = busy => agents(5).map((member, index) => ({ ...member, profile: { name: `Agent ${index}`,
      look: ["teal", "amber", "blue", "rose", "green"][index] }, running: busy.includes(index) }));
    const show = busy => emit(snapshotOf(span(1, 3), { members: five(busy) }));
    const row = page.locator(".face-row");
    const button = row.locator("button").first();
    const colors = () => row.locator(".face").evaluateAll(nodes => nodes.map(node => node.dataset.color));
    const waitFor = expected => page.waitForFunction(words => words === [...document.querySelectorAll(".face-row .face")]
      .map(node => node.dataset.color).join(), expected.join());
    const signs = () => row.locator(".face").evaluateAll(nodes => nodes.map(node => node.dataset.busy ?? ""));
    await show([]);
    await waitFor(["teal", "amber", "blue"]);
    await show([1, 4]);
    await waitFor(["amber", "green", "teal"]);
    assert.deepEqual(await signs(), ["true", "true", ""]);
    assert.equal(await row.locator(".open-members").textContent(), "+2");

    for (const [hold, release] of [[() => button.focus(), () => page.evaluate(() => document.activeElement.blur())], [() => row.hover(), () => page.mouse.move(5, 600)]]) {
      await hold();
      await show([3]);
      await page.waitForFunction(() => !document.querySelector(".face-row .face[data-busy]"));
      assert.deepEqual(await colors(), ["amber", "green", "teal"], "nothing jumps");
      await release();
      await waitFor(["rose", "teal", "amber"]);
      await show([1, 4]);
      await waitFor(["amber", "green", "teal"]);
    }

    // The sign stays clear of the middle of the face.
    await lookLoaded(page);
    const sign = await row.locator(".face").first().evaluate(node => {
      const { width, height, right, bottom } = getComputedStyle(node, "::after");
      return { left: node.offsetWidth - parseFloat(right) - parseFloat(width), top: node.offsetHeight - parseFloat(bottom)
        - parseFloat(height), face: node.offsetWidth };
    });
    assert.ok(sign.left > sign.face / 2 && sign.top > sign.face * .75, JSON.stringify(sign));
  }, { viewport: { width: 411, height: 844 } });
});

test("on a touch screen the heads of all messages are equally high, and each control is a full target", async () => {
  await withRoom(async ({ page, emit }) => {
    const long = message(416, { text: "A line\n".repeat(30) });
    await emit({ ...fixture, messages: [...fixture.messages, long] });
    await waitForSeq(page, 416);
    await lookLoaded(page);
    const heads = await page.locator('.message[data-kind="message"] .by').evaluateAll(nodes => nodes.map(node => node.offsetHeight));
    assert.ok(Math.abs(heads[0] - heads[1]) <= 1 && heads[0] < 30, heads.join());
    await page.evaluate(() => { document.documentElement.dataset.textSize = "small"; });
    for (const part of [".feed button.name", ".fold", ".face-row button", ".at-button", ".add-button", ".send-button"]) {
      const box = await boxOf(page, `.room ${part}`);
      assert.ok(box.height >= 44 && box.width >= (part.startsWith(".face-row") ? 40 : 44), `${part}: ${box.width} x ${box.height}`);
    }
  }, { viewport: { width: 390, height: 844 }, touch: true });
});

test("in full screen the controls stay clear of the round corners of a phone, and a tab loses no space", async () => {
  for (const [width, height] of [[390, 844], [390, 480]]) {
    await withRoom(async ({ page, emit }) => {
      await emit(snapshotOf(span(1, 9), { room: { ...fixture.room, label: "Signal Lab" }, members: agents(5), offers: ["nudge", "mute"] }));
      await waitForSeq(page, 9);
      await lookLoaded(page);
      // The icon has to stay clear, not the space for the finger around it.
      const corners = ["#open-sessions > span", "#open-menu > span", ".room .composer"];
      const boxes = () => Promise.all(corners.map(name => boxOf(page, name)));
      const [menu, more, box] = await boxes();
      assert.deepEqual([box.left, width - box.right], [12, 12], "a tab");
      assert.ok(Math.abs(menu.left - 12) <= 1 && width - more.right < 24, `a tab: ${menu.left}, ${width - more.right}`);
      assert.ok(menu.top < 28 && height - box.bottom === 8, `a tab: ${menu.top}, ${height - box.bottom}`);

      // The browser allows full screen only after a press.
      await page.evaluate(() => document.addEventListener("click", () => document.documentElement.requestFullscreen(), { once: true }));
      await page.locator(".message .copy").last().click();
      await page.waitForFunction(() => matchMedia("(display-mode: fullscreen)").matches);
      const away = async name => {
        for (const box of await page.locator(name).evaluateAll(nodes => nodes.filter(node => node.offsetWidth).map(node => {
          const { left, top, right, bottom } = node.getBoundingClientRect();
          return [left, top, innerWidth - right, innerHeight - bottom];
        }))) {
          assert.ok(Math.min(box[0], box[2]) >= 19.5 && Math.min(box[1], box[3]) >= 17.5, `${name}: ${box}`);
        }
      };
      for (const name of corners) await away(name);
      const full = await boxes();
      const lines = await page.locator(".room-title h1").evaluate(node => node.offsetHeight / parseFloat(getComputedStyle(node).lineHeight));
      assert.ok(lines < 1.5, "the title keeps one line");
      assert.ok(full[0].top <= 44 && height - full[2].bottom <= 20, "no more space than that");
      assert.ok(full[2].right - full[2].left >= width * 0.85, "the box keeps its width");

      await page.locator(".open-members").click();
      await away("dialog.room-dialog");
      await page.locator(".room-dialog .member button.name").last().click();
      await away(".member-menu button"); // The sheet itself lies on the lower edge.
      await page.keyboard.press("Escape");
      if (await page.locator("dialog[open]").count()) await page.keyboard.press("Escape");

      // An upright page of 480 px has the keyboard below it, so the box has no round corners there. A long text stops
      // at five lines and leaves a part of the messages in sight.
      await page.locator(".room .composer textarea").fill("A line\n".repeat(12));
      await page.locator(".room .composer textarea").focus();
      const below = height - (await boxOf(page, ".room .composer")).bottom;
      assert.ok(height === 480 ? below < 6 : below >= 17.5, `while typing: ${below}`);
      assert.ok((await boxOf(page, ".feed")).height > 100, "messages stay in sight");
    }, { viewport: { width, height }, touch: true });
  }
});

test("a key in the text draws no message again", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf(span(1, 30)));
    await waitForSeq(page, 30);
    await lookLoaded(page);
    // Each draw of the feed measures where the reader is, so it asks the rows for their boxes.
    await page.evaluate(() => {
      window.measured = 0;
      const { getBoundingClientRect } = Element.prototype;
      Element.prototype.getBoundingClientRect = function () {
        if (this.matches(".message")) window.measured += 1;
        return getBoundingClientRect.call(this);
      };
    });
    await page.locator(".room .composer textarea").click();
    await page.keyboard.type("Hello there");
    assert.equal(await page.evaluate(() => window.measured), 0);
  });
});

test("the @ button types an @ at the cursor, apart from the word before it", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    const button = page.getByRole("button", { name: "Mention a member" });
    await button.click();
    await waitForDraft(page, "@");
    assert.equal(await field.evaluate(node => node === document.activeElement), true);
    await field.fill("ask now");
    await field.evaluate(node => node.setSelectionRange(3, 3));
    await button.click();
    await waitForDraft(page, "ask @ now");
    assert.equal(await field.evaluate(node => node.selectionStart), 5);
  });
});

test("the times follow the setting of the reader, in the feed and in a notice", async () => {
  for (const [locale, words] of [["en-US", /^\d{1,2}:\d\d\s[AP]M$/], ["de-DE", /^\d{1,2}:\d\d$/]]) {
    await withRoom(async ({ page, emit }) => {
      await emit(fixture);
      await waitForSeq(page, 415);
      const times = await page.locator(".feed time").allTextContents();
      assert.equal(times.length, 3);
      for (const time of times) assert.match(time, words, locale);
    }, { locale });
  }
});

test("the message box shows the keyboard focus, and code has a ground of its own", async () => {
  await withRoom(async ({ page, emit }) => {
    await emit(snapshotOf([message(1, { text: "```\ncode\n```" })]));
    await waitForSeq(page, 1);
    await lookLoaded(page);
    const line = () => page.locator(".room .composer").evaluate(node => getComputedStyle(node).borderTopColor);
    const before = await line();
    await page.locator(".room .composer textarea").focus();
    assert.notEqual(await line(), before, "the line around the box changes");
    const [bubble, pre, code] = await page.evaluate(() => [".message .body", ".message pre", ".message pre code"]
      .map(name => getComputedStyle(document.querySelector(name)).backgroundColor));
    assert.notEqual(pre, bubble);
    assert.equal(code, "rgba(0, 0, 0, 0)", "the text does not cover the ground of the box");
  });
});

// --- The operator's post ---

// The person's own messages: the text, the word of the mark, and the line below, if there is one.
const ownRows = page => page.locator('.feed .message[data-role="operator"]').evaluateAll(rows => rows.map(row =>
  [row.querySelector(".copy").textContent, row.querySelector(".receipt")?.dataset.word ?? null, row.querySelector(".again")?.textContent ?? null]));
const ownMark = (page, text, word) => page.locator('.feed .message[data-role="operator"]').filter({ hasText: text })
  .locator(`.receipt[data-word="${word}"]`).waitFor({ state: "attached" });
const again = page => page.locator(".receipt .again");
const stored = (seq, body) => message(seq, { role: "user", sender_id: "operator", text: body.text, client_msg_id: body.client_msg_id });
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
    assert.deepEqual(await ownRows(page), [["One", "Not sent", "Not sent. Tap to try again"], ["Two", "Received", null]]);
    await again(page).click();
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
    ? route.fulfill({ status: 429, json: { error: "rate_limited", retry_after: 1 } })
    : route.fulfill({ json: { ok: true } });
  await withRoom(async ({ page, emit, sends }) => {
    await emit(fixture);
    const field = page.locator(".room .composer textarea");
    await field.fill("One too many");
    await field.press("Enter");
    await again(page).waitFor();
    assert.equal(await again(page).textContent(), "Not sent: too many messages. Tap to try again after 1 second");
    await field.fill("Another text");
    await field.press("Enter");
    assert.equal(sends.length, 1, "nothing goes out before the time");
    assert.equal(await draftOf(page), "Another text");
    await page.waitForFunction(() => document.querySelector(".send-line").textContent === "");
    await again(page).click();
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
    assert.equal(await again(page).textContent(), "Not sure it arrived. Tap to try again");
    assert.equal(sends.length, 4, "one try and three repeats");
    assert.equal(await draftOf(page), "");
    assert.equal(await page.locator(".send-line").textContent(), "", "one line about it, at the message");

    await again(page).click();
    await ownMark(page, "Is anybody there?", "Not sent");
    await again(page).click();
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
    assert.deepEqual(await ownRows(page), [["Is anybody there?", "Not sure", "Not sure it arrived. Tap to try again"],
      ["And here?", "Not sent", "Not sent. Tap to try again"]]);
    assert.equal(await draftOf(page), "");
    assert.equal(sends.length, 1);
    await again(page).first().click();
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
