// Run with playwright and Chromium: the checks on GitHub look for the first word. Set CHROMIUM_PATH to use a system browser.
// A phone on its side has the layout of a phone, in a room and in a one-on-one chat. A tablet and a low window with a mouse
// keep the wide page. A turn of the phone keeps the place of the reader and the draft. All messages are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { members, quiet, withRoom } = require("./room_menu_page.js");

const LONG = "A line that wraps on an upright phone and on a phone on its side. ".repeat(4);
const timestamp = 1797725000;
const messages = [...quiet.messages, ...Array.from({ length: 40 }, (_, index) => ({ id: String(416 + index).padStart(32, "0"),
  seq: 416 + index, kind: "message", role: "assistant", text: LONG, timestamp: timestamp + index, sender_id: members[0].id,
  mentions: [] }))];
const snapshot = { ...quiet, messages };
const events = [...Array.from({ length: 40 }, (_, index) => ({ id: `e${index}`, kind: "message", role: "assistant", text: LONG, timestamp })),
  { id: "own", kind: "message", role: "user", text: LONG, timestamp }, { id: "short", kind: "message", role: "assistant", text: "Done.", timestamp }];

async function openChat({ page, emit }) {
  await page.evaluate(() => { location.hash = "#s=demo"; });
  await page.waitForFunction(() => window.testStream.url.startsWith("/api/events"));
  await emit({ status: "Ready", send: true, generation: "test-generation", context: { model: "Example" }, events, pending: [] });
  await page.waitForFunction(count => document.querySelectorAll("#events .message").length === count, events.length);
}

const VIEWS = [
  ["an upright phone", 390, 844, true, true],
  ["a phone on its side", 844, 390, true, true],
  ["a low window with a mouse", 844, 390, false, false],
  ["a tablet", 1024, 768, true, false],
];

for (const [name, width, height, touch, phone] of VIEWS) {
  test(`${name}, ${width} x ${height}, has the ${phone ? "phone" : "wide"} layout`, async () => {
    await withRoom(async room => {
      const { page } = room;
      const shows = async (selector, expected) =>
        assert.equal(await page.locator(selector).first().isVisible(), expected, selector);
      await shows(".rail", !phone);
      await shows(".room-side", !phone);
      await page.locator("#open-menu").click();
      await page.locator("#open-details").waitFor();
      assert.equal(await page.getByRole("menuitem", { name: "Members", exact: true }).count(), phone ? 1 : 0);
      await page.keyboard.press("Escape");

      await page.route("**/api/usage", route => route.fulfill({ json: { families: {
        claude: { read_at: timestamp, meters: [{ label: "All models", window: "week", used: 42 }] },
      } } }));
      await page.evaluate(async () => (await import("/usage/ring.js")).loadUsage());
      await openChat(room);
      await shows(".rail", !phone);
      await shows("#composer-context", !phone);
      const incoming = page.locator('#events .message[data-role="agent"] > .body').first();
      const bordered = await incoming.evaluate(node => {
        const root = document.documentElement;
        const { look } = root.dataset;
        delete root.dataset.look;
        const bordered = getComputedStyle(node).borderTopWidth !== "0px";
        root.dataset.look = look;
        return bordered;
      });
      assert.equal(bordered, phone, "the incoming message has a bubble in the base style");
      // On a phone the own message is a whole bubble, and a short answer has its time in its line.
      const share = await page.locator('.message[data-role="operator"]').last().evaluate(node =>
        node.querySelector(".body").getBoundingClientRect().width / node.getBoundingClientRect().width);
      assert.ok(phone ? share > .99 : share < .8, `the own message takes ${share} of the line`);
      await page.waitForFunction(() => [...document.querySelectorAll("#events .stamp")].at(-1)?.dataset.place === "line");
      assert.equal(await page.locator("#events .stamp").last().isVisible(), phone, "the time of the short answer");
      const ring = page.locator(".usage-ring");
      await ring.waitFor({ state: "attached" });
      assert.equal(await ring.isVisible(), true);
      await ring.click();
      const sheet = await page.locator(".usage-sheet[open]").boundingBox();
      assert.ok(sheet.y >= 0 && sheet.y + sheet.height <= height + 1, JSON.stringify(sheet));
      if (phone) {
        assert.ok(Math.abs(sheet.width - width) <= 1 && Math.abs(sheet.y + sheet.height - height) <= 1,
          JSON.stringify(sheet));
      } else {
        assert.ok(sheet.width < width && sheet.y + sheet.height <= (await ring.boundingBox()).y,
          JSON.stringify(sheet));
      }
      await page.keyboard.press("Escape");
      const box = await page.locator("#composer").boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width && box.y + box.height <= height, JSON.stringify(box));
    }, { snapshot, viewport: { width, height }, touch });
  });
}

for (const [name, width, height, touch, phone] of VIEWS) {
  test(`${name}, ${width} x ${height}, renames and deletes a room ${phone ? "in the head and in a sheet" : "in a window"}`, async () => {
    await withRoom(async ({ page, emit }) => {
      const renamed = [];
      await page.route("**/api/rooms", route => route.fulfill({ json: { sessions: [], takes_agents: true,
        rooms: [{ id: "desk", label: "Desk", revision: 1, agents: [] }] } }));
      await page.route("**/api/rooms/rename", route => {
        renamed.push(route.request().postDataJSON().label);
        return route.fulfill({ json: {} });
      });
      // The page reads the list of the rooms when it starts.
      await page.reload();
      await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
      await emit(snapshot);
      const choose = async entry => {
        await page.locator("#open-menu").click();
        await page.getByRole("menuitem", { name: entry, exact: true }).click();
      };

      await choose("Delete room");
      const sheet = await page.locator("dialog.rooms-dialog[open]").boundingBox();
      if (phone) {
        assert.ok(Math.abs(sheet.x) <= 1 && Math.abs(sheet.width - width) <= 1 && Math.abs(sheet.y + sheet.height - height) <= 1,
          JSON.stringify(sheet));
      } else assert.ok(sheet.x > 1 && sheet.width < width - 2, JSON.stringify(sheet));
      await page.keyboard.press("Escape");
      await page.locator("dialog.rooms-dialog").waitFor({ state: "detached" });

      await choose("Rename");
      const field = page.getByRole("textbox", { name: "Name of the room" });
      const save = page.getByRole("button", { name: "Save", exact: true });
      await field.fill("Orchard");
      assert.equal(await page.locator(".room-rename-window").evaluate(node => node.matches(":modal")), !phone);
      assert.equal(await page.locator("#room-title").isVisible(), !phone, "the field takes the place of the name");
      // The keyboard of a phone on its side leaves a low page.
      const low = phone && width > height ? 200 : height;
      if (low !== height) await page.setViewportSize({ width, height: low });
      await page.waitForFunction(value => innerHeight === value, low);
      for (const part of [field, save]) {
        const box = await part.boundingBox();
        assert.ok(box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= low, JSON.stringify(box));
      }
      assert.equal(await field.inputValue(), "Orchard");
      await save.click();
      await field.waitFor({ state: "detached" });
      assert.deepEqual(renamed, ["Orchard"]);
    }, { snapshot, viewport: { width, height }, touch });
  });
}

for (const [view, scroller, field] of [["room", ".feed", ".room .composer textarea"], ["chat", ".history", "#message"]]) {
  test(`a turn of the phone keeps the place of the reader and the draft in a ${view}`, async () => {
    await withRoom(async room => {
      const { page } = room;
      if (view === "chat") await openChat(room);
      await page.locator(field).fill("A draft");
      const settle = () => page.evaluate(async () => {
        for (let frame = 0; frame < 3; frame++) await new Promise(done => requestAnimationFrame(done));
      });
      const list = page.locator(scroller);
      await list.evaluate(node => { node.scrollTop = 1500; });
      await settle();
      const row = await list.evaluate(node => [...node.querySelectorAll(".message")]
        .findIndex(item => item.getBoundingClientRect().bottom > node.getBoundingClientRect().top));
      assert.ok(row > 0, "the reader is away from the start");
      for (const viewport of [{ width: 844, height: 390 }, { width: 390, height: 844 }]) {
        await page.setViewportSize(viewport);
        await settle();
        const [kept, area] = [await list.locator(".message").nth(row).boundingBox(), await list.boundingBox()];
        assert.ok(kept.y + kept.height > area.y && kept.y < area.y + area.height, JSON.stringify([viewport, kept, area]));
        assert.equal(await page.locator(field).inputValue(), "A draft");
        assert.equal(await page.locator(".rail").isVisible(), false);
      }
    }, { snapshot, viewport: { width: 390, height: 844 }, touch: true });
  });
}
