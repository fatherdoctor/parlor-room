const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { fakeDocument } = require('./test_device_prefs.js');
const { web } = require('./web_source.js');

globalThis.document = fakeDocument([['div', 'host'], ['section', 'history'], ['div', 'events'], ['div', 'session-status'],
  ['span', 'session-status-text'], ['span', 'status-dot'], ['span', 'working-dots'], ['span', 'working-time']]);
// What the status of the conversation needs beyond the stand-in: text that can be set, a class switch and an empty list.
const part = id => document.getElementById(id);
Object.defineProperty(part('session-status-text'), 'textContent', { value: '', writable: true });
part('session-status').classList = { toggle() {} };
part('events').querySelectorAll = () => [];
const load = name => import(pathToFileURL(path.join(web, name)).href);

(async () => {
  const { html, render } = await load('vendor/preact-htm.js');
  const { SessionRow } = await load('sessions/chat-list.js');
  const { HostContext } = await load('hosts/index.js');
  const { sessionStatus, setSessionStatus } = await load('messages/ui-messages.js');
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
  // One chat in its row, in the conversation and in the More menu. Each step has the computer, the stream and the last
  // status of the stream, then the word and the dot of the row (More has the same word), then those of the conversation.
  // The steps change one state in place, as the stream does.
  const waiting = 'Waiting for remote session';
  const away = 'Remote host disconnected';
  const chat = {};
  const drawnRow = (entry, state, current) => {
    render(html`<${SessionRow} entry=${entry} state=${state} current=${current} />`, root);
    const byClass = name => root.all(node => node.getAttribute?.('class') === name)[0];
    return [byClass('state-word').textContent, byClass('status-dot').getAttribute('data-state')];
  };
  for (const [step, host, connection, status, word, dot, text, kind] of [
    ['first stream', 'connected', 'connecting', undefined, 'Connecting…', 'connecting', 'Connecting…', 'connecting'],
    ['first wait', 'connected', 'connected', waiting, waiting, 'connecting', waiting, 'connecting'],
    ['live chat', 'connected', 'connected', 'Connected', 'Connected', 'ready', 'Connected', 'ready'],
    ['lost session', 'connected', 'connected', waiting, waiting, 'connecting', waiting, 'connecting'],
    ['silent stream', 'connected', 'stalled', waiting, 'Not connected', 'offline',
      'No recent updates. Waiting for connection…', 'offline'],
    ['restored session', 'connected', 'connected', 'Connected', 'Connected', 'ready', 'Connected', 'ready'],
    ['lost stream', 'connected', 'disconnected', 'Connected', 'Not connected', 'offline',
      'Connection lost. Reconnecting…', 'offline'],
    ['lost host', 'connected', 'connected', away, 'Not connected', 'offline', away, 'offline'],
    ['new stream', 'connected', 'connecting', away, 'Connecting…', 'connecting', 'Connecting…', 'connecting'],
    ['stale host', 'stale', 'connected', away, 'Not connected', 'offline', away, 'offline'],
    ['stale host, waiting stream', 'stale', 'connected', waiting, 'Not connected', 'offline', waiting, 'connecting'],
    ['stale host, new stream', 'stale', 'connecting', undefined, 'Not connected', 'offline', 'Connecting…', 'connecting'],
  ]) {
    const entry = { ...remote, host: { ...remote.host, state: host } };
    Object.assign(chat, { connection, status });
    assert.deepEqual(drawnRow(entry, chat, true), [word, dot], `${step}: row`);
    // A chat that is not selected has no stream. Its row reads the same status from the summary.
    if (connection === 'connected') {
      const summary = { status, working: false, pending: 0, lastActivity: null, lastReply: null };
      assert.deepEqual(drawnRow({ ...entry, summary }, undefined, false), [word, dot], `${step}: unselected row`);
    }
    setSessionStatus(...sessionStatus(chat, entry.label));
    const shown = [part('session-status-text').textContent, part('status-dot').dataset.state, part('session-status').hidden];
    assert.deepEqual(shown, [text, kind, kind === 'ready'], `${step}: conversation`);
    render(html`<${HostContext} entry=${entry} entries=${[entry]} connection=${connection} streamStatus=${status} />`, root);
    const lines = root.all(node => node.localName === 'p').map(node => node.textContent);
    assert.ok(lines.includes(`Status: ${word}`) && lines.includes('Read-only'), `${step}: More says ${lines.join(', ')}`);
  }
  console.log('remote session host checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
