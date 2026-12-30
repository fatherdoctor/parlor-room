// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The part "Colors" of Settings on two devices that share one server: the choice shows at once, survives a reload, shows
// on the other device, and goes back. tests/test_settings_api.py has the server itself. No request leaves the test.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const room = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  let color; // What the server has.
  const saves = [];
  let refuse = false;
  let answers = true;
  let held = null; // While a list, it keeps the answers of the chat list that were asked for.
  let heldSaves = null; // While a list, it keeps the saves that came in; each one is stored and answered when it is called.
  const device = async colorScheme => {
    const context = await browser.newContext({ viewport: { width: 412, height: 892 }, colorScheme });
    const page = await context.newPage();
    page.errors = [];
    page.on("pageerror", error => page.errors.push(error.message));
    await page.addInitScript(() => { window.EventSource = class extends EventTarget { close() {} }; });
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") {
        if (held) return void held.push({ page, route, color });
        return answers ? route.fulfill({ json: { site: { name: "Example site", color }, sessions: [room] } }) : undefined;
      }
      if (pathname === "/api/settings/color") {
        if (refuse) return route.fulfill({ status: 503, json: { error: "no" } });
        const value = route.request().postDataJSON().color;
        saves.push(value);
        const store = () => {
          color = value ?? undefined;
          return route.fulfill({ json: { color: value } });
        };
        return heldSaves ? void heldSaves.push(store) : store();
      }
      if (pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: { error: "none" } });
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/`);
    return page;
  };
  const main = page => page.evaluate(() => {
    const probe = document.createElement("i");
    probe.style.color = "var(--accent)";
    document.body.append(probe);
    const [red, green, blue] = getComputedStyle(probe).color.match(/\d+/g).map(Number);
    probe.remove();
    return `#${[red, green, blue].map(value => value.toString(16).padStart(2, "0")).join("")}`;
  });
  const becomes = async (page, wanted, why) => {
    for (let turn = 0; turn < 60 && await main(page) !== wanted; turn += 1) await page.waitForTimeout(50);
    assert.equal(await main(page), wanted, why);
  };
  const saved = async count => {
    for (let turn = 0; turn < 60 && saves.length < count; turn += 1) await new Promise(done => setTimeout(done, 50));
    assert.equal(saves.length, count);
  };
  const openSettings = page => page.evaluate(() => document.getElementById("settings-dialog").showModal());
  try {
    const phone = await device("dark");
    await becomes(phone, "#93c5fd", "the standard");
    await openSettings(phone);
    assert.equal(await phone.locator(".color-set").count(), 7);
    for (const box of await phone.locator(".color-set, .own-color").evaluateAll(list => list.map(item => item.getBoundingClientRect().height))) {
      assert(box >= 44, `a target of ${box} pixels`);
    }
    assert(await phone.locator("#settings-dialog").evaluate(node => node.scrollWidth <= node.clientWidth), "nothing is cut off");

    // At once, without a reload.
    await phone.locator(".color-set", { hasText: "Warm" }).click();
    await becomes(phone, "#f5bc9a", "warm");
    const page = () => phone.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--page").trim());
    const warmPage = await page();
    assert.notEqual(warmPage, "#171326", "the grounds follow");
    await saved(1);
    assert.deepEqual(saves, ["warm"]);
    // The copy comes with the answer of the save, a moment after the server got it.
    await phone.waitForFunction(() => JSON.parse(localStorage.getItem("parlor-room-colors"))?.choice === "warm");

    // A reload keeps it, and the first paint has it before the server answers.
    answers = false;
    await phone.reload();
    assert.equal(await main(phone), "#f5bc9a", "the copy of this browser");
    assert.equal(await page(), warmPage);
    answers = true;
    await phone.reload();
    await openSettings(phone);
    assert(await phone.locator('input[value="warm"]').isChecked());

    // A second device, in the other scheme, has the other shade of the same choice.
    const desktop = await device("light");
    await becomes(desktop, "#9a3f12", "warm on the second device");

    // A color of one's own that is hard to read in light is corrected there, and the page says so.
    await phone.locator("#own-color").fill("#ffff00");
    await becomes(phone, "#ffff00", "an own color");
    await saved(2);
    assert.equal(saves[1], "#ffff00");
    await phone.getByText("Adjusted in light").waitFor();
    assert.equal(await phone.locator(".color-set input:checked").count(), 0);
    // The open page of the second device takes it with its next look at the chat list, without a reload.
    await desktop.waitForFunction(() => JSON.parse(localStorage.getItem("parlor-room-colors")).choice === "#ffff00",
      null, { timeout: 15000 });
    assert.notEqual(await main(desktop), "#9a3f12");
    assert.notEqual(await main(desktop), "#ffff00");
    // A change of the scheme changes the shades with it.
    await desktop.emulateMedia({ colorScheme: "dark" });
    await becomes(desktop, "#ffff00", "the shade for dark");
    await desktop.emulateMedia({ colorScheme: "light" });

    // A save that fails gives the last stored color back and says so.
    refuse = true;
    await phone.locator(".color-set", { hasText: "Lime" }).click();
    await phone.getByText("Could not save the color. Try again.").waitFor();
    await becomes(phone, "#ffff00", "the stored color");
    refuse = false;

    // An answer of the chat list that was asked for before the press comes after the save. It must not bring the color back.
    held = [];
    for (let turn = 0; turn < 300 && !held.some(item => item.page === phone); turn += 1) await phone.waitForTimeout(50);
    const late = held.filter(item => item.page === phone);
    assert.ok(late.length > 0, "the page asks for the chat list");
    await phone.getByRole("button", { name: "Back to the standard" }).click();
    await becomes(phone, "#93c5fd", "the standard again");
    assert.equal(await page(), "#171326");
    await saved(3);
    assert.equal(saves[2], null);
    // The copy goes when the answer of the save is there, a moment after the server got it.
    const noCopy = () => phone.waitForFunction(() => localStorage.getItem("parlor-room-colors") === null);
    await noCopy();
    const waiting = held;
    held = null;
    for (const { route, color: old } of waiting) await route.fulfill({ json: { site: { name: "Example site", color: old }, sessions: [room] } });
    assert.equal(late[0].color, "#ffff00");
    await phone.waitForTimeout(300);
    assert.equal(await main(phone), "#93c5fd", "a late answer changes nothing");
    await noCopy();

    // A bad value of the server is the standard.
    color = "url(x)";
    await phone.reload();
    await becomes(phone, "#93c5fd", "a bad value");

    // A set with shades of its own has more than the others: its own head, its own drawing. Nothing of it stays behind.
    const extra = () => phone.evaluate(() => {
      const { dataset, style } = document.documentElement;
      return [style.getPropertyValue("--header"), dataset.colors, document.querySelector('meta[name="theme-color"]').content];
    });
    await openSettings(phone);
    await phone.locator(".color-set", { hasText: "Charcoal" }).click();
    await becomes(phone, "#6ea8ec", "charcoal");
    assert.deepEqual(await extra(), ["#0b0b0b", "charcoal", "#0b0b0b"]);
    await saved(4);
    // The copy comes with the answer of the save, a moment after the server got it.
    await phone.waitForFunction(() => JSON.parse(localStorage.getItem("parlor-room-colors"))?.choice === "charcoal");
    answers = false;
    await phone.reload();
    assert.deepEqual((await extra()).slice(0, 2), ["#0b0b0b", "charcoal"], "the copy of this browser");
    answers = true;
    await phone.reload();
    await openSettings(phone);
    await phone.getByRole("button", { name: "Back to the standard" }).click();
    await becomes(phone, "#93c5fd", "the standard after charcoal");
    assert.deepEqual(await extra(), ["", "blue", "#211b34"]);
    await saved(5);
    await noCopy();

    // Shades that the person only looks at while the save of a set is on its way are shown and never saved.
    const copyIs = (page, choice) => page.waitForFunction(
      wanted => JSON.parse(localStorage.getItem("parlor-room-colors"))?.choice === wanted, choice, { timeout: 15000 });
    heldSaves = [];
    await phone.locator(".color-set", { hasText: "Warm" }).click();
    await saved(6);
    for (const shade of ["#ffcc00", "#00ff00", "#ffff00"]) {
      // The picker sends "input" for each shade, and "change" only when the person accepts one.
      await phone.locator("#own-color").evaluate((node, value) => {
        node.value = value;
        node.dispatchEvent(new Event("input", { bubbles: true }));
      }, shade);
    }
    await becomes(phone, "#ffff00", "the preview");
    const waitingSaves = heldSaves;
    heldSaves = null;
    for (const store of waitingSaves) await store();
    await copyIs(phone, "warm");
    await copyIs(desktop, "warm");
    await becomes(desktop, "#9a3f12", "the set on the second device");
    assert.equal(await main(phone), "#ffff00", "the preview stays while the picker is open");
    assert.deepEqual(saves.slice(5), ["warm"], "no preview is saved");

    // Only the shade that the person accepts follows the set.
    await phone.locator("#own-color").fill("#00ffff");
    await copyIs(phone, "#00ffff");
    await copyIs(desktop, "#00ffff");
    await phone.reload();
    await becomes(phone, "#00ffff", "the accepted shade after a reload");
    assert.deepEqual(saves.slice(5), ["warm", "#00ffff"]);
    assert.deepEqual([...phone.errors, ...desktop.errors], []);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
