// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The menu of a face, and adding an agent again on an older server (tests/test_rooms_page.js has the rest). The test plays the four routes, and no request leaves it. At the end: the
// faces in the head after a touch, and the edges of a one-to-one chat and the drawer on a phone.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const chat = { id: "demo", label: "Demo chat", provider: "claude", kind: "session", send: true, approvals: false };
const [reviewer, planner] = fixture.members;
const members = [{ ...reviewer, running: true, session: "demo" }, { ...planner, running: false, muted: false, session: null }];
const quiet = { ...fixture, turn: null, mute: { members: [] }, removed: [], offers: ["nudge", "mute", "remove", "add"], members };

async function withRoom(run, { snapshot = quiet, answer = () => ({ json: { ok: true } }), viewport = { width: 1280, height: 720 },
  touch = false, colorScheme = "light" } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport, isMobile: touch, hasTouch: touch, colorScheme });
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

test("a face in the head, in the list and at a message opens the same menu; the person's own opens the dialog for the name and icon", async () => {
  await withRoom(async ({ page, menu, items }) => {
    const all = ["Open chat", "Nudge", "Mute", "Remove from room"];
    for (const face of ['.room-side .member[data-color]:not([data-role]) button.name', '.message[data-seq="414"] .face',
      '.message[data-seq="414"] button.name']) {
      await page.locator(face).first().click();
      await menu.waitFor();
      assert.deepEqual(await items(), all, face);
      assert.match(await menu.locator(".member").innerText(), /Reviewer\s*, busy\s+Demo chat\s+@claude-a · Agent/);
      await page.keyboard.press("Escape");
      await menu.waitFor({ state: "detached" });
    }
    await page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1).click();
    assert.deepEqual(await items(), all.slice(1), "no chat of its own in the list");
    await page.keyboard.press("Escape");
    // The person's first message in a group shows their face on both layouts.
    const own = '.message[data-role="operator"] .face';
    assert.equal(await page.locator(own).isVisible(), true);
    for (const [width, person] of [[1280, '.room-side .member[data-role="operator"] button.name'], [390, own]]) {
      await page.setViewportSize({ width, height: 720 });
      await page.locator(person).click();
      await page.getByRole("heading", { name: "Your name and icon" }).waitFor();
      assert.equal(await menu.count(), 0, person);
      await page.keyboard.press("Escape");
      await page.locator("dialog[open]").waitFor({ state: "detached" });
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
      await page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1).click();
      await menu.waitFor();
      assert.deepEqual(await items(), expected);
      assert.match(await menu.innerText(), /^Planner\s+@planner-b · Agent\s*$/m);
      assert.equal(await menu.locator("[role=menu]").count(), expected.length ? 1 : 0);
      await page.keyboard.press("Escape");
      await menu.waitFor({ state: "detached" });
      assert.equal(await page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1).evaluate(node => node === document.activeElement), true);
    }
    await page.locator('.room-side .member[data-color]:not([data-role]) button.name').first().click();
    assert.deepEqual(await items(), ["Open chat"], "it needs only the chat");
  });
});

for (const width of [360, 1280]) {
  test(`at ${width} px a member of the other site differs from its local twin in the list, the faces, the picker and the menu`, async () => {
    const local = { ...members[1], id: "rivet", handle: "rivet", handles: ["rivet"], label: "Rivet", list_name: "Rivet",
      profile: { name: "Rivet", look: "teal", face: null } };
    const outside = { ...local, id: "out.3b7a0e94d1c5", site: "outside" };
    const exchange = { partner: { site: "5c0e8a7b6d4f3e21", slug: "north", label: "North desk" } };
    const phone = width < 800;
    await withRoom(async ({ page, menu, items }) => {
      const marked = /External.*North desk/;
      if (phone) {
        const faces = page.locator(".face-row button");
        for (const name of ["title", "aria-label"]) {
          assert.doesNotMatch(await faces.nth(0).getAttribute(name), marked);
          assert.match(await faces.nth(1).getAttribute(name), marked);
        }
        await page.locator("#open-menu").tap();
        await page.getByRole("menuitem", { name: "Members" }).tap();
      }
      const rows = page.locator(`${phone ? ".room-dialog" : ".room-side"} .member:not([data-role])`);
      await rows.nth(1).waitFor();
      assert.doesNotMatch(await rows.nth(0).innerText(), marked);
      assert.equal(await rows.nth(0).locator(".site-mark").count(), 0);
      assert.match(await rows.nth(1).locator(".site-mark").getAttribute("aria-label"), marked);
      assert.ok(await rows.nth(1).evaluate(node => node.scrollWidth <= node.clientWidth), "the mark fits in the row");

      for (const [index, expected] of [[0, ["Nudge", "Mute", "Name and icon", "Remove from room"]], [1, []]]) {
        await rows.nth(index).locator("button.name").click();
        await menu.waitFor();
        assert.deepEqual(await items(), expected);
        const words = await menu.locator(".site-mark").evaluateAll(nodes => nodes.map(node => node.getAttribute("aria-label")));
        assert.deepEqual(words.map(word => marked.test(word)), index === 1 ? [true] : []);
        assert.equal(await menu.locator("[role=menu]").count(), index === 1 ? 0 : 1, "no empty list");
        await page.keyboard.press("Escape");
        await menu.waitFor({ state: "detached" });
      }
      if (phone) await page.keyboard.press("Escape");

      await page.locator(".room .composer textarea").focus();
      await page.keyboard.type("@rive");
      const choice = page.locator(".picker [role=option]");
      await choice.first().waitFor();
      assert.equal(await choice.count(), 1);
      assert.doesNotMatch(await choice.innerText(), marked);
      assert.equal(await choice.locator(".site-mark").count(), 0);
      await page.keyboard.press("Enter");
      await page.waitForFunction(() => document.querySelector(".room .composer textarea").value === "@rivet ");
    }, { snapshot: { ...quiet, room: { ...quiet.room, kind: "shared" }, exchange, members: [local, outside] },
      viewport: { width, height: 740 }, touch: phone });
  });
}

// What the globe of one place shows: its words, its place after the name and in the row, its size beside the letters, and
// its contrast on the ground that lies under it.
const globeOf = mark => mark.evaluate(node => {
  const luminance = color => {
    const context = document.createElement("canvas").getContext("2d");
    context.fillStyle = color;
    context.fillRect(0, 0, 1, 1);
    const [red, green, blue] = [...context.getImageData(0, 0, 1, 1).data].map(value => value / 255)
      .map(part => part <= .04045 ? part / 12.92 : ((part + .055) / 1.055) ** 2.4);
    return .2126 * red + .7152 * green + .0722 * blue;
  };
  let ground = node;
  while (/^(transparent|rgba\(.*, 0\))$/.test(getComputedStyle(ground).backgroundColor)) ground = ground.parentElement;
  const [low, high] = [getComputedStyle(node).color, getComputedStyle(ground).backgroundColor].map(luminance).sort((a, b) => a - b);
  const box = node.getBoundingClientRect(), row = node.closest(".body, .member").getBoundingClientRect();
  const name = node.parentElement.querySelector("bdi").getBoundingClientRect();
  return { role: node.getAttribute("role"), words: [node.title, node.getAttribute("aria-label")],
    contrast: (high + .05) / (low + .05), gap: box.left - name.right,
    size: box.height / parseFloat(getComputedStyle(node).fontSize),
    inside: box.width > 0 && box.left >= row.left && box.right <= row.right && box.right <= innerWidth };
});

for (const width of [360, 390, 1400]) {
  for (const colorScheme of ["light", "dark"]) {
    test(`at ${width} px, ${colorScheme}, the globe marks only a member of the other site, in a message, the list and the menu`, async () => {
      const phone = width < 800, words = "External, North desk";
      const named = (id, name, site, extra = {}) => ({ ...members[1], id, site, provider: "claude", handle: "rivet", handles: ["rivet"], label: name, list_name: name, profile: { name, look: "teal", face: "fox" }, ...extra });
      const human = { role: "operator", handle: null, handles: [], provider: null };
      const people = [named("rivet", "Rivet", "local"), named("out.3b7a0e94d1c5", "Rivet", "outside"), named("out.5d2e9a41c07b", "m".repeat(100), "outside", { provider: "codex" }),
        named("kite", "Kite \u{1f310}", "local"), named("moss", "Moss", "local", human), named("out.9a4c2e18b7d0", "Scout", "outside", human)];
      const messages = [...quiet.messages, ...people.map(({ id, role }, index) => ({ id: String(416 + index).padStart(32, "0"), seq: 416 + index,
        kind: "message", role: role === "operator" ? "user" : "assistant", text: "Done.", timestamp: 1797725000 + index, sender_id: id, mentions: [] }))];
      const partner = { site: "5c0e8a7b6d4f3e21", slug: "north", label: "North desk" };
      const snapshot = { ...quiet, room: { ...quiet.room, kind: "shared" }, exchange: { partner }, members: people, messages };
      await withRoom(async ({ page, emit, menu, items }) => {
        assert.equal(await page.evaluate(() => document.documentElement.dataset.scheme), colorScheme);
        const check = async (scope, { site }, where) => {
          const outside = site === "outside", mark = scope.locator(".site-mark");
          assert.equal(await mark.count(), outside ? 1 : 0, where);
          assert.doesNotMatch(await scope.innerText(), /External|Claude agent|Codex agent/, `${where}: no old wording`);
          if (!outside) return;
          const globe = await globeOf(mark);
          assert.deepEqual([globe.role, ...globe.words], ["img", words, words], where);
          assert.ok(globe.inside && globe.gap >= 0 && globe.gap < 10 && globe.size > .6 && globe.size < 1.1 && globe.contrast >= 3, `${where}: ${JSON.stringify(globe)}`);
        };
        const still = selector => page.locator(selector).evaluate(node => node.scrollWidth <= node.clientWidth).then(ok => assert.ok(ok, `${selector} does not scroll sideways`));
        const second = async (place, small, labels, line, where) => assert.deepEqual([await place.locator(small).count(), await place.locator(".site-label").count(),
          await place.locator(`${small} bdi.site-label`).allTextContents(), await place.locator(small).textContent()], [1, labels.length, labels, line], where);

        for (const [index, person] of people.entries()) await check(page.locator(`.message[data-seq="${416 + index}"]`), person, `message ${index}`);
        await still(".room > .feed");
        const message = page.locator('.message[data-seq="417"]');
        const facts = ["North desk", "Information only", "Origin verified", "Agent"].map(fact => message.getByText(fact, { exact: true }));
        for (const fact of facts) assert.equal(await fact.isVisible(), false);
        await message.getByText("Rivet", { exact: true }).click();
        for (const fact of facts) assert.equal(await fact.isVisible(), true);
        assert.doesNotMatch(await message.innerText(), /Claude agent|Codex agent/);

        if (phone) {
          await page.locator("#open-menu").tap();
          await page.getByRole("menuitem", { name: "Members" }).tap();
        }
        const list = phone ? ".room-dialog" : ".room-side", rows = page.locator(`${list} .member:not([data-role])`);
        await rows.nth(people.length - 1).waitFor();
        await still(list);
        assert.equal(await page.locator(list).getByRole("button", { name: words }).count(), 3, "a screen reader hears it with the name");
        for (const [index, person] of people.entries()) {
          const outside = person.site === "outside", labels = outside ? ["North desk"] : [], row = rows.nth(index);
          const line = `${person.role === "operator" ? "Person" : "Agent"}${outside ? " · North desk" : ""}`;
          await check(row, person, `list ${index}`);
          await second(row, "small", labels, line, `list ${index}`);
          await row.locator("button.name").click();
          await menu.waitFor();
          await check(menu.locator(".member"), person, `menu ${index}`);
          await second(menu, ".member > small", labels, `${person.handle ? `@${person.handle} · ` : ""}${line}`, `menu ${index}`);
          await still("dialog.member-menu[open]");
          if (labels.length) assert.deepEqual(await items(), [], "no local action");
          await page.keyboard.press("Escape");
          await menu.waitFor({ state: "detached" });
        }
        const long = `North desk ${"n".repeat(80)}`;
        await emit({ ...snapshot, automation: { ...quiet.automation, asleep: [people[1].id, people[2].id] }, exchange: { partner: { ...partner, label: long } },
          members: people.map((member, index) => index === 1 ? { ...member, list_name: "Rivet desk" } : member) });
        await rows.nth(1).locator("small bdi.site-label", { hasText: "nnnn" }).waitFor();
        assert.deepEqual([await rows.nth(1).locator("small").textContent(), await rows.nth(2).locator("small").textContent()],
          ["Rivet desk", "Agent"].map(head => `${head} · asleep: its owner has to turn its wake on · ${long}`));
        await still(list);
      }, { snapshot, viewport: { width, height: 800 }, touch: phone, colorScheme });
    });
  }
}

test("the menu works by keyboard, and Escape gives the focus back to the face", async () => {
  await withRoom(async ({ page, menu, focused }) => {
    const face = page.locator(".room-side").getByRole("button", { name: /^Reviewer ?, busy$/ });
    await face.focus();
    await page.keyboard.press("Enter");
    await menu.waitFor();
    assert.equal(await focused(), "Open chat");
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

for (const [width, height] of [[390, 844], [1280, 800]]) {
  test(`at ${width} px the menu of a face at a message stays on top while new messages come`, async () => {
    await withRoom(async ({ page, emit, menu, items }) => {
      const face = page.locator('.message[data-seq="414"] button.name');
      await face.click();
      await menu.waitFor();
      const added = [416, 417].map(seq => ({ id: String(seq).padStart(32, "0"), seq, kind: "message", role: "assistant",
        text: `Line ${seq}`, timestamp: 1797725000 + seq, sender_id: planner.id, mentions: [] }));
      await emit({ ...quiet, messages: [...quiet.messages, ...added] });
      await page.locator('.feed [data-seq="417"]').waitFor({ state: "attached" });
      assert.equal(await menu.evaluate(node => node.matches(":modal")), true, "still modal");
      for (const name of await items()) await menu.getByRole("menuitem", { name, exact: true }).click({ trial: true, timeout: 3000 });
      await page.keyboard.press("Escape");
      await menu.waitFor({ state: "detached" });
      assert.equal(await face.evaluate(node => node === document.activeElement), true);
    }, { viewport: { width, height } });
  });
}

test("wide member menu anchors to its opener and the question is centered", async () => {
  await withRoom(async ({ page, menu, acts }) => {
    const face = page.locator('.room-side .member[data-color]:not([data-role]) button.name').first();
    await face.click();
    const anchor = await face.boundingBox(), panel = await menu.boundingBox();
    assert.ok(Math.abs(panel.x - Math.max(8, Math.min(anchor.x, 1280 - panel.width - 8))) <= 1);
    assert.ok(Math.abs(panel.y - anchor.y - anchor.height - 8) <= 1 || panel.y + panel.height <= anchor.y);
    await menu.getByRole("menuitem", { name: "Remove from room" }).click();
    const question = await menu.boundingBox();
    assert.ok(Math.abs(question.x + question.width / 2 - 640) < 2);
    assert.ok(Math.abs(question.y + question.height / 2 - 360) < 2);
    assert.deepEqual(await menu.locator(".actions button").allTextContents(), ["Cancel", "Remove"]);
    assert.equal(await menu.getByRole("button", { name: "Cancel" }).evaluate(node => node === document.activeElement), true);
    await page.mouse.click(question.x + 12, question.y + 12);
    assert.equal(await menu.isVisible(), true, "clicking inside the window leaves the question open");
    await page.keyboard.press("Escape");
    await menu.waitFor({ state: "detached" });
    assert.equal(await face.evaluate(node => node === document.activeElement), true);
    assert.deepEqual(acts, []);
  });
});

test("Open chat shows the agent's own chat", async () => {
  await withRoom(async ({ page, choose }) => {
    await page.locator('.room-side .member[data-color]:not([data-role]) button.name').first().click();
    await choose("Open chat");
    await page.waitForFunction(() => window.testStream.url.startsWith("/api/events"));
    assert.equal(new URL(page.url()).hash, "#s=demo");
    assert.equal(await page.locator(".room, .member-menu").count(), 0);
  });
});

test("a nudge has its answer as one line in the menu", async () => {
  const answers = [{ json: { state: "sent" } }, { json: { state: "busy" } }, { json: { state: "nothing" } },
    { json: { state: "later" } }, { status: 409, json: { error: "muted" } }, { status: 404, json: { error: "not_found" } },
    { status: 503, json: { error: "policy_unavailable" } }];
  const words = ["Asked to look.", "Busy. It gets the message when it is done.", "It has read everything.",
    "Asked a moment ago. Try again soon.", "Muted: it gets no nudge.", "Not available yet.", "This did not work. Try again."];
  let next = 0;
  await withRoom(async ({ page, menu, choose, acts }) => {
    await page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1).click();
    for (const line of words) {
      await choose("Nudge");
      await page.waitForFunction(text => document.querySelector(".menu-note").textContent === text, line);
    }
    assert.deepEqual(acts[0], ["nudge", { room: "desk", member: "planner-b" }]);
    assert.equal(acts.length, words.length);
    assert.equal(await menu.count(), 1);
  }, { answer: () => answers[next++] });
});

test("a refusal of the endpoint after the nudge shows in the open menu", async () => {
  const refused = word => ({ ...quiet, allowance: { ...quiet.allowance, members: { "planner-b": { refused: word } } } });
  await withRoom(async ({ page, emit, choose, says }) => {
    await page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1).click();
    await choose("Nudge");
    await says("Asked to look.");
    await emit(refused("unavailable"));
    await says("It cannot be woken now. Look at its chat.");
    await emit(refused("off"));
    await says("Its wakes are switched off.");
    // The next look reached it.
    await emit(quiet);
    await says("Asked to look.");
  }, { answer: () => ({ json: { state: "sent" } }) });
});

test("Mute makes the face gray, with the word, and Unmute takes it back", async () => {
  await withRoom(async ({ page, emit, acts, items, choose, says }) => {
    await page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1).click();
    await choose("Mute");
    await says("Muted.");
    await emit({ ...quiet, mute: { members: ["planner-b"] } });
    await page.locator(".room-side .member", { hasText: /Planner\s*, muted/ }).locator('.face[data-away="true"]').waitFor();
    assert.deepEqual(await items(), ["Nudge", "Unmute", "Remove from room"]);
    await choose("Unmute");
    await says("Unmuted.");
    assert.deepEqual(acts, [true, false].map(muted => ["mute", { room: "desk", member: "planner-b", muted }]));
  });
});

test("Remove asks once, and only the second press removes", async () => {
  await withRoom(async ({ page, menu, acts, choose, focused }) => {
    await page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1).click();
    await choose("Remove from room");
    await menu.getByText("Remove Planner from this room? Its chat goes on.").waitFor();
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
        await page.locator(width < 800 ? ".face-row button" : '.room-side .member[data-color]:not([data-role]) button.name').last().click();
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
          assert.equal(await menu.getByText(/^Remove .+ from this room\?/).count(), 1, `the question stands: ${part}`);
          await page.keyboard.press("Escape");
          await menu.waitFor({ state: "detached" });
          await open();
        }
      }
    }, { viewport: { width, height: 740 } });
  });
}

test("the menu of a member that leaves closes for good, and the focus goes to the faces in the head", async () => {
  await withRoom(async ({ page, emit, menu, choose, acts }) => {
    const onFace = () => page.waitForFunction(() => document.activeElement.closest(".room-side")
      && document.activeElement.textContent.startsWith("Reviewer"));
    const alone = { ...quiet, members: members.slice(0, 1) };
    for (const face of [page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1)]) {
      await face.click();
      await menu.waitFor();
      await emit(alone);
      await menu.waitFor({ state: "detached" });
      await onFace();
      await emit(quiet);
      await page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1).waitFor();
      assert.equal(await menu.count(), 0, "it does not open by itself");
    }
    // The same after its own Remove.
    await page.locator('.room-side .member[data-color]:not([data-role]) button.name').nth(1).click();
    await choose("Remove from room");
    await menu.getByRole("button", { name: "Remove" }).click();
    await menu.waitFor({ state: "detached" });
    await emit(alone);
    await onFace();
    assert.equal(acts.length, 1);
  });
});

test("on a server without the routes of the rooms, Agents in the room's menu still brings a removed agent back", async () => {
  await withRoom(async ({ page, emit, acts }) => {
    await emit({ ...quiet, removed: [{ id: "agy-c", handle: "agy-c", label: "Critic", provider: "gemini" }] });
    const dots = page.locator("#open-menu");
    await dots.click();
    const entries = page.getByRole("group", { name: "Room" }).getByRole("menuitem");
    assert.deepEqual(await entries.allTextContents(), ["Agents"]);
    await entries.click();
    const dialog = page.locator("dialog.room-dialog[open]");
    await dialog.getByRole("checkbox", { name: /Critic/ }).click();
    await dialog.getByText(/^Critic joined\./).waitFor();
    assert.deepEqual(acts, [["add", { room: "desk", member: "agy-c" }]]);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    assert.equal(await dots.evaluate(node => node === document.activeElement), true);
  });
});

test("on a phone the menu stays on the page, and each row is a full target", async () => {
  await withRoom(async ({ page, menu }) => {
    await page.locator(".face-row button").last().click();
    await menu.waitFor();
    const box = await menu.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= 320 && box.y >= 0 && box.y + box.height <= 568, JSON.stringify(box));
    assert.ok(box.width === 320 && Math.abs(box.y + box.height - 568) <= 1, "a sheet at the lower edge");
    for (const row of await menu.locator("[role=menuitem]").all()) assert.ok((await row.boundingBox()).height >= 44);
  }, { viewport: { width: 320, height: 568 } });
});

test("a press beside the question, after the double press, still closes the menu", async () => {
  await withRoom(async ({ page, menu, acts }) => {
    await page.locator('.room-side .member[data-color]:not([data-role]) button.name').last().click();
    await menu.getByRole("menuitem", { name: "Remove from room" }).dblclick();
    await menu.getByRole("button", { name: "Cancel" }).waitFor();
    await page.mouse.click(5, 700);
    await menu.waitFor({ state: "detached" });
    assert.deepEqual(acts, []);
  });
});

test("the order of the faces is free again 2 seconds after the last event of a pointer that never left", async () => {
  await withRoom(async ({ page, emit }) => {
    // Four members on a page with room for two faces and the rest: the busy one comes first.
    const four = busy => ({ ...quiet, members: ["r", "s", "t", "u"].map((id, index) => ({ ...members[1], id, handle: id,
      label: id.toUpperCase(), running: index === busy })) });
    const names = () => page.locator(".face-row button").evaluateAll(nodes => nodes.map(node => node.title).join());
    const waitFor = words => page.waitForFunction(expected => expected === [...document.querySelectorAll(".face-row button")]
      .map(node => node.title).join(), words);
    await emit(four(1));
    await waitFor("S,R,Members");
    const row = page.locator(".face-row");
    for (const type of ["pointerenter", "pointerdown", "pointerup"]) await row.dispatchEvent(type, { pointerType: "touch" });
    await emit(four(3));
    await page.waitForTimeout(1200);
    await row.dispatchEvent("pointermove", { pointerType: "touch" });
    await page.waitForTimeout(1200);
    assert.equal(await names(), "S,R,Members", "each event of the pointer starts the time again");
    await waitFor("U,R,Members");
  }, { viewport: { width: 340, height: 844 } });
});

// A finger on the glass, as the browser of a phone reports it: no hover comes first, and the box can have the focus.
test("one touch on a face or a name opens the menu, in every place, also while messages arrive", async () => {
  await withRoom(async ({ page, emit, menu }) => {
    const client = await page.context().newCDPSession(page);
    const touch = async (x, y) => {
      await client.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x, y }] });
      await page.waitForTimeout(80);
      await client.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    };
    const touchAt = async locator => {
      const { x, y, width, height } = await locator.boundingBox();
      await touch(x + width / 2, y + height / 2);
    };
    const heading = page.getByRole("heading", { name: "Your name and icon" });
    const list = async () => {
      await page.locator("#open-menu").tap();
      await page.getByRole("menuitem", { name: "Members" }).tap();
      await page.locator(".room-dialog").waitFor();
    };
    const agent = '.message[data-seq="414"]', own = '.message[data-role="operator"]';
    const places = [[`${agent} .face`, menu], [`${agent} button.name`, menu], [".face-row button", menu],
      [".room-dialog .member[data-color] .face", menu, list], [".room-dialog .member[data-color] button.name", menu, list],
      [`${own} .face`, heading], [`${own} button.name`, heading]];
    for (const typing of [false, true]) {
      for (const [place, opens, before] of places) {
        await before?.();
        if (typing && !before) await page.locator(".room textarea").focus();
        let more = true;
        const stream = (async () => { while (more) { await emit(quiet); await page.waitForTimeout(40); } })();
        try {
          await touchAt(page.locator(place).first());
          await opens.waitFor({ timeout: 3000 });
        } catch (error) {
          throw new Error(`${place}, ${typing ? "with the box in use" : "at rest"}: ${error.message}`);
        } finally {
          more = false;
          await stream;
        }
        assert.equal(await page.locator("dialog[open]").count(), before ? 2 : 1, place);
        if (opens === menu) await touch(200, 20); // Beside the sheet.
        else await page.keyboard.press("Escape");
        await opens.waitFor({ state: "detached" });
        if (before) await page.keyboard.press("Escape");
        assert.equal(await page.locator("dialog[open]").count(), 0, place);
      }
    }
  }, { viewport: { width: 411, height: 700 }, touch: true });
});

// --- The edges of a one-to-one chat and the drawer ---

async function openChat({ page, emit }) {
  await page.evaluate(() => { location.hash = "#s=demo"; });
  await page.waitForFunction(() => window.testStream.url.startsWith("/api/events"));
  await emit({ status: "Ready", send: true, generation: "test-generation", events: [], pending: [] });
  await page.waitForFunction(() => !document.querySelector("#message").disabled);
  await page.locator("#message").fill("Hello");
  await page.locator("#message").blur();
}

// The browser allows full screen only after a press.
async function fullScreen(page) {
  await page.evaluate(() => document.addEventListener("click", () => document.documentElement.requestFullscreen(), { once: true }));
  await page.locator("#session-title").click();
  await page.waitForFunction(() => matchMedia("(display-mode: fullscreen)").matches);
}

// The space from each visible element to the four edges of the page.
async function edges(page, selector) {
  const list = await page.locator(selector).evaluateAll(nodes => nodes.filter(node => node.offsetWidth).map(node => {
    const { left, top, right, bottom } = node.getBoundingClientRect();
    return { left, top, right: innerWidth - right, bottom: innerHeight - bottom };
  }));
  assert.ok(list.length, `${selector} is on the page`);
  return list;
}

// The icon has to stay clear, not the space for the finger around it.
const HEAD = ".topbar button > span";
const ROW = "#composer, #composer button";
const DRAWER = ".drawer-panel :is(button, a)";
const near = (value, expected, words) => assert.ok(Math.abs(value - expected) <= .6, `${words}: ${value}, not ${expected}`);

test("in full screen a chat and the drawer stay clear of the round corners of a phone, and a tab loses no space", async () => {
  await withRoom(async room => {
    const { page } = room;
    await openChat(room);
    const [menu] = await edges(page, "#open-sessions > span");
    const [more] = await edges(page, "#open-menu > span");
    const [box] = await edges(page, "#composer");
    near(menu.left, 12.8, "Chats in a tab");
    near(more.right, 20.8, "More in a tab");
    assert.ok(menu.top < 28, `the head in a tab: ${menu.top}`);
    for (const [side, expected] of [["left", 12], ["right", 12], ["bottom", 0]]) near(box[side], expected, `the box in a tab, ${side}`);
    await page.locator("#open-sessions").click();
    near(Math.min(...(await edges(page, DRAWER)).map(({ left }) => left)), 12, "the drawer in a tab");
    await page.locator(".drawer-header button").click();

    await fullScreen(page);
    const away = async selector => {
      for (const { left, top, right, bottom } of await edges(page, selector)) {
        assert.ok(Math.min(left, right) >= 19.5 && Math.min(top, bottom) >= 16, `${selector}: ${[left, top, right, bottom]}`);
      }
    };
    await away(HEAD);
    await away(ROW);
    await page.locator("#message").focus();
    await away(ROW);
    await page.locator("#open-sessions").click();
    await away(DRAWER);
  }, { viewport: { width: 390, height: 844 }, touch: true });
});

for (const [width, height] of [[844, 390], [667, 375]]) {
  test(`on a phone on its side, ${width} x ${height}, nothing lies in the safe areas`, async () => {
    await withRoom(async room => {
      const { page } = room;
      const cdp = await page.context().newCDPSession(page);
      await cdp.send("Emulation.setSafeAreaInsetsOverride", { insets: { top: 0, left: 44, bottom: 34, right: 44 } });
      await openChat(room);
      const free = async selector => {
        for (const { left, right, bottom } of await edges(page, selector)) {
          assert.ok(Math.min(left, right) >= 43.5 && bottom >= 33.5, `${selector}: ${[left, right, bottom]}`);
        }
      };
      for (const full of [false, true]) {
        if (full) await fullScreen(page);
        assert.equal(await page.locator(".workspace").evaluate(node => getComputedStyle(node).paddingLeft), "44px",
          "the browser gives the safe areas");
        await free(HEAD);
        await free(ROW);
        // Up to 44rem the chats are in the drawer, else in the rail beside the chat.
        if (width > 704) await free(".rail button");
        else {
          await page.locator("#open-sessions").click();
          await free(DRAWER);
          await page.locator(".drawer-header button").click();
        }
      }
    }, { viewport: { width, height }, touch: true });
  });
}
