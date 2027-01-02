// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// Edit and reload checks for photo messages in a room, kept in their own file so tests/test_room_image.js stays well
// under 600 working lines. This file needs the playwright module like the one it moved from. The shared helpers come
// from tests/test_room_image.js, and that file runs its own checks only when it is started itself.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { addImage, again, draft, field, fixture, large, own, record, small, until,
  withRoom } = require("./test_room_image.js");

// After a refused send, Edit checks the box: an empty box restores the caption and any photo together before removing
// the row; a box with text or a photo of its own stays untouched, and so does the row.
test("Edit keeps a photo and its caption together, and a box that holds either stays", async () => {
  const table = [
    { name: "photo post, box has a photo", photo: true, caption: "First caption", put: async page => {
      await addImage(page, large);
      await draft(page).locator("canvas").waitFor();
    }, blocked: true, text: "", preview: 1 },
    { name: "photo post, box has text", photo: true, caption: "First caption",
      put: async page => { await field(page).fill("Own text"); }, blocked: true, text: "Own text", preview: 0 },
    { name: "photo post, empty box", photo: true, caption: "First caption", put: async () => {},
      blocked: false, text: "First caption", preview: 1 },
    { name: "text post, empty box", photo: false, caption: "Just words", put: async () => {},
      blocked: false, text: "Just words", preview: 0 },
  ];
  for (const { name, photo, caption, put, blocked, text, preview } of table) {
    await withRoom(async ({ page, emit, count }) => {
      await emit(fixture);
      if (photo) await addImage(page, small);
      await field(page).fill(caption);
      await field(page).press("Enter");
      await until(() => count("send") === 1, "the send");
      await again(page).waitFor();
      await put(page);
      await again(page).click();
      const menu = page.getByRole("dialog", { name: "Not sent" });
      await menu.getByRole("menuitem", { name: "Edit" }).click();
      if (blocked) {
        await menu.getByText("Send or clear your draft first.").waitFor();
      } else {
        await menu.waitFor({ state: "detached" });
        await until(() => field(page).inputValue().then(value => value === text), "the caption");
        if (preview) await draft(page).getByRole("button", { name: "Remove the image" }).waitFor();
      }
      assert.equal(await field(page).inputValue(), text, name);
      assert.equal(await draft(page).locator("canvas").count(), preview, name);
      if (!preview && !blocked) assert.equal(await draft(page).count(), 0, name);
      assert.equal(await again(page).count(), blocked ? 1 : 0, name);
      assert.deepEqual([count("upload"), count("send")], [photo ? 1 : 0, 1], `${name}: Edit sends nothing`);
    }, { send: route => route.fulfill({ status: 409, json: { error: "other" } }) });
  }
});

// A reload loses the local picture. Whether the room can have the message is another question, and only a message whose
// request got no answer warns about it.
test("a reload keeps the text of a message with a photo, and warns only when the room may have it", async () => {
  const caption = "What is on this one?";
  const row = page => page.locator('.feed .message[data-role="operator"]').filter({ hasText: caption });
  const post = async (page, text) => { await field(page).fill(text); await field(page).press("Enter"); };
  const postPhoto = async page => { await addImage(page, small); await post(page, caption); };
  const silent = () => new Promise(() => {});
  const table = [
    { name: "a pending send", warns: true, send: silent, leave: async ({ page, count }) => {
      await postPhoto(page);
      await until(() => count("send") === 1, "the send");
    } },
    { name: "a new try that waits behind another post", warns: true,
      send: (route, count) => count <= 4 ? route.abort() : silent(), leave: async ({ page, count }) => {
        await postPhoto(page);
        await again(row(page)).waitFor({ timeout: 20000 });
        await post(page, "Another post");
        await until(() => count("send") === 5, "the other post");
        await again(row(page)).click();
        await page.getByRole("menuitem", { name: "Send again" }).click();
        await again(row(page)).waitFor({ state: "detached" });
      } },
    { name: "a queued post that never left", warns: false, send: silent, leave: async ({ page, count }) => {
      await post(page, "Another post");
      await until(() => count("send") === 1, "the other post");
      await postPhoto(page);
      await row(page).waitFor();
      assert.equal(count("upload"), 0, "the photo waits");
    } },
    { name: "a definite refusal", warns: false,
      send: route => route.fulfill({ status: 409, json: { error: "other" } }), leave: async ({ page }) => {
        await postPhoto(page);
        await again(row(page)).waitFor();
      } },
  ];
  for (const { name, warns, send, leave } of table) {
    await withRoom(async ({ page, emit, calls, count }) => {
      await emit(fixture);
      await leave({ page, count });
      const sends = count("send");
      // The second reload reads what the first one wrote.
      for (let reload = 0; reload < 2; reload++) {
        await page.reload();
        await until(() => page.evaluate(() => Boolean(window.testStream)), "the stream");
        await emit(fixture);
        await again(row(page)).waitFor();
      }
      const title = warns ? "Not sure it arrived" : "Not sent";
      assert.equal(await again(row(page)).textContent(), `${title}. Check options`, name);
      assert.equal(await row(page).locator(".receipt").getAttribute("data-word"), warns ? "Not sure" : "Not sent", name);
      await again(row(page)).click();
      const menu = page.getByRole("dialog", { name: title, exact: true });
      const reason = await menu.locator("#not-sent-reason").textContent();
      assert.match(reason, /picture/i, name);
      assert.equal(/look at the room/i.test(reason), warns, `${name}: ${reason}`);
      assert.equal(await menu.getByRole("menuitem", { name: "Send again" }).count(), 0, name);
      assert.equal(await field(page).inputValue(), "", name);
      assert.equal(count("send"), sends, `${name}: a reload sends nothing`);
      if (!warns) return;
      // The room took the first request after all.
      const { client_msg_id } = calls.find(([kind, body]) => kind === "send" && body.text === caption)[1];
      const seq = fixture.messages.at(-1).seq + 1;
      const late = own(seq, { text: caption, client_msg_id });
      await emit({ ...fixture, messages: [...fixture.messages, late], images: { ...fixture.images, [late.id]: record(seq) } });
      await again(row(page)).waitFor({ state: "detached" });
      assert.equal(await row(page).count(), 1, `${name}: one message`);
    }, { send });
  }
});
