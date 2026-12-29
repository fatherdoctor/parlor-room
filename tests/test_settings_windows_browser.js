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
