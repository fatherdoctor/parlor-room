// Run with playwright and Chromium: the checks on GitHub look for the first word. Set CHROMIUM_PATH to use a system browser.
// The browser uses a fixed zone and an invented room history.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { lookLoaded, message, snapshotOf, waitForSeq, withRoom } = require("./test_room_feed.js");

const zone = "America/Chicago";
const stamp = time => Date.parse(time) / 1000;
const row = (seq, time, kind = "message") => message(seq, { timestamp: stamp(time), kind });
const beforeMidnight = "2026-12-31T05:59:00Z";
const afterMidnight = "2026-12-31T06:01:00Z";
const beforeClockChange = "2026-11-01T06:59:00Z";
const afterClockChange = "2026-11-01T07:01:00Z";
const atSeq = (page, seq) => page.locator(`.feed [data-seq="${seq}"]`);
const top = locator => locator.evaluate(node => node.getBoundingClientRect().top);

async function datesBefore(page, expected, locale) {
  const lines = page.locator(".feed > time");
  const labels = await lines.evaluateAll(nodes => nodes.map(node => ({
    day: node.dateTime, next: Number(node.nextElementSibling?.dataset.seq), words: node.textContent,
  })));
  assert.deepEqual(labels.map(({ day, next }) => [day, next]), expected);
  const spoken = await lines.first().ariaSnapshot();
  assert.equal(spoken.split(labels[0].words).length - 1, 1);
  for (const { day, words } of labels) {
    const parts = new Intl.DateTimeFormat(locale, {
      timeZone: zone, weekday: "long", year: "numeric", month: "numeric", day: "numeric",
    }).formatToParts(new Date(`${day}T18:00:00Z`));
    assert.deepEqual(words.match(/\d+/g), parts.filter(part => /^\d+$/.test(part.value)).map(part => part.value));
    assert.ok(words.includes(parts.find(part => part.type === "weekday").value));
  }
}

async function checkLayout(page) {
  const metrics = () => page.locator(".feed > time").first().evaluate(node => {
    const feed = node.parentElement;
    const root = document.documentElement;
    const range = document.createRange();
    range.selectNodeContents(node);
    const box = node.getBoundingClientRect();
    const messageBox = node.nextElementSibling.getBoundingClientRect();
    return {
      size: parseFloat(getComputedStyle(node).fontSize),
      textLines: range.getClientRects().length,
      rules: ["::before", "::after"].map(side => {
        const style = getComputedStyle(node, side);
        return { width: parseFloat(style.width), height: parseFloat(style.height) };
      }),
      overflow: Math.max(root.scrollWidth - root.clientWidth, feed.scrollWidth - feed.clientWidth),
      edgeDifference: Math.max(Math.abs(box.left - messageBox.left), Math.abs(box.right - messageBox.right)),
    };
  });
  const standard = await metrics();
  await page.evaluate(() => { document.documentElement.dataset.textSize = "extra-large"; });
  const large = await metrics();
  assert.ok(large.size > standard.size);
  assert.equal(large.textLines, 1);
  for (const rule of large.rules) {
    assert.ok(rule.width > 0);
    assert.equal(rule.height, 1);
  }
  assert.ok(Math.abs(large.rules[0].width - large.rules[1].width) <= 1);
  assert.equal(large.overflow, 0);
  assert.ok(large.edgeDifference <= 1);
}

for (const { label, width, locale, search, day, first, second, older } of [
  { label: "live across local midnight", width: 390, locale: "en-US", search: false, day: "2026-12-30",
    first: beforeMidnight, second: afterMidnight, older: "2026-12-31T05:57:00Z" },
  { label: "search across the repeated hour", width: 1280, locale: "en-GB", search: true, day: "2026-11-01",
    first: beforeClockChange, second: afterClockChange, older: "2026-11-01T06:57:00Z" },
]) {
  test(label, async () => {
    const firstRow = row(20, first);
    const held = [firstRow, ...Array.from({ length: 12 }, (_, index) => row(21 + index, search ? second : first))];
    const earlier = { messages: [row(19, older), firstRow], earlier: null };
    const history = params => ({ json: params.get("before") === "40"
      ? { messages: held, earlier: 20 } : earlier });
    await withRoom(async ({ page, emit }) => {
      const browser = await page.context().newCDPSession(page);
      await browser.send("Emulation.setTimezoneOverride", { timezoneId: zone });
      // Before the page loads again, so that each timer of the page belongs to this clock.
      await page.clock.setFixedTime(new Date(first));
      await page.reload();
      await page.waitForFunction(() => window.testStream);
      if (search) {
        await page.route(/\/api\/search\?/, route => route.fulfill({ json: {
          results: [{ chat: "desk", id: held[5].id, at: "40", role: "assistant", before: "", match: "short",
            after: "", timestamp: held[5].timestamp }], more: false, unread: [],
        } }));
        await emit(snapshotOf([row(40, afterClockChange)]));
        await waitForSeq(page, 40);
        await page.locator("#rail-search input").fill("short");
        await page.locator("#rail-search .search-result").click();
        await page.locator(".feed [data-found]").waitFor();
      } else {
        // The removed row is inside the snapshot: a row from before its first one stays in the list as an older message.
        const hidden = row(17, "2026-12-27T18:00:00Z", "working");
        const removed = row(18, "2026-12-28T18:00:00Z", "note");
        await emit(snapshotOf([hidden, removed, ...held], { earlier: 20 }));
        await waitForSeq(page, 18);
        await datesBefore(page, [["2026-12-28", 18], [day, 20]], locale);
        await emit(snapshotOf([hidden, ...held], { earlier: 20 }));
        await atSeq(page, 18).waitFor({ state: "detached" });
      }
      await lookLoaded(page);
      await datesBefore(page, [[day, 20]], locale);
      await checkLayout(page);

      await page.locator(".feed").evaluate(node => { node.scrollTop = 0; });
      const was = await top(atSeq(page, 20));
      await page.locator(".earlier").click();
      await waitForSeq(page, 19);
      await datesBefore(page, [[day, 19]], locale);
      assert.ok(Math.abs(await top(atSeq(page, 20)) - was) <= 1);

      if (!search) {
        await page.clock.setFixedTime(new Date(second));
        await emit(snapshotOf([...held, row(33, second)], { earlier: 20 }));
        await waitForSeq(page, 33);
        await datesBefore(page, [[day, 19], ["2026-12-31", 33]], locale);
        assert.ok(await atSeq(page, 33).locator(".face").isVisible());
        assert.ok(await atSeq(page, 33).locator(".by .name").isVisible());
      }
    }, { hash: "#s=desk", history, locale, viewport: { width, height: 844 }, touch: width === 390 });
  });
}
