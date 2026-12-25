const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const pageHtml = `<!doctype html><link rel="stylesheet" href="/settings/settings.css">
<button id="open-menu">More</button><div id="app-menu"><button id="open-settings" aria-controls="settings-dialog">Settings</button></div>
<dialog id="text-size-dialog"></dialog><dialog id="theme-dialog"></dialog>
<script type="module">
import { provide } from '/core/slots.js';
import { setMe, me } from '/core/me.js';
import { getState } from '/core/store.js';
import { html } from '/vendor/preact-htm.js';
import { mountSettings, mountDisplayDialogs } from '/settings/dialogs.js';
function First() { return html\`<h3>First section</h3><input aria-label="Draft" />\`; }
function Second() { return html\`<h3>Another section</h3><p>Second content</p>\`; }
provide('settings', {id:'first', component:First});
provide('settings', {id:'second', component:Second});
mountDisplayDialogs(); mountSettings();
window.poll = () => setMe({...me(getState())});
document.querySelector('#app-menu').addEventListener('click', () => document.querySelector('#app-menu').hidden = true);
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
    await page.locator('#open-settings').click();
    const dialog = page.locator('#settings-dialog');
    await page.getByRole('button', { name: 'First section' }).waitFor();
    assert.equal(await dialog.evaluate(node => node.matches(':modal')), true);
    const first = page.getByRole('button', { name: 'First section' });
    const second = page.getByRole('button', { name: 'Another section' });
    const size = await first.boundingBox();
    assert.ok(size.width >= 44 && size.height >= 44);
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
    await page.waitForFunction(() => document.activeElement.id === 'open-menu');
  } finally { await browser.close(); }
});

test("sign out confirmation keeps one question and restores focus on wide and phone", async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    for (const width of [1180, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 820 } });
      await page.route('http://localhost/**', route => {
        const pathname = new URL(route.request().url()).pathname;
        return pathname === '/' ? route.fulfill({ contentType: 'text/html', body: pageHtml }) : serveApp(route, pathname);
      });
      await page.goto('http://localhost/');
      await page.locator('#open-settings').click();
      if (width > 700) await page.getByRole('button', { name: 'This device', exact: true }).click();
      await page.getByRole('button', { name: 'Sign out this device' }).click();
      const question = page.locator('dialog.desktop-question');
      assert.equal(await question.count(), width > 700 ? 1 : 0);
      const cancel = page.getByRole('button', { name: 'Cancel', exact: true });
      await cancel.waitFor();
      assert.equal(await cancel.evaluate(node => node === document.activeElement), true);
      if (width > 700) {
        assert.equal(await question.evaluate(node => node.matches(':modal')), true);
        await page.keyboard.press('Escape');
        assert.equal(await page.locator('#settings-dialog').evaluate(node => node.open), true);
      } else await cancel.click();
      await page.waitForFunction(() => document.activeElement.textContent === 'Sign out this device');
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
      return pathname === '/' ? route.fulfill({ contentType: 'text/html', body: pageHtml }) : serveApp(route, pathname);
    });
    await page.goto('http://localhost/');
    await page.locator('#open-settings').click();
    await page.getByRole('button', { name: 'This device', exact: true }).click();
    await page.getByRole('button', { name: 'Sign out this device' }).click();
    const confirm = page.getByRole('button', { name: 'Sign out', exact: true });
    await confirm.click();
    await confirm.click();
    release();
    await page.getByText('Could not sign out. This device may still be signed in. Try again.').first().waitFor();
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
    await page.locator('#open-settings').click();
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
