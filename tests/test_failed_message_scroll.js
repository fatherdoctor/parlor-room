// Runs with playwright and Chromium (set CHROMIUM_PATH for a system browser) and is skipped without them.
// A text and a picture that failed stand where they were sent, and the redraw moves nothing for a reader who scrolled up.
// The page and its server come from tests/test_chat_files.js; every message is invented.
const assert = require("node:assert/strict");
const { choose, event, field, hexId, png, press, snapshot, test, until, withChat } = require("./test_chat_files.js");

const again = page => page.locator(".receipt .again");

for (const [at, size] of [
  ["390 px, touch", { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true }],
  ["1280 px", { viewport: { width: 1280, height: 720 } }],
]) {
  test(`a text and a picture that failed keep their place, and the reader's place, selection and pictures stay: ${at}`, async () => {
    const held = [];
    await withChat(async ({ page, emit, ready }) => {
      const old = [...Array.from({ length: 30 }, (_, index) => event(`m${index}`, "assistant", `Reply ${index}`)),
        event("p1", "user", "Shown before", { pictures: [{ id: hexId(9), width: 80, height: 60, removed: false }] })];
      const later = ["n1", "n2", "n3"].map(id => event(id, "assistant", "A long answer.\n\n".repeat(40)));
      const order = () => page.locator("#events .message").evaluateAll(nodes => nodes.slice(-6).map(node =>
        node.dataset.messageId.startsWith("sent-") ? node.querySelector(".copy").textContent : node.dataset.messageId));
      const wanted = ["p1", "Only words", "Look at this", "n1", "n2", "n3"];
      await emit(snapshot({ events: old }));
      const picture = page.locator('[data-message-id="p1"] img');
      await until(() => picture.evaluate(node => node.naturalWidth > 0), "the picture");
      await picture.evaluate(node => { window.loadedPicture = node; });

      await field(page).fill("Only words");
      await press(page);
      await until(() => held.length === 1, "the text");
      await held.shift().fulfill({ status: 409, json: { error: "refused" } });
      await again(page).waitFor();
      assert.ok(await page.locator("#history").evaluate(node => node.scrollHeight - node.scrollTop - node.clientHeight) < 4,
        "the end stays in view");

      await choose(page, { name: "dot.png", mimeType: "image/png", buffer: png });
      await page.locator(".composer-pictures li canvas").waitFor();
      await field(page).fill("Look at this");
      await press(page);
      await until(() => held.length === 1, "the message with a picture");
      await emit(snapshot({ events: [...old, ...later] }));
      const reading = page.locator('[data-message-id="n2"]');
      await reading.evaluate(node => {
        node.scrollIntoView();
        const words = node.querySelector(".copy p").firstChild;
        window.getSelection().setBaseAndExtent(words, 0, words, 6);
      });
      const { y } = await reading.boundingBox();
      await held.shift().fulfill({ json: { ok: true, state: "unsent" } });
      await until(async () => await again(page).count() === 2, "the second failure");
      assert.deepEqual(await order(), wanted);
      assert.ok(Math.abs((await reading.boundingBox()).y - y) <= 1, "the text in sight does not move"); // a pixel of rounding
      assert.equal(await page.evaluate(() => window.getSelection().toString()), "A long", "the selection stays");
      assert.equal(await picture.evaluate(node => node === window.loadedPicture), true, "the picture is not loaded again");

      await page.reload();
      await ready("rivet");
      await emit(snapshot({ events: [...old, ...later] }));
      await until(async () => await again(page).count() === 2, "both after a reload");
      assert.deepEqual(await order(), wanted);
    }, { size, send: route => { held.push(route); } });
  });
}
