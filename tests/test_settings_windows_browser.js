const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const pageHtml = `<!doctype html><link rel="stylesheet" href="/settings/settings.css">
<button id="open-menu">More</button><button id="rail-settings" aria-controls="settings-dialog">Settings</button>
<dialog id="text-size-dialog"></dialog><dialog id="theme-dialog"></dialog>
<script type="module">
import { provide } from '/core/slots.js';
import { setMe, me } from '/core/me.js';
import { getState } from '/core/store.js';
import { html } from '/vendor/preact-htm.js';
import { mountSettings, mountDisplayDialogs } from '/settings/dialogs.js';
function First() { return html\`<h3>First section</h3><p>Body text</p><div class="color-sets"><label class="color-set"><span class="color-pair"></span><span class="color-name">Soft blue</span></label></div><input aria-label="Draft" />\`; }
function Second() { return html\`<h3>Another section</h3><p>Second content</p>\`; }
provide('settings', {id:'first', component:First});
provide('settings', {id:'second', component:Second});
mountDisplayDialogs(); mountSettings();
window.poll = () => setMe({...me(getState())});
</script>`;

test("settings sections keep their content through selection and updates", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1180, height: 820 }, hasTouch: true });
    await page.route('http://localhost/**', route => {
      const pathname = new URL(route.request().url()).pathname;
      return pathname === '/' ? route.fulfill({ contentType: 'text/html', body: pageHtml }) : serveApp(route, pathname);
    });
    await page.goto('http://localhost/');
    await page.locator('#rail-settings').click();
    const dialog = page.locator('#settings-dialog');
    await page.getByRole('button', { name: 'First section' }).waitFor();
    assert.equal(await dialog.evaluate(node => node.matches(':modal')), true);
    const first = page.getByRole('button', { name: 'First section' });
    const second = page.getByRole('button', { name: 'Another section' });
    const size = await first.boundingBox();
    assert.ok(size.width >= 44 && size.height >= 44);
    const bounds = await dialog.boundingBox();
    assert.equal(bounds.width, 860);
    assert.equal(bounds.height, 600);
    assert.equal(await first.evaluate(node => getComputedStyle(node).fontSize), '14px');
    await page.evaluate(() => { document.documentElement.style.fontSize = '150%'; });
    const large = await dialog.boundingBox();
    assert.ok(large.width <= 1180 && large.height <= 820);
    await page.evaluate(() => { document.documentElement.style.fontSize = ''; });
    await page.getByLabel('Draft').fill('kept draft');
    await page.getByLabel('Draft').evaluate(node => window.draftNode = node);
    await second.click();
    await page.evaluate(() => window.poll());
    assert.equal(await second.getAttribute('aria-current'), 'true');
    await first.click();
    assert.equal(await page.getByLabel('Draft').inputValue(), 'kept draft');
    assert.equal(await page.getByLabel('Draft').evaluate(node => node === window.draftNode), true);
    await page.evaluate(() => {
      const nested = document.createElement('dialog');
      nested.id = 'nested';
      nested.textContent = 'Question';
      document.body.append(nested);
      nested.showModal();
    });
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => !document.querySelector('#nested').open);
    assert.equal(await dialog.evaluate(node => node.open), true);
    await page.keyboard.press('Escape');
    assert.equal(await dialog.evaluate(node => node.open), false);
    await page.waitForFunction(() => document.activeElement.id === 'rail-settings');
  } finally { await browser.close(); }
});

const devicesPageHtml = pageHtml
  .replace('<link rel="stylesheet" href="/settings/settings.css">',
    '<link rel="stylesheet" href="/settings/settings.css"><link rel="stylesheet" href="/access/devices.css">')
  .replace("function First()", `import { DevicesSetting } from '/access/devices.js';
provide('settings', {id:'devices', order:50, component:DevicesSetting});
window.setPerson = setMe;
function First()`);

test("sign out confirmation keeps one question and restores focus on wide and phone", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const width of [1180, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 820 } });
      await page.route('http://localhost/**', route => {
        const pathname = new URL(route.request().url()).pathname;
        return pathname === '/' ? route.fulfill({ contentType: 'text/html', body: devicesPageHtml }) : serveApp(route, pathname);
      });
      await page.goto('http://localhost/');
      await page.locator('#rail-settings').click();
      if (width > 700) await page.getByRole('button', { name: 'Devices', exact: true }).click();
      const here = page.locator('#settings-dialog .dv').first();
      const opener = here.getByRole('button', { name: 'Sign out', exact: true });
      await opener.click();
      assert.equal(await page.locator('dialog.desktop-question').count(), 0);
      assert.equal(await page.locator('#settings-dialog .ask').count(), 1);
      const cancel = here.locator('.ask').getByRole('button', { name: 'Cancel', exact: true });
      await cancel.waitFor();
      assert.equal(await cancel.evaluate(node => node === document.activeElement), true);
      if (width > 700) {
        await page.keyboard.press('Escape');
        assert.equal(await page.locator('#settings-dialog').evaluate(node => node.open), true);
      } else await cancel.click();
      await cancel.waitFor({ state: 'detached' });
      assert.equal(await opener.evaluate(node => node === document.activeElement), true);
      await page.close();
    }
  } finally { await browser.close(); }
});

// The person of three boxes, each with one Rename: one in use with a short name and the "You are here" pill, one whose
// name is one long word with no room to break, and one of a short name. A box takes the name of its passkey. All
// people, devices and passkeys here are invented.
const devicesMe = {
  account: "kite", label: "Kite", role: "viewer", revision: 1, capabilities: ["read"], mail: [], mode: "passkey",
  devices: [
    { id: "d-here", issued: 1764763200, last_used_day: "2026-06-15", kind: "computer", passkey: "p1", this_device: true },
    { id: "d-long", issued: 1764763200, last_used_day: "2026-06-14", kind: "phone", passkey: "p2" },
    { id: "d-short", issued: 1764763200, last_used_day: "2026-06-13", kind: "tablet", passkey: "p3" },
  ],
  passkeys: [
    { id: "p1", label: "Desk", syncs: true, last_used_day: "2026-06-15", kind: "computer", this: true },
    { id: "p2", label: "Gardenlaptop".repeat(6), syncs: false, last_used_day: "2026-06-14", kind: "phone", this: false },
    { id: "p3", label: "My tablet", syncs: false, last_used_day: "2026-06-13", kind: "tablet", this: false },
  ],
};

test("Rename keeps one place in every box at 320, 390 and 1180 px, and nothing scrolls sideways", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const width of [320, 390, 1180]) {
      const page = await browser.newPage({ viewport: { width, height: 820 } });
      await page.route('http://localhost/**', route => {
        const pathname = new URL(route.request().url()).pathname;
        // Opening Settings in passkey mode asks the server for the person: the section listens for "settings-open"
        // (access/devices.js) and asks again, since another device can have made or removed a passkey. The answer here
        // is a 404, which core/me.js takes for a route the server has not; the person set below then stands. Nothing
        // else is asked: this person is no owner, and "Add a device" asks only on a press.
        if (pathname === '/api/me') return route.fulfill({ status: 404, json: { error: "none" } });
        return pathname === '/' ? route.fulfill({ contentType: 'text/html', body: devicesPageHtml }) : serveApp(route, pathname);
      });
      await page.goto('http://localhost/');
      // The person is set before the sheet opens, so that the first draw of the section draws these boxes.
      await page.waitForFunction(() => typeof window.setPerson === 'function');
      await page.evaluate(value => window.setPerson(value), devicesMe);
      await page.locator('#rail-settings').click();
      if (width > 700) await page.getByRole('button', { name: 'Devices', exact: true }).click();
      const dialog = page.locator('#settings-dialog');
      const boxes = dialog.locator('.dv');
      await boxes.nth(2).waitFor();
      assert.equal(await boxes.count(), 3, `${width} px: three boxes`);
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), `${width} px: nothing scrolls sideways`);
      const ends = [];
      for (const [index, place] of [[0, 'a short name with You are here'], [1, 'a long name'], [2, 'a short name']]) {
        const box = boxes.nth(index);
        const line = box.locator('.nm');
        const name = line.locator('.nm-name');
        const rename = box.getByRole('button', { name: 'Rename', exact: true });
        assert.equal(await rename.count(), 1, `${width} px, ${place}: one Rename`);
        const drawn = await Promise.all([name.boundingBox(), rename.boundingBox(), line.boundingBox()]);
        assert.ok(drawn.every(Boolean), `${width} px, ${place}: the name, the line and Rename are all drawn`);
        const [text, button, row] = drawn;
        assert.ok(text.x < button.x, `${width} px, ${place}: the name stands before Rename`);
        assert.ok(button.y < text.y + text.height && button.y + button.height > text.y,
          `${width} px, ${place}: Rename shares the one line of the name, and takes no line of its own`);
        // How far Rename stands from the end of the line of its own box.
        const flush = button.x + button.width - row.x - row.width;
        ends.push(flush);
        assert.ok(Math.abs(flush) <= 1, `${width} px, ${place}: Rename stands at the end of that line: ${flush}`);
        assert.ok(button.x >= 0 && button.x + button.width <= width, `${width} px, ${place}: Rename is in the page`);
      }
      assert.ok(Math.max(...ends) - Math.min(...ends) <= 1,
        `${width} px: Rename keeps one place in every box, whatever the name holds: ${ends}`);
      await page.close();
    }
  } finally { await browser.close(); }
});

// The label "You are here" is one piece at a phone width. The person is the one of the test above with a longer name on
// the device in use, so that the label cannot stand beside it at either width and has to go whole to the line below.
// One table of the three boxes: the box in use with the label, a box of a long name, and a box of a short name. At each
// of the two widths the words of the label stand on one line, the whole of it stands below the name and inside the name
// line, Rename keeps the right of its box, and neither the page nor the sheet grows past the window. All people,
// devices and passkeys here are invented.
const longName = {
  ...devicesMe,
  passkeys: devicesMe.passkeys.map(item => (item.id === "p1" ? { ...item, label: "KitchenTablet" } : item)),
};

test("the You are here label stays in one piece at 320 and 390 px", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const [width, place] of [[320, "a small phone"], [390, "a phone"]]) {
      const page = await browser.newPage({ viewport: { width, height: 820 } });
      await page.route('http://localhost/**', route => {
        const pathname = new URL(route.request().url()).pathname;
        // As in the test above: the ask for the person meets a 404, and the person set below stands.
        if (pathname === '/api/me') return route.fulfill({ status: 404, json: { error: "none" } });
        return pathname === '/' ? route.fulfill({ contentType: 'text/html', body: devicesPageHtml }) : serveApp(route, pathname);
      });
      await page.goto('http://localhost/');
      await page.waitForFunction(() => typeof window.setPerson === 'function');
      await page.evaluate(value => window.setPerson(value), longName);
      await page.locator('#rail-settings').click();
      const boxes = page.locator('#settings-dialog .dv');
      await boxes.nth(0).locator('.nm .pill').waitFor();
      const room = await page.evaluate(() => {
        const sheet = document.querySelector("#settings-dialog");
        return { page: document.documentElement.scrollWidth, window: window.innerWidth,
          sheet: sheet.scrollWidth, sheetRoom: sheet.clientWidth };
      });
      assert.ok(room.page <= room.window, `${width} px, ${place}: the page is no wider than the window: ${room.page} of ${room.window}`);
      assert.ok(room.sheet <= room.sheetRoom, `${width} px, ${place}: the sheet holds its own width: ${room.sheet} of ${room.sheetRoom}`);
      for (const { at, what, label } of [
        { at: 0, what: "the box in use, with the label", label: true },
        { at: 1, what: "a box of a long name", label: false },
        { at: 2, what: "a box of a short name", label: false },
      ]) {
        const box = boxes.nth(at);
        const line = box.locator('.nm');
        const name = line.locator('.nm-name');
        const rename = box.getByRole('button', { name: 'Rename', exact: true });
        assert.equal(await rename.count(), 1, `${width} px, ${what}: one Rename`);
        const [button, row] = await Promise.all([rename.boundingBox(), line.boundingBox()]);
        assert.ok(button && row, `${width} px, ${what}: Rename and the name line are drawn`);
        const flush = button.x + button.width - row.x - row.width;
        assert.ok(Math.abs(flush) <= 1, `${width} px, ${what}: Rename stands at the right of the box: ${flush}`);
        const pill = box.locator('.nm .pill');
        assert.equal(await pill.count(), label ? 1 : 0, `${width} px, ${what}: the label`);
        if (!label) continue;
        // One line of words in the label, and a box of the label no taller than two lines of its own size: a label that
        // broke inside its colored box would stand twice as high. The whole of the label stands beside the name or on
        // the line below it (the width of a font decides which), and no part of it hangs past the end of the name line.
        const drawn = await name.evaluate(node => {
          const label = node.querySelector(".pill");
          const text = [...node.childNodes].find(item => item.nodeType === Node.TEXT_NODE);
          const words = document.createRange();
          words.selectNode(text);
          const marks = document.createRange();
          marks.selectNodeContents(label);
          const labelBox = label.getBoundingClientRect();
          const last = [...words.getClientRects()].pop();
          return { lines: marks.getClientRects().length, height: labelBox.height, top: labelBox.top, left: labelBox.left,
            right: labelBox.right, step: parseFloat(getComputedStyle(label).fontSize),
            under: words.getBoundingClientRect().bottom, end: last.right, lastTop: last.top };
        });
        assert.equal(drawn.lines, 1, `${width} px, ${place}: the words of the label never break inside`);
        assert.ok(drawn.height <= drawn.step * 2,
          `${width} px, ${place}: the label is one line high: ${drawn.height} of ${drawn.step * 2}`);
        const below = drawn.top >= drawn.under - 1;
        const beside = drawn.left >= drawn.end - 1 && drawn.top < drawn.under && drawn.top + drawn.height > drawn.lastTop;
        assert.ok(below || beside, `${width} px, ${place}: the label stands whole beside the name or below it: `
          + `top ${drawn.top}, left ${drawn.left}, name ends ${drawn.end} and ${drawn.under}`);
        assert.ok(drawn.right <= row.x + row.width + 1,
          `${width} px, ${place}: the label stays inside the name line: ${drawn.right} of ${row.x + row.width}`);
      }
      await page.close();
    }
  } finally { await browser.close(); }
});

test("repeated sign out presses send only one request while it is pending", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1180, height: 820 } });
    let requests = 0, release;
    const pending = new Promise(resolve => { release = resolve; });
    await page.route('http://localhost/**', async route => {
      const pathname = new URL(route.request().url()).pathname;
      if (pathname === '/api/logout') {
        requests++;
        await pending;
        return route.fulfill({ status: 503, contentType: 'application/json', body: '{}' });
      }
      return pathname === '/' ? route.fulfill({ contentType: 'text/html', body: devicesPageHtml }) : serveApp(route, pathname);
    });
    await page.goto('http://localhost/');
    await page.locator('#rail-settings').click();
    await page.getByRole('button', { name: 'Devices', exact: true }).click();
    const here = page.locator('#settings-dialog .dv').first();
    await here.getByRole('button', { name: 'Sign out', exact: true }).click();
    const confirm = here.locator('.ask').getByRole('button', { name: 'Sign out', exact: true });
    await confirm.click();
    // The button says aria-disabled now; `force` sends the second press all the same.
    await confirm.click({ force: true });
    release();
    await here.getByText('Could not sign out. This device may still be signed in. Try again.').first().waitFor();
    assert.equal(await confirm.evaluate(node => node === document.activeElement), true);
    assert.equal(requests, 1);
  } finally { await browser.close(); }
});

test("settings preserves slot content when the viewport crosses the breakpoint", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 820 } });
    await page.route('http://localhost/**', route => {
      const pathname = new URL(route.request().url()).pathname;
      return pathname === '/' ? route.fulfill({ contentType: 'text/html', body: pageHtml }) : serveApp(route, pathname);
    });
    await page.goto('http://localhost/');
    await page.locator('#rail-settings').click();
    await page.getByLabel('Draft').fill('still here');
    await page.getByLabel('Draft').evaluate(node => window.draftNode = node);
    assert.equal(await page.locator('.settings-nav').count(), 0);
    assert.equal(await page.getByLabel('Close settings').count(), 0);
    await page.setViewportSize({ width: 1180, height: 820 });
    await page.getByRole('button', { name: 'Another section' }).click();
    await page.getByRole('button', { name: 'First section' }).click();
    assert.equal(await page.getByLabel('Draft').evaluate(node => node === window.draftNode), true);
    assert.equal(await page.getByLabel('Draft').inputValue(), 'still here');
    await page.setViewportSize({ width: 390, height: 820 });
    await page.waitForFunction(() => !document.querySelector('.settings-nav'));
    assert.equal(await page.getByLabel('Draft').inputValue(), 'still here');
  } finally { await browser.close(); }
});


test("device link uses a modal on wide pages and stays inline on phones", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const fixture = 'https://example.invalid/#fake';
  const replacement = 'https://example.invalid/#replacement';
  const html = pageHtml.replace("function First()", `import { LinkOnce } from '/access/link-once.js';
function Device() { return html\`<h3>Devices</h3><\${LinkOnce} className="device-add" label="Add a device"
  path="/synthetic-link" body=\${{}} words="test" ready="Ready" hint="Once" over="Expired" refused=\${() => 'Failed'} />\`; }
provide('settings', {id:'devices', component:Device});
function First()`);
  try {
    for (const width of [1180, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 820 }, hasTouch: true });
      let requests = 0;
      await page.route('http://localhost/**', route => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/synthetic-link') {
          requests++;
          assert.equal(route.request().method(), 'POST');
          assert.deepEqual(route.request().postDataJSON(), {});
          return requests === 2
            ? route.fulfill({ status: 403, json: {} })
            : route.fulfill({ json: { link: requests > 2 ? replacement : fixture, seconds: 3 } });
        }
        return path === '/' ? route.fulfill({ contentType: 'text/html', body: html }) : serveApp(route, path);
      });
      await page.goto('http://localhost/');
      await page.locator('#rail-settings').click();
      if (width > 700) await page.getByRole('button', { name: 'Devices', exact: true }).click();
      const add = page.getByRole('button', { name: 'Add a device', exact: true });
      await add.click();
      await page.locator('.device-add code').waitFor();
      const modal = page.locator('.device-link-window');
      assert.equal(await modal.count(), width > 700 ? 1 : 0);
      if (width > 700) {
        assert.equal(await modal.evaluate(node => node.matches(':modal')), true);
        await page.evaluate(() => { navigator.clipboard.writeText = async value => { window.copied = value; }; });
        await modal.getByRole('button', { name: 'Copy' }).click();
        assert.equal(await page.evaluate(() => window.copied === 'https://example.invalid/#fake'), true);
        await page.evaluate(() => { navigator.clipboard.writeText = async () => { throw new Error('unavailable'); }; });
        await modal.getByRole('button', { name: 'Copy' }).click();
        assert.equal(await modal.getByRole('status').textContent(), 'The link is selected. Copy it from here.');
        assert.equal(await page.evaluate(() => getSelection().toString() === 'https://example.invalid/#fake'), true);
        await page.keyboard.press('Escape');
        await modal.waitFor({ state: 'detached' });
        await page.waitForFunction(() => document.activeElement.textContent === 'Add a device');
        assert.equal(await page.locator('#settings-dialog').evaluate(node => node.open), true);
        assert.equal(await page.locator('.device-add code').count(), 0);
        const show = page.getByRole('button', { name: 'Show current link' });
        await show.click();
        await modal.waitFor();
        assert.equal(requests, 1);
        await page.keyboard.press('Escape');
        await page.waitForFunction(() => document.activeElement.textContent === 'Show current link');
        await add.click();
        await page.getByText('Failed', { exact: true }).waitFor();
        assert.equal(requests, 2);
        await show.click();
        await modal.waitFor();
        assert.equal(await modal.locator('code').textContent(), fixture);
        assert.equal(requests, 2);
        await page.keyboard.press('Escape');
        await add.click();
        await modal.waitFor();
        assert.equal(requests, 3);
        assert.equal(await modal.locator('code').textContent(), replacement);
        await page.waitForFunction(() => !document.querySelector('.device-link-window'), null, { timeout: 4000 });
        assert.equal(await page.locator('#settings-dialog').evaluate(node => node.open), true);
        assert.equal(await add.evaluate(node => node === document.activeElement), true);
        await add.click();
        await modal.waitFor();
        await page.locator('#settings-dialog').evaluate(node => node.close());
        await page.waitForFunction(() => !document.querySelector('.device-link-window'));
        await page.locator('#open-menu').focus();
        await page.evaluate(() => new Promise(resolve => setTimeout(resolve, 50)));
        assert.equal(await page.locator('#open-menu').evaluate(node => node === document.activeElement), true);
      } else {
        assert.equal(await page.locator('.device-add code').count(), 1);
      }
      await page.locator('#settings-dialog').evaluate(node => node.close());
      await page.waitForFunction(() => !document.querySelector('.device-add code'));
      await page.close();
    }
  } finally { await browser.close(); }
});

test("wide settings text scales and color labels fit", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1180, height: 820 } });
    await page.route('http://localhost/**', route => {
      const pathname = new URL(route.request().url()).pathname;
      return pathname === '/' ? route.fulfill({ contentType: 'text/html', body: pageHtml }) : serveApp(route, pathname);
    });
    await page.goto('http://localhost/');
    await page.locator('#rail-settings').click();
    const body = page.getByText('Body text');
    const label = page.locator('.color-name');
    assert.equal(await body.evaluate(node => getComputedStyle(node).fontSize), '14px');
    await page.evaluate(() => { document.documentElement.style.fontSize = '150%'; });
    assert.equal(await body.evaluate(node => getComputedStyle(node).fontSize), '21px');
    assert.equal(await label.evaluate(node => {
      const text = node.getBoundingClientRect(), row = node.parentElement.getBoundingClientRect();
      return getComputedStyle(node).whiteSpace === 'nowrap' && text.right <= row.right && text.left >= row.left;
    }), true);
  } finally { await browser.close(); }
});

// The ways out of each window of the real page. A phone held sideways is wider than the wide page begins, and still has
// the select and Done of a phone.
const SCREENS = [["an upright phone", 390, 844, true], ["a phone held sideways", 932, 430, true],
  ["a small phone held sideways", 844, 390, true], ["a computer", 1280, 800, false]];
const WINDOWS = [["text-size", [["large", "Large"], ["small", "Small"], ["standard", "Standard"]]],
  ["theme", [["dark", "Dark"], ["light", "Light"], ["system", "System"]]]];

for (const [where, width, height, phone] of SCREENS) {
  test(`on ${where}, ${width} x ${height}, every window of the settings can be closed`, async () => {
    const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
    try {
      const page = await browser.newPage({ viewport: { width, height }, hasTouch: phone, isMobile: phone });
      await page.addInitScript(() => {
        window.EventSource = class extends EventTarget {
          constructor() { super(); window.testStream = this; }
          close() {}
        };
      });
      await page.route("http://localhost/**", route => {
        const file = new URL(route.request().url()).pathname;
        if (file === "/api/sessions") {
          return route.fulfill({ json: { site: {}, sessions: [{ id: "demo", label: "Demo chat", provider: "codex" }] } });
        }
        return serveApp(route, file);
      });
      await page.goto("http://localhost/#s=demo");
      await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
      await page.evaluate(() => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(
        { status: "Ready", send: true, generation: "demo", events: [], pending: [] }) })));
      const press = (x, y) => phone ? page.touchscreen.tap(x, y) : page.mouse.click(x, y);
      const closed = id => page.waitForFunction(name => !document.getElementById(name).open, id);

      await page.locator("#open-menu").click();
      await page.locator("#open-details").click();
      await page.locator("#details-dialog[open]").waitFor();
      await page.locator("#details-dialog form button").click();
      await closed("details-dialog");

      if (phone) await page.locator("#open-sessions").click();
      await page.locator("#rail-settings").click();
      for (const [name, choices] of WINDOWS) {
        const id = `${name}-dialog`;
        const dialog = page.locator(`#${id}`);
        const done = dialog.getByRole("button", { name: "Done", exact: true });
        const ways = [
          ["Done", () => done.click()],
          ["a press beside it", () => press(4, 4)],
          ["Escape", () => page.keyboard.press("Escape")],
        ].filter(([way]) => phone || way !== "Done");
        for (const [index, [way, leave]] of ways.entries()) {
          const words = `${where}, ${name}, ${way}`;
          await page.locator(`#open-${name}`).click();
          await dialog.and(page.locator("[open]")).waitFor();
          const [value, label] = choices[index];
          if (phone) await dialog.locator("select").selectOption(value);
          else await dialog.getByRole("radio", { name: label, exact: true }).click();

          const box = await dialog.boundingBox();
          assert.ok(box.x > 4 && box.y > 4, `${words}: there is page beside the window: ${JSON.stringify(box)}`);
          assert.equal(await done.isVisible(), phone, `${words}: Done is for a phone`);
          if (phone) {
            const button = await done.boundingBox();
            assert.ok(button.y >= box.y && button.y + button.height <= Math.min(height, box.y + box.height),
              `${words}: Done is in sight: ${JSON.stringify([button, box])}`);
          }

          // A tap becomes a click a moment later. This listener comes after the one of the page, so the page has answered.
          await dialog.evaluate(node => {
            window.pressed = null;
            node.addEventListener("click", event => { window.pressed = event.target.id; }, { once: true });
          });
          // Beside the title, for a tap close to a control goes to that control.
          await press(box.x + 6, box.y + 20);
          await page.waitForFunction(() => window.pressed !== null);
          assert.equal(await page.evaluate(() => window.pressed), id, `${words}: the press lands on the padding`);
          assert.equal(await dialog.evaluate(node => node.open), true, `${words}: a press on the padding closes nothing`);

          await leave();
          await closed(id);
          assert.equal(await dialog.locator("select").inputValue(), value, `${words}: the choice stays`);
          if (name === "text-size") assert.equal(await page.evaluate(() => document.documentElement.dataset.textSize), value, words);
          assert.equal(await page.locator("#settings-dialog").evaluate(node => node.open), true, `${words}: Settings stays open`);
        }
      }
      await page.locator("#settings-dialog :is(.settings-close, .desktop-window-close) button:visible").click();
      await closed("settings-dialog");
    } finally { await browser.close(); }
  });
}

test("the chat list opens Settings and each dialog returns focus to its button", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  const sessions = Array.from({ length: 40 }, (_, i) => ({ id: `demo-${i}`, label: `Chat ${i}`, provider: "codex" }));
  try {
    for (const [width, hash] of [[1180, ""], [390, ""], [390, "#s=demo-0"], [1180, "#s=demo-0"]]) {
      const page = await browser.newPage({ viewport: { width, height: 740 }, hasTouch: width === 390 });
      await page.addInitScript(() => { window.EventSource = class extends EventTarget { close() {} }; });
      await page.route("http://localhost/**", route => {
        const file = new URL(route.request().url()).pathname;
        if (file === "/api/sessions") return route.fulfill({ json: { site: {}, sessions } });
        return serveApp(route, file);
      });
      await page.goto(`http://localhost/${hash}`);
      await page.locator("#session-list [data-session]").first().waitFor({ state: "attached" });
      if (!hash) await page.locator(".workspace[data-fresh]").waitFor();
      await page.locator("#open-menu").click();
      await page.locator("#open-details").waitFor();
      assert.equal(await page.getByRole("menuitem", { name: /^(Settings|Text size|Theme|Mail)$/ }).count(), 0);
      await page.keyboard.press("Escape");

      const drawer = width === 390 && hash;
      if (drawer) await page.locator("#open-sessions").click();
      const list = page.locator(drawer ? "#session-drawer" : "#session-rail");
      const gear = list.getByRole("button", { name: "Settings", exact: true });
      const before = await gear.boundingBox();
      await list.locator("[data-session]").last().scrollIntoViewIfNeeded();
      assert.deepEqual(await gear.boundingBox(), before);
      if (width === 390) assert.ok(before.height >= 44);
      // The word stays inside its button.
      if (width === 390) assert.ok(await gear.evaluate(node => node.scrollWidth <= node.clientWidth));
      await gear.click();
      const focused = node => node === document.activeElement;
      for (const id of ["text-size", "theme"]) {
        const button = page.locator(`#open-${id}`);
        await button.click();
        await page.locator(`#${id}-dialog[open]`).waitFor();
        await page.keyboard.press("Escape");
        assert.ok(await button.evaluate(focused));
      }
      await page.keyboard.press("Escape");
      assert.ok(await gear.evaluate(focused));
      await page.close();
    }
  } finally { await browser.close(); }
});
