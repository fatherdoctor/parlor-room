// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The size of the quick links in the menu: on a wide page the text of the chats above them on a row of one line, and 44 px for a finger.
// All names and addresses are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const sessions = ["Garden plan", "Release desk"].map((label, at) => ({ id: `demo${at}`, label, provider: "claude", kind: "session" }));
const quickLinks = ["Handbook", "Builds"].map(label => ({ label, url: `https://example.com/${label}` }));

// The height, the text size and the step to the next row, of the rows in sight.
const measure = page => page.evaluate(() => {
  const sizes = (rows, name) => {
    const seen = [...document.querySelectorAll(rows)].filter(node => node.checkVisibility());
    const [first, second] = seen.map(node => node.getBoundingClientRect());
    return { count: seen.length, height: first.height, step: second.top - first.top,
      text: getComputedStyle(name ? seen[0].querySelector(name) : seen[0]).fontSize };
  };
  return { chats: sizes(".session-button", ".session-name"), links: sizes(".quick-links a") };
});

for (const [view, width, height, touch] of [["a wide page", 2560, 1440, false], ["a tablet", 1180, 820, true], ["a phone", 390, 844, true]]) {
  test(`the quick links on ${view}`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const page = await browser.newPage({ viewport: { width, height }, isMobile: touch, hasTouch: touch });
      await page.route(`${origin}/**`, route => {
        const file = new URL(route.request().url()).pathname;
        return file === "/api/sessions" ? route.fulfill({ json: { sessions, site: { quickLinks } } }) : serveApp(route, file);
      });
      await page.goto(origin);
      await page.locator(".quick-links a:visible").nth(1).waitFor();
      const { chats, links } = await measure(page);
      assert.deepEqual([chats.count, links.count], [2, 2]);
      if (touch) assert.ok(links.height >= 44, `a finger has ${links.height} px`);
      else {
        assert.equal(links.height, 36);
        assert.ok(links.step < chats.step, `a link takes ${links.step} px, a chat of two lines ${chats.step} px`);
      }
      if (width > 704) assert.equal(links.text, chats.text);
    } finally {
      await browser.close();
    }
  });
}

for (const [view, width, height, touch] of [["a wide page", 2560, 1440, false], ["a tablet", 820, 1180, true], ["a phone", 390, 844, true]]) {
  test(`the fields of a new link in Settings on ${view}`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const page = await browser.newPage({ viewport: { width, height }, isMobile: touch, hasTouch: touch });
      await page.route(`${origin}/**`, route => {
        const file = new URL(route.request().url()).pathname;
        return file === "/api/sessions" ? route.fulfill({ json: { sessions, site: { quickLinks } } }) : serveApp(route, file);
      });
      await page.goto(origin);
      await page.locator(".quick-links a").nth(1).waitFor({ state: "attached" });
      if (!await page.locator("#rail-settings").isVisible()) await page.locator("#open-sessions").click();
      await page.locator("#rail-settings").click();
      if (width > 704) await page.locator("#settings-dialog").getByRole("button", { name: "Quick links", exact: true }).click();
      const [name, address, form] = await page.locator(".link-form").evaluate(node =>
        [...node.querySelectorAll("input"), node].map(item => {
          const { left, right, top } = item.getBoundingClientRect();
          return { left, right, top, text: parseFloat(getComputedStyle(item).fontSize) };
        }));
      assert.deepEqual([name.text, address.text], [16, 16], "a tablet or phone does not zoom in on a field");
      assert.ok(Math.abs(address.right - form.right) <= 1 && Math.abs(name.left - form.left) <= 1, "the fields fill the row");
      assert.equal(name.top === address.top, width > 704, "beside each other where there is room");
    } finally {
      await browser.close();
    }
  });
}
