const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { fakeDocument } = require('./test_device_prefs.js');
const { web } = require('./web_source.js');

globalThis.document = fakeDocument([['div', 'host']]);
const load = name => import(pathToFileURL(path.join(web, name)).href);

(async () => {
  const { html, render } = await load('vendor/preact-htm.js');
  const { SessionRow } = await load('sessions/chat-list.js');
  const { HostContext } = await load('hosts/index.js');
  const root = document.getElementById('host');
  const remote = { id: 'one', label: '<img src=x>', host: { label: '<b>North</b>', state: 'disconnected' } };
  const state = { connection: 'connected', status: 'Connected' };
  render(html`<${SessionRow} entry=${remote} state=${state} current=${true} />`, root);
  assert.match(root.textContent, /<img src=x>.*on <b>North<\/b>.*Not connected/s);
  assert.equal(root.all(node => ['img', 'b'].includes(node.localName)).length, 0);
  render(html`<${SessionRow} entry=${{ id: 'local', label: 'Local' }} state=${state} current=${true} />`, root);
  assert.equal(root.all(node => node.getAttribute?.('class') === 'session-host').length, 0);
  const connected = { ...remote, host: { ...remote.host, state: 'connected' } };
  render(html`<${SessionRow} entry=${connected} state=${{ ...state, connection: 'stalled' }} current=${true} />`, root);
  assert.match(root.textContent, /Not connected/);
  const rows = [connected, { id: 'two', label: '<script>Sibling</script>', host: { label: '<b>North</b>', state: 'connected' } }];
  render(html`<${HostContext} entry=${connected} entries=${rows} connection="connected" />`, root);
  assert.match(root.textContent, /Computer: <b>North<\/b>.*Read-only/s);
  assert.doesNotMatch(root.textContent, /Sibling/);
  const owner = { ...connected, host: { ...connected.host, id: 'secret-host-id', last_contact: 1760000000, clock_differs: -42 } };
  const sibling = { ...rows[1], host: { ...rows[1].host, id: 'secret-host-id' } };
  const other = { id: 'three', label: 'Other host chat', host: { id: 'different', label: owner.host.label } };
  render(html`<${HostContext} entry=${owner} entries=${[owner, sibling, other]} connection="disconnected" />`, root);
  assert.match(root.textContent, /Not connected.*Read-only.*Last contact:.*42 seconds.*<script>Sibling<\/script>/s);
  assert.doesNotMatch(root.textContent, /secret-host-id|Other host chat/);
  assert.equal(root.all(node => ['script', 'button', 'a'].includes(node.localName)).length, 0);
  render(html`<${HostContext} entry=${{ id: 'local' }} entries=${[]} connection="connected" />`, root);
  assert.equal(root.textContent, '');
  // The chosen chat, in its row and in the More menu: the computer, the stream, the status of the stream before, the word.
  for (const [host, connection, status, word] of [
    ['connected', 'connecting', undefined, 'Connecting…'],
    ['connected', 'connecting', 'Remote host disconnected', 'Connecting…'],
    ['connected', 'connected', 'Connected', 'Connected'],
    ['connected', 'connected', 'Remote host disconnected', 'Not connected'],
    ['connected', 'disconnected', 'Connected', 'Not connected'],
    ['stale', 'connecting', undefined, 'Not connected'],
  ]) {
    const entry = { ...remote, host: { ...remote.host, state: host } };
    render(html`<${SessionRow} entry=${entry} state=${{ connection, status }} current=${true} />`, root);
    const shown = root.all(node => node.getAttribute?.('class') === 'state-word')[0].textContent;
    render(html`<${HostContext} entry=${entry} entries=${[entry]} connection=${connection} streamStatus=${status} />`, root);
    const line = root.all(node => node.localName === 'p' && node.textContent.startsWith('Status: '))[0].textContent;
    assert.deepEqual([shown, line], [word, `Status: ${word}`], `${host} ${connection} ${status}`);
  }
  console.log('remote session host checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
