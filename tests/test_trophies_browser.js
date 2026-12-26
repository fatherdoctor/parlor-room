// The trophies of the agents on the page: beside a name, on their card, in the list, given and taken away, on a wide page
// and on a phone. Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser. tests/test_trophies_api.py
// has the server itself. Every name is invented, and no request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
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
  ].map(row => shown()[row.id] ? { ...row, trophies: shown()[row.id] } : row);

  const device = async (options = {}, role = "owner") => {
    const context = await browser.newContext({ viewport: { width: 2560, height: 1440 }, colorScheme: "dark", locale: "en-US", ...options });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    page.errors = [];
    page.on("pageerror", error => page.errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget { close() {} };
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
        else {
          if (WEEKLY.includes(body.kind)) for (const row of rows) if (row.kind === body.kind) row.moved = true;
          rows.push({ id: `n${posts.length}`, agent: body.chat, kind: body.kind, why: body.why, at: start + 30 * DAY, by: "Robin" });
        }
        return json({ trophies: shown() });
      }
      if (pathname.startsWith("/api/")) return json({ error: "none" }, 404);
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=basil`);
    await page.locator(".session-button").first().waitFor({ state: "attached" });
    return page;
  };
  const names = locator => locator.evaluateAll(nodes => nodes.map(node => node.getAttribute("aria-label")));
  const shelf = (page, id, place = "#session-list") => page.locator(`${place} .session-row:has([data-session="${id}"]) .shelf button`);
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
    assert.equal(await wide.locator("#session-list .session-row .list-heading").count(), 0, "no heading goes into the frame of a row");
    assert.deepEqual(await names(shelf(wide, "juniper")), ["Star of the Week, trophy of Juniper"]);
    assert.equal(await shelf(wide, "otter").count(), 0);
    const boxes = await wide.locator('#session-list .session-row:has([data-session="basil"])').evaluate(row => {
      const box = node => { const { left, right, top, bottom } = node.getBoundingClientRect(); return { left, right, middle: (top + bottom) / 2 }; };
      return { row: box(row), name: box(row.querySelector("strong")), shelf: box(row.querySelector(".shelf")) };
    });
    assert.ok(Math.abs(boxes.name.right - boxes.shelf.left) < 2 && Math.abs(boxes.name.middle - boxes.shelf.middle) < 2
      && boxes.shelf.right <= boxes.row.right, `the trophies stand at the end of the name: ${JSON.stringify(boxes)}`);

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

    // Giving one, from the menu of the chat.
    await wide.locator("#open-menu").click();
    await wide.getByRole("menuitem", { name: "Trophies" }).click();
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
    assert.match(await note(wide), /no space/);
    assert.equal(await window_(wide).locator("#trophy-why").inputValue(), " Sang to the plants. ", "a refusal keeps the text");
    refuse = null;
    await giving.dblclick();
    await wide.waitForFunction(() => document.querySelector(".trophy-note").textContent.startsWith("Basil now has"));
    assert.deepEqual(posts.splice(0), Array(2).fill(["/api/trophies/give", { chat: "basil", kind: "star", why: "Sang to the plants." }]),
      "one refused, and one for a double click");
    assert.equal(await shelf(wide, "juniper").count(), 0, "a weekly trophy leaves the holder before at once");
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
    assert.deepEqual(await names(shelf(wide, "basil")), all);
    await wide.keyboard.press("Escape");
    await window_(wide).waitFor({ state: "detached" });

    // A row with trophies moves with them.
    const from = await wide.locator('#session-list [data-session="basil"] .face').boundingBox();
    const to = await wide.locator('#session-list [data-session="juniper"]').boundingBox();
    await wide.mouse.move(from.x + 5, from.y + 5);
    await wide.mouse.down();
    await wide.mouse.move(from.x + 5, to.y + to.height - 4, { steps: 5 });
    const lifted = await wide.locator('#session-list .session-row:has([data-session="basil"])').evaluate(row => row.style.transform);
    assert.match(lifted, /translateY\([1-9]/, "the frame moves, with the trophies in it");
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
    assert.equal(await note(phone), "Basil now has the Gold Cup. Everyone can see it.");

    // --- A viewer sees all of it and changes nothing ---
    const viewer = await device({}, "viewer");
    await shelf(viewer, "basil").last().click();
    await window_(viewer).waitFor();
    assert.equal(await window_(viewer).locator(".trophy-list > li").count(), 6);
    assert.deepEqual(await window_(viewer).getByRole("button").evaluateAll(nodes => nodes.map(node => node.ariaLabel)), ["Close"]);
    await viewer.keyboard.press("Escape");
    await viewer.locator("#open-menu").click();
    await viewer.getByRole("menuitem", { name: "Trophies" }).click();
    await window_(viewer).waitFor();
    assert.equal(await window_(viewer).locator("form").count(), 0);
    for (const page of [wide, phone, viewer]) assert.deepEqual(page.errors, []);
  } finally {
    await browser.close();
  }
  console.log("ok");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
