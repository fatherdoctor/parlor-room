// The trophies of the agents on the page: beside a name, on their card, in the list, given and taken away, on a wide page
// and on a phone. Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser. tests/test_trophies_api.py
// has the server itself. Every name is invented, and no request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const WEEKLY = ["star", "bolt"];
const DAY = 86400;

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const start = 1797724800;
  const rows = [
    ["basil", "ring", "Found an old copy of the garden plan."], ["basil", "star", "Best soup."],
    ["basil", "bug", "Saw that the calendar skipped every fifth Sunday."], ["basil", "broom", "Sorted ten years of recipes."],
    ["basil", "turd", "Deleted <b>the holiday photos</b>."], ["juniper", "star", "Planned the whole trip."],
  ].map(([agent, kind, why], index) => ({ id: `t${index}`, agent, kind, why, at: start + index * DAY, by: "Robin" }));
  rows[1].moved = true;
  let refuse = null;
  let losing = false; // the change is saved and its answer lost
  let holding = null; // the answers of changes that wait: a function for each
  const posts = [];
  const orders = [];
  const shown = () => {
    const found = {};
    for (const row of [...rows].reverse()) {
      const of = found[row.agent] ??= { now: [], wins: {} };
      if (!row.moved) of.now.push({ id: row.id, kind: row.kind, why: row.why, at: row.at, by: row.by });
      if (WEEKLY.includes(row.kind)) (of.wins[row.kind] ??= { count: 0, last: row.at }).count += 1;
    }
    // The chat of a direct room is a chat with its agent.
    if (found.basil) found.porch = found.basil;
    return found;
  };
  const list = () => [
    { id: "basil", label: "Basil", provider: "claude", kind: "session" },
    { id: "juniper", label: "Juniper", provider: "codex", kind: "session" },
    { id: "otter", label: "Pixel Otter with a very long name", provider: "gemini", kind: "session" },
    { id: "porch", label: "Porch", kind: "room", form: "direct", room_kind: "local", members: [{ id: "basil", look: null, face: null }] },
    { id: "far", label: "Far", provider: "claude", kind: "session", send: false, host: { id: "h1", label: "Bench", state: "connected" } },
    { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local", members: [{ id: "basil", look: null, face: null }] },
  ].map(row => shown()[row.id] ? { ...row, trophies: shown()[row.id] } : row);

  const device = async (options = {}, role = "owner") => {
    const context = await browser.newContext({ viewport: { width: 2560, height: 1440 }, colorScheme: "dark", locale: "en-US", ...options });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    page.errors = [];
    page.on("pageerror", error => page.errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget { constructor(url) { super(); this.url = url; window.testStream = this; } close() {} };
    });
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      const json = (body, status = 200) => route.fulfill({ status, json: body });
      if (pathname === "/api/me") {
        const words = ["read", "write", "administer"].slice(0, role === "owner" ? 3 : 1);
        return json({ account: "a1", label: "Robin", role, revision: 1, capabilities: words, mail: [], devices: [], mode: "link" });
      }
      if (pathname === "/api/sessions") return json({ site: { name: "Example site" }, sessions: list() });
      if (pathname === "/api/settings/order") {
        orders.push(route.request().postDataJSON());
        return json({ order: ["juniper", "basil", "otter", "porch"] });
      }
      if (pathname.startsWith("/api/trophies/")) {
        const body = route.request().postDataJSON();
        posts.push([pathname, body]);
        if (refuse) return json({ error: refuse[1] }, refuse[0]);
        if (pathname.endsWith("take")) rows.splice(rows.findIndex(row => row.id === body.id), 1);
        else if (!rows.some(row => row.id === body.id)) {
          if (WEEKLY.includes(body.kind)) for (const row of rows) if (row.kind === body.kind) row.moved = true;
          rows.push({ id: body.id, agent: body.chat, kind: body.kind, why: body.why, at: start + 30 * DAY, by: "Robin" });
        }
        if (losing) return route.abort();
        if (holding) return new Promise(done => holding.push(() => done(json({ ok: true }))));
        return json({ ok: true });
      }
      if (pathname === "/api/room/summary") {
        return json({ room_generation: fixture.room_generation, member_count: 1, paused: false, muted: false, last_seq: 0, last_at: start });
      }
      if (pathname.startsWith("/api/")) return json({ error: "none" }, 404);
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=basil`);
    await page.locator(".session-button").first().waitFor({ state: "attached" });
    return page;
  };
  const names = locator => locator.evaluateAll(nodes => nodes.map(node => node.getAttribute("aria-label")));
  const shelf = (page, id, place = "#session-list") => page.locator(`${place} [data-session="${id}"] + .shelf-line button`);
  const card = page => page.locator(".trophy-card");
  const window_ = page => page.locator(".trophy-window");
  const note = page => window_(page).locator(".trophy-note:not(:empty)").textContent();
  const focused = page => page.evaluate(() => document.activeElement.getAttribute("aria-label"));
  // The close event of a dialog comes a moment after the key.
  const focusIs = (page, label) => page.waitForFunction(wanted => document.activeElement.getAttribute("aria-label") === wanted, label);
  try {
    const art = fs.readFileSync(path.join(__dirname, "../parlor_room/web/trophies/art.js"), "utf8");
    const TROPHIES = [...art.matchAll(/^ {2}(\w+): \{ name: .*? \},$/gm)].map(([line, kind]) => [kind, line.includes("weekly: true")]);
    const server = fs.readFileSync(path.join(__dirname, "../parlor_room/trophies_api.py"), "utf8");
    const words = name => [...server.match(new RegExp(`^${name} = \\((.*)\\)`, "m"))[1].matchAll(/"(\w+)"/g)].map(([, word]) => word);
    assert.deepEqual(TROPHIES.map(([kind]) => kind), words("KINDS"), "the page and the server have the same trophies");
    assert.deepEqual(TROPHIES.filter(([, weekly]) => weekly).map(([kind]) => kind), words("WEEKLY"));

    // --- A wide page ---
    const wide = await device();
    const all = ["Golden Turd, trophy of Basil", "Clean Sweep, trophy of Basil", "Bug Catcher, trophy of Basil", "All 4 trophies of Basil"];
    assert.deepEqual(await names(shelf(wide, "basil")), all, "three trophies, the newest first, and the rest as a number");
    assert.equal(await shelf(wide, "basil").last().textContent(), "+1");
    await wide.waitForFunction(() => [...document.querySelectorAll(".shelf img")].every(node => node.complete && node.naturalWidth === 144));
    assert.deepEqual(await names(wide.locator("#title-trophies button")), all, "the head of the chat has them too");
    assert.equal((await names(shelf(wide, "porch"))).length, 4, "a direct room stands for its agent");
    assert.deepEqual(await names(shelf(wide, "juniper")), ["Star of the Week, trophy of Juniper"]);
    assert.equal(await shelf(wide, "otter").count(), 0);
    const boxes = await wide.locator('#session-list [data-session="basil"]').evaluate(row => {
      const box = node => { const { left, right, top, bottom } = node.getBoundingClientRect(); return { left, right, middle: (top + bottom) / 2 }; };
      return { row: box(row), name: box(row.querySelector("strong")), shelf: box(row.nextElementSibling.firstElementChild) };
    });
    assert.ok(Math.abs(boxes.name.right - boxes.shelf.left) < 2 && Math.abs(boxes.name.middle - boxes.shelf.middle) < 2
      && boxes.shelf.right <= boxes.row.right, `the trophies stand at the end of the name: ${JSON.stringify(boxes)}`);

    // Basil and Juniper have trophies and the others none: the rows stand in the same distance.
    const tops = await wide.locator("#session-list .session-button").evaluateAll(nodes => nodes.slice(0, 4).map(node => node.getBoundingClientRect().top));
    const steps = tops.slice(1).map((top, index) => Math.round(top - tops[index]));
    assert.equal(new Set(steps).size, 1, `the trophies change no distance: ${steps}`);

    // The keyboard alone: from the row to its first trophy, the card, the list and back.
    await wide.locator('#session-list [data-session="basil"]').focus();
    await wide.keyboard.press("Tab");
    assert.equal(await focused(wide), all[0]);
    await wide.keyboard.press("Enter");
    assert.match(await card(wide).textContent(), /Golden Turd.*Deleted <b>the holiday photos<\/b>\..*December \d+, 2026, from Robin/s);
    assert.equal(await wide.locator(".trophy-card b").count(), 0, "a reason is text and not HTML");
    assert.equal(await wide.evaluate(() => location.hash), "#s=basil");
    await wide.keyboard.press("Escape");
    await card(wide).waitFor({ state: "detached" });
    await focusIs(wide, all[0]);
    await wide.keyboard.press("Enter");
    await card(wide).getByRole("button", { name: "All trophies of Basil" }).press("Enter");
    assert.equal(await card(wide).count(), 0);
    assert.deepEqual(await window_(wide).locator(".trophy-list strong").allTextContents(),
      ["Golden Turd", "Clean Sweep", "Bug Catcher", "Lifesaver", "Star of the Week"]);
    assert.match(await window_(wide).locator("[data-before]").textContent(), /1 win.*Last won on December \d+, 2026\. Now with Juniper\./s);
    await wide.keyboard.press("Escape");
    await focusIs(wide, all[0]);

    // Giving one, from the menu of the chat. The window opens on the list of its trophies, and the gift form is one
    // press from it.
    await wide.locator("#open-menu").click();
    await wide.getByRole("menuitem", { name: "Trophies" }).click();
    await window_(wide).locator(".trophy-list").first().waitFor();
    assert.deepEqual(await window_(wide).locator(".trophy-list").first().locator("li strong").allTextContents(),
      ["Golden Turd", "Clean Sweep", "Bug Catcher", "Lifesaver"], "the menu opens on the list");
    assert.equal(await window_(wide).locator("form").count(), 0, "and not on the gift form");
    await window_(wide).getByRole("button", { name: "Give a trophy" }).click();
    const giving = window_(wide).getByRole("button", { name: "Give trophy" });
    assert.equal(await giving.getAttribute("aria-disabled"), "true", "no trophy without a reason");
    await window_(wide).locator("#trophy-why").fill("   ");
    await window_(wide).locator("#trophy-why").press("Enter");
    assert.deepEqual(posts, []);
    await window_(wide).getByRole("button", { name: "Star of the Week" }).click();
    assert.match(await window_(wide).locator("#trophy-about").textContent(), /It moves from Juniper to Basil\. Juniper keeps 1 win\./);
    await window_(wide).locator("#trophy-why").fill(" Sang to the plants. ");
    refuse = [409, "too_many"];
    await giving.click();
    assert.match(await note(wide), /is full/);
    assert.equal(await window_(wide).locator("#trophy-why").inputValue(), " Sang to the plants. ", "a refusal keeps the text");
    refuse = null;
    await giving.dblclick();
    await wide.waitForFunction(() => document.querySelector(".trophy-note").textContent.startsWith("The Star of the Week was given"));
    const sent = posts.splice(0).map(([, { id, ...body }]) => { assert.match(id, /^[0-9a-f]{32}$/); return body; });
    assert.deepEqual(sent, Array(2).fill({ chat: "basil", kind: "star", why: "Sang to the plants." }), "one refused, and one for a double click");
    // The list is read again at once, and a weekly trophy leaves the holder before.
    await shelf(wide, "juniper").waitFor({ state: "detached", timeout: 3000 });
    assert.equal((await names(shelf(wide, "basil")))[0], "Star of the Week, trophy of Basil");

    // Taking it away needs a second answer, and a double click is not one.
    await window_(wide).getByRole("button", { name: "All trophies of Basil (5)" }).click();
    await window_(wide).getByRole("button", { name: "Take away Star of the Week" }).dblclick();
    await window_(wide).getByText("Take it away?").waitFor();
    assert.equal(await wide.evaluate(() => document.activeElement.textContent), "Keep");
    await wide.keyboard.press("Enter");
    assert.equal(await focused(wide), "Take away Star of the Week");
    assert.deepEqual(posts, []);
    await wide.keyboard.press("Enter");
    refuse = [404, "unknown_trophy"];
    await window_(wide).getByRole("button", { name: "Take away", exact: true }).click();
    assert.match(await note(wide), /already taken away/);
    refuse = null;
    await window_(wide).getByRole("button", { name: "Take away", exact: true }).click();
    await wide.waitForFunction(() => document.querySelector(".trophy-note").textContent === "Star of the Week is taken away.");
    assert.equal(posts.splice(0).length, 2);
    await wide.locator("#session-list [aria-label='Star of the Week, trophy of Basil']").first().waitFor({ state: "detached", timeout: 3000 });
    assert.deepEqual(await names(shelf(wide, "basil")), all);
    await wide.keyboard.press("Escape");
    await window_(wide).waitFor({ state: "detached" });

    // A row with trophies moves with them.
    const from = await wide.locator('#session-list [data-session="basil"] .face').boundingBox();
    const to = await wide.locator('#session-list [data-session="juniper"]').boundingBox();
    await wide.mouse.move(from.x + 5, from.y + 5);
    await wide.mouse.down();
    await wide.mouse.move(from.x + 5, to.y + to.height - 4, { steps: 5 });
    const lifted = await wide.locator('#session-list [data-session="basil"]').evaluate(row => [row.style.transform, row.nextElementSibling.style.transform]);
    assert.match(lifted[0], /translateY\([1-9]/);
    assert.equal(lifted[1], lifted[0], "the trophies move with their row");
    await wide.mouse.up();
    for (let turn = 0; turn < 40 && !orders.length; turn += 1) await new Promise(done => setTimeout(done, 50));
    assert.deepEqual(orders, [{ chat: "basil", before: "otter" }]);

    // --- A phone ---
    const phoneSize = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true };
    const phone = await device(phoneSize);
    await phone.locator("#open-sessions").tap();
    const place = "#mobile-session-list";
    await shelf(phone, "basil", place).first().waitFor();
    for (const box of await shelf(phone, "basil", place).evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()))) {
      assert.ok(box.height >= 44 && box.width >= 31 && box.right <= 390, `a finger hits it: ${JSON.stringify(box)}`);
    }
    await shelf(phone, "basil", place).nth(1).tap();
    assert.match(await card(phone).textContent(), /Clean Sweep/);
    await card(phone).getByRole("button", { name: "All trophies of Basil" }).tap();
    await window_(phone).getByRole("button", { name: "Give a trophy" }).tap();
    const wider = await window_(phone).evaluate(node => [node.scrollWidth - node.clientWidth, document.documentElement.scrollWidth]);
    assert.deepEqual(wider, [0, 390], "nothing is wider than the phone");
    await window_(phone).locator("#trophy-why").fill("Kept watch.");
    await window_(phone).getByRole("button", { name: "Give trophy" }).tap();
    assert.equal(await note(phone), "The Gold Cup was given to Basil.");

    // --- A lost answer, answers in the other order, the first and the last trophy, and the head of a direct room ---
    const other = await device();
    posts.splice(0);
    const giveOtter = async (kind, why) => {
      await window_(other).getByRole("button", { name: kind, exact: true }).click();
      await window_(other).locator("#trophy-why").fill(why);
      await window_(other).getByRole("button", { name: "Give trophy" }).click();
    };
    const openOtter = () => other.evaluate(async () => (await import("/trophies/window.js")).openTrophies("otter", "give", null));
    const otterHas = labels => other.waitForFunction(wanted => JSON.stringify([...document.querySelectorAll(
      '#session-list [data-session="otter"] + .shelf-line button')].map(node => node.getAttribute("aria-label").split(",")[0])) === wanted,
      JSON.stringify(labels), { timeout: 3000 });
    const refresh = () => other.evaluate(async () => (await import("/sessions/ui-sessions.js")).refreshSessionSummaries());
    // The first trophy comes and the last one goes on another device, with the focus on the button of the row.
    const button = other.locator('#session-list [data-session="otter"]');
    await button.focus();
    const same = await button.elementHandle();
    const add = id => rows.push({ id, agent: "otter", kind: "owl", why: "Stars.", at: start, by: "Robin" });
    for (const [act, count] of [[() => add("a1"), 1], [() => rows.pop(), 0], [() => add("a2"), 1], [() => rows.pop(), 0]]) {
      act();
      await refresh();
      await otterHas(Array(count).fill("Night Owl"));
      assert.ok(await same.evaluate(node => node.isConnected && node === document.activeElement), `the focus stays, with ${count} trophies`);
    }
    await openOtter();
    losing = true;
    await giveOtter("Clean Sweep", "Swept.");
    assert.match(await note(other), /did not work/);
    losing = false;
    await window_(other).getByRole("button", { name: "Give trophy" }).click();
    await other.waitForFunction(() => document.querySelector(".trophy-note").textContent.startsWith("The Clean Sweep was given"));
    assert.equal(posts[0][1].id, posts[1][1].id, "the same intended trophy has the same ID");
    await otterHas(["Clean Sweep"]);
    await giveOtter("Clean Sweep", "Swept.");
    await otterHas(["Clean Sweep", "Clean Sweep"]);
    assert.notEqual(posts[2][1].id, posts[0][1].id, "a second one on purpose is another trophy");
    // The window closes after the lost answer, and the same is sent again, from the row of the agent or from its direct room.
    // A refusal in between that says nothing about the first try does not make it a new trophy.
    const send = async (chat, kind, why) => {
      await other.evaluate(async id => (await import("/trophies/window.js")).openTrophies(id, "give", null), chat);
      await giveOtter(kind, why);
      const text = await note(other);
      await other.keyboard.press("Escape");
      await window_(other).waitFor({ state: "detached" });
      return text;
    };
    const kept = rows.map(row => ({ ...row }));
    for (const [again, between] of [["basil", null], ["porch", null], ["basil", [404, "unknown_chat"]], ["basil", [503, "busy"]]]) {
      const ids = posts.length;
      losing = true;
      assert.match(await send("basil", "Star of the Week", "Best soup again."), /did not work/);
      losing = false;
      if (between) {
        refuse = between;
        await send("basil", "Star of the Week", "Best soup again.");
        refuse = null;
      }
      // It moved on meanwhile, on another device, so the words must not say that Basil has it now.
      rows.at(-1).moved = true;
      rows.push({ id: "later", agent: "juniper", kind: "star", why: "Later.", at: start, by: "Robin" });
      const words = await send(again, "Star of the Week", "Best soup again.");
      assert.match(words, /^The Star of the Week was given to \w+\.$/);
      const [first, ...more] = posts.slice(ids).map(([, body]) => body.id);
      assert.deepEqual(more, Array(more.length).fill(first), `one trophy with one ID: ${again} ${between}`);
      // After the answer the same one is another trophy. One that was taken away meanwhile is settled too.
      refuse = [404, "unknown_trophy"];
      await send("basil", "Star of the Week", "Best soup again.");
      refuse = null;
      await send("basil", "Star of the Week", "Best soup again.");
      assert.equal(new Set(posts.slice(ids).map(([, body]) => body.id)).size, 3, "a new ID after each clear end");
      rows.splice(0, rows.length, ...kept.map(row => ({ ...row })));
    }
    // The same is sent twice at the same time. The late second answer does not settle the new trophy that came after the first.
    const at = posts.length;
    holding = [];
    for (let turn = 0; turn < 2; turn += 1) {
      await openOtter();
      await giveOtter("Bug Catcher", "Three.");
      await other.keyboard.press("Escape");
      await window_(other).waitFor({ state: "detached" });
    }
    const late = holding;
    holding = null;
    late[0]();
    await other.waitForTimeout(200);
    losing = true;
    await send("otter", "Bug Catcher", "Three.");
    losing = false;
    late[1]();
    await other.waitForTimeout(200);
    await send("otter", "Bug Catcher", "Three.");
    const ids = posts.slice(at).map(([, body]) => body.id);
    assert.deepEqual([ids[0] === ids[1], ids[1] === ids[2], ids[2] === ids[3]], [true, false, true], "two trophies and four requests");
    rows.splice(0, rows.length, ...kept.map(row => ({ ...row })));
    // An open card goes with its trophy, and stays when only another one goes.
    await refresh();
    await otterHas(["Clean Sweep", "Clean Sweep"]);
    await shelf(other, "otter").first().click();
    await card(other).waitFor();
    const [older, newest] = rows.splice(-2);
    rows.push(newest);
    await refresh();
    await otterHas(["Clean Sweep"]);
    assert.equal(await card(other).count(), 1);
    rows.pop();
    await refresh();
    await card(other).waitFor({ state: "detached", timeout: 3000 });
    rows.push(older, newest);
    await refresh();
    await otterHas(["Clean Sweep", "Clean Sweep"]);
    assert.equal(await card(other).count(), 0, "it does not come back by itself");
    // Two changes on their way at the same time: the answer of the first one comes last.
    await openOtter();
    holding = [];
    await giveOtter("Gold Cup", "One.");
    await other.keyboard.press("Escape");
    await window_(other).waitFor({ state: "detached" });
    await openOtter();
    await giveOtter("Lifesaver", "Two.");
    for (let turn = 0; turn < 60 && holding.length < 2; turn += 1) await new Promise(done => setTimeout(done, 50));
    const held = holding.splice(0);
    holding = null;
    for (const answer of held.reverse()) {
      answer();
      await otterHas(["Lifesaver", "Gold Cup", "Clean Sweep", "All 4 trophies of Pixel Otter with a very long name"]);
      await other.waitForTimeout(200);
    }
    await other.keyboard.press("Escape");
    // A refusal says why, and the list is read again: the trophy moved on, on another device.
    await other.evaluate(async () => (await import("/trophies/window.js")).openTrophies("otter", "list", null));
    await window_(other).getByRole("button", { name: "Take away Lifesaver" }).click();
    refuse = [409, "trophy_moved"];
    rows.pop();
    await window_(other).getByRole("button", { name: "Take away", exact: true }).click();
    assert.match(await note(other), /has moved on/);
    refuse = null;
    await otterHas(["Gold Cup", "Clean Sweep", "Clean Sweep"]);
    const refusals = [...server.matchAll(/Refusal\(\d+, "(\w+)"\)/g)].map(([, word]) => word);
    const windowSource = fs.readFileSync(path.join(__dirname, "../parlor_room/web/trophies/window.js"), "utf8");
    for (const word of refusals) assert.match(windowSource, new RegExp(`^  ${word}: `, "m"), "each refusal has words on the page");
    await other.keyboard.press("Escape");
    // The heading of a direct room has the trophies of its agent, and the one of a group room has none.
    for (const [form, count] of [["direct", 4], ["group", 0]]) {
      const id = form === "direct" ? "porch" : "desk";
      await other.locator(`#session-list [data-session="${id}"]`).click({ position: { x: 20, y: 20 } });
      await other.waitForFunction(room => window.testStream.url.includes(`room=${room}`), id);
      await other.evaluate(data => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data })), JSON.stringify({ ...fixture,
        room: { ...fixture.room, id, label: form, form }, messages: [], offers: [], removed: [], members: [{ ...fixture.members[0], id: "basil", label: form }] }));
      await other.waitForFunction(wanted => document.querySelector("#room-title")?.textContent === wanted, form);
      const head = other.locator(".room-head .shelf button");
      assert.equal(await head.count(), count, form);
      if (!count) continue;
      await head.first().click();
      assert.match(await card(other).textContent(), /from Robin/);
      await other.keyboard.press("Escape");
      await card(other).waitFor({ state: "detached" });
    }

    // An agent of another host can only be read here: the server has no trophies for it, so the menu offers none.
    await other.locator('#session-list [data-session="far"]').click();
    await other.locator("#open-menu").click();
    await other.getByRole("menuitem").first().waitFor();
    assert.equal(await other.getByRole("menuitem", { name: "Trophies" }).count(), 0);
    await other.keyboard.press("Escape");

    // --- A viewer sees all of it and changes nothing ---
    const viewer = await device({}, "viewer");
    await shelf(viewer, "basil").last().click();
    await window_(viewer).waitFor();
    assert.equal(await window_(viewer).locator(".trophy-list > li").count(), 6);
    assert.deepEqual(await window_(viewer).getByRole("button").evaluateAll(nodes => nodes.map(node => node.ariaLabel)), ["Close"]);
    await viewer.keyboard.press("Escape");
    await window_(viewer).waitFor({ state: "detached" });
    await viewer.locator("#open-menu").click();
    await viewer.getByRole("menuitem", { name: "Trophies" }).click();
    await window_(viewer).waitFor();
    assert.equal(await window_(viewer).locator("form").count(), 0);
    assert.deepEqual(await window_(viewer).getByRole("button").evaluateAll(nodes => nodes.map(node => node.ariaLabel)),
      ["Close"], "the menu opens on the list, and a person who may not give has no gift button");
    for (const page of [wide, phone, other, viewer]) assert.deepEqual(page.errors, []);
  } finally {
    await browser.close();
  }
  console.log("ok");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
