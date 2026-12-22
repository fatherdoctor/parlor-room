// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The menu of a face, and adding an agent again. The test plays the four routes, and no request leaves it.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const chat = { id: "demo", label: "Demo chat", provider: "claude", kind: "session" };
const [reviewer, planner] = fixture.members;
const members = [{ ...reviewer, running: true, session: "demo" }, { ...planner, running: false, muted: false, session: null }];
const quiet = { ...fixture, turn: null, mute: { members: [] }, removed: [], offers: ["nudge", "mute", "remove", "add"], members };

async function withRoom(run, { snapshot = quiet, answer = () => ({ json: { ok: true } }), viewport = { width: 1280, height: 720 } } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          this.url = url;
          window.testStream = this;
        }

        close() {}
      };
    });
    const acts = [];
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") {
        return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk, chat] } });
      }
      if (/^\/api\/room\/(nudge|mute|remove|add)$/.test(pathname)) {
        const act = [pathname.slice(10), route.request().postDataJSON()];
        acts.push(act);
        return route.fulfill(answer(...act));
      }
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=desk`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = data => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), data);
    await emit(snapshot);
    await page.locator('.feed [data-seq="415"]').waitFor({ state: "attached" });
    const menu = page.locator("dialog.member-menu[open]");
    await run({
      page, emit, acts, menu, items: () => menu.locator("[role=menuitem]").allTextContents(),
      choose: name => menu.getByRole("menuitem", { name, exact: true }).click(),
      says: words => menu.locator("[role=status]", { hasText: words }).waitFor(),
      focused: () => page.evaluate(() => document.activeElement.textContent || document.activeElement.getAttribute("aria-label")),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

test("a face in the head, in the list and at a message opens the same menu; the person has none", async () => {
  await withRoom(async ({ page, menu, items }) => {
    const all = ["Open session", "Nudge", "Mute", "Remove from room"];
    for (const face of [".face-row button", ".room-side .member button.name", '.message[data-seq="414"] .face',
      '.message[data-seq="414"] button.name']) {
      await page.locator(face).first().click();
      await menu.waitFor();
      assert.deepEqual(await items(), all, face);
      assert.match(await menu.locator(".member").innerText(), /Reviewer\s*, busy\s+@claude-a · Claude agent/);
      await page.keyboard.press("Escape");
      await menu.waitFor({ state: "detached" });
    }
    await page.locator(".face-row button").nth(1).click();
    assert.deepEqual(await items(), all.slice(1), "no chat of its own in the list");
    await page.keyboard.press("Escape");
    for (const person of ['.room-side .member[data-role="operator"] .face', '.message[data-role="operator"] .face']) {
      await page.locator(person).click();
      assert.equal(await menu.count(), 0, person);
    }
  });
});

test("an entry stands in the menu only when the server offers it; with none the menu says who the member is", async () => {
  await withRoom(async ({ page, emit, menu, items }) => {
    const { offers: _, ...without } = quiet;
    const removed = [{ id: "agy-c", handle: "agy-c", label: "Critic", provider: "gemini" }];
    const cases = [[["mute"], ["Mute"]], [["nudge", "remove", "later"], ["Nudge", "Remove from room"]], [[], []], [undefined, []]];
    for (const [offers, expected] of cases) {
      await emit({ ...without, removed, ...offers && { offers } });
      await page.locator(".face-row button").nth(1).click();
      await menu.waitFor();
      assert.deepEqual(await items(), expected);
      assert.match(await menu.innerText(), /^Planner\s+@planner-b · Codex agent\s*$/m);
      assert.equal(await menu.locator("[role=menu]").count(), expected.length ? 1 : 0);
      await page.keyboard.press("Escape");
      await menu.waitFor({ state: "detached" });
      assert.equal(await page.locator(".face-row button").nth(1).evaluate(node => node === document.activeElement), true);
      await page.locator("#open-menu").click();
      assert.equal(await page.getByRole("menuitem", { name: "Add an agent" }).count(), 0);
      await page.keyboard.press("Escape");
    }
    await page.locator(".face-row button").first().click();
    assert.deepEqual(await items(), ["Open session"], "it needs only the chat");
  });
});

test("the menu works by keyboard, and Escape gives the focus back to the face", async () => {
  await withRoom(async ({ page, menu, focused }) => {
    const face = page.getByRole("button", { name: "Reviewer, busy" }).first();
    await face.focus();
    await page.keyboard.press("Enter");
    await menu.waitFor();
    assert.equal(await focused(), "Open session");
    await page.keyboard.press("ArrowDown");
    assert.equal(await focused(), "Nudge");
    await page.keyboard.press("ArrowUp");
    await page.keyboard.press("ArrowUp");
    assert.equal(await focused(), "Remove from room");
    await page.keyboard.press("Escape");
    await menu.waitFor({ state: "detached" });
    assert.equal(await face.evaluate(node => node === document.activeElement), true);
    await face.click();
    await page.mouse.click(5, 700);
    await menu.waitFor({ state: "detached" });
  });
});

test("Open session shows the agent's own chat", async () => {
  await withRoom(async ({ page, choose }) => {
    await page.locator(".face-row button").first().click();
    await choose("Open session");
    await page.waitForFunction(() => window.testStream.url.startsWith("/api/events"));
    assert.equal(new URL(page.url()).hash, "#s=demo");
    assert.equal(await page.locator(".room, .member-menu").count(), 0);
  });
});

test("a nudge has its answer as one line in the menu", async () => {
  const answers = [{ json: { state: "sent" } }, { json: { state: "busy" } }, { json: { state: "nothing" } },
    { json: { state: "later" } }, { status: 409, json: { error: "muted" } }, { status: 404, json: { error: "not_found" } },
    { status: 503, json: { error: "policy_unavailable" } }];
  const words = ["Nudged.", "Busy. It gets the message when it is done.", "It has read everything.",
    "Nudged a moment ago. Try again soon.", "Muted: it gets no nudge.", "Not available yet.", "This did not work. Try again."];
  let next = 0;
  await withRoom(async ({ page, menu, choose, acts }) => {
    await page.locator(".face-row button").nth(1).click();
    for (const line of words) {
      await choose("Nudge");
      await page.waitForFunction(text => document.querySelector(".menu-note").textContent === text, line);
    }
    assert.deepEqual(acts[0], ["nudge", { room: "desk", member: "planner-b" }]);
    assert.equal(acts.length, words.length);
    assert.equal(await menu.count(), 1);
  }, { answer: () => answers[next++] });
});

test("Mute makes the face gray, with the word, and Unmute takes it back", async () => {
  await withRoom(async ({ page, emit, acts, items, choose, says }) => {
    await page.locator(".face-row button").nth(1).click();
    await choose("Mute");
    await says("Muted.");
    await emit({ ...quiet, mute: { members: ["planner-b"] } });
    await page.locator('.face-row button[aria-label="Planner, muted"] .face[data-away="true"]').waitFor();
    assert.deepEqual(await items(), ["Nudge", "Unmute", "Remove from room"]);
    await choose("Unmute");
    await says("Unmuted.");
    assert.deepEqual(acts, [true, false].map(muted => ["mute", { room: "desk", member: "planner-b", muted }]));
  });
});

test("Remove asks once, and only the second press removes", async () => {
  await withRoom(async ({ page, menu, acts, choose, focused }) => {
    await page.locator(".face-row button").nth(1).click();
    await choose("Remove from room");
    await menu.getByText("Remove Planner from this room? Its session goes on.").waitFor();
    assert.equal(await focused(), "Cancel");
    await menu.getByRole("button", { name: "Cancel" }).click();
    assert.equal(acts.length, 0);
    await choose("Remove from room");
    await menu.getByRole("button", { name: "Remove" }).click();
    await menu.waitFor({ state: "detached" });
    assert.deepEqual(acts, [["remove", { room: "desk", member: "planner-b" }]]);
  });
});

for (const width of [360, 1280]) {
  test(`at ${width} px a double click on Remove from room asks, and removes nobody`, async () => {
    await withRoom(async ({ page, menu, acts }) => {
      const open = async () => {
        if (width === 360) await page.locator(".open-members").click();
        await page.locator(width === 360 ? ".room-dialog .member button.name" : ".face-row button").last().click();
      };
      await open();
      const { x, y, width: wide, height } = await menu.getByRole("menuitem", { name: "Remove from room" }).boundingBox();
      for (const part of [.1, .4, .6, .9]) {
        const at = [x + wide * part, y + height / 2];
        // As a double click of a mouse, and as two presses that the browser counts apart.
        for (const again of [() => page.mouse.dblclick(...at), async () => {
          await page.mouse.click(...at);
          await page.waitForTimeout(600);
          await page.mouse.click(...at);
        }]) {
          await again();
          await page.waitForTimeout(50);
          assert.deepEqual(acts, [], `${part} of the row`);
          if (await menu.count()) await page.keyboard.press("Escape");
          await menu.waitFor({ state: "detached" });
          if (width === 360) await page.keyboard.press("Escape");
          await open();
        }
      }
    }, { viewport: { width, height: 740 } });
  });
}

test("the menu of a member that leaves closes for good, and the focus goes to the faces in the head", async () => {
  await withRoom(async ({ page, emit, menu, choose, acts }) => {
    const onFace = () => page.waitForFunction(() => document.activeElement.closest(".face-row")
      && document.activeElement.getAttribute("aria-label").startsWith("Reviewer"));
    const alone = { ...quiet, members: members.slice(0, 1) };
    for (const face of [page.locator(".face-row button").nth(1), page.locator(".room-side .member button.name").nth(1)]) {
      await face.click();
      await menu.waitFor();
      await emit(alone);
      await menu.waitFor({ state: "detached" });
      await onFace();
      await emit(quiet);
      await page.locator(".face-row button").nth(1).waitFor();
      assert.equal(await menu.count(), 0, "it does not open by itself");
    }
    // The same after its own Remove.
    await page.locator(".face-row button").nth(1).click();
    await choose("Remove from room");
    await menu.getByRole("button", { name: "Remove" }).click();
    await menu.waitFor({ state: "detached" });
    await emit(alone);
    await onFace();
    assert.equal(acts.length, 1);
  });
});

test("Add an agent stands in the menu of the room only while somebody was removed", async () => {
  await withRoom(async ({ page, emit, acts }) => {
    const entry = page.getByRole("menuitem", { name: "Add an agent" });
    await page.locator("#open-menu").click();
    assert.equal(await entry.count(), 0);
    await page.keyboard.press("Escape");
    await emit({ ...quiet, removed: [{ id: "agy-c", handle: "agy-c", label: "Critic", provider: "gemini" }] });
    await page.locator("#open-menu").click();
    await entry.click();
    const dialog = page.locator("dialog.room-dialog[open]");
    await dialog.getByText("@agy-c · Gemini agent").waitFor();
    await dialog.getByRole("button", { name: "Add Critic" }).dblclick();
    await dialog.getByText("Critic is in the room again.").waitFor();
    assert.deepEqual(acts, [["add", { room: "desk", member: "agy-c" }]]);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    assert.equal(await page.evaluate(() => document.activeElement.id), "open-menu");
  });
});

test("on a phone the menu stays on the page, and each row is a full target", async () => {
  await withRoom(async ({ page, menu }) => {
    await page.locator(".open-members").click();
    await page.locator(".room-dialog .member button.name").last().click();
    await menu.waitFor();
    const box = await menu.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= 320 && box.y >= 0 && box.y + box.height <= 568, JSON.stringify(box));
    for (const row of await menu.locator("[role=menuitem]").all()) assert.ok((await row.boundingBox()).height >= 44);
  }, { viewport: { width: 320, height: 568 } });
});
