const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Enough of a DOM for the page's scripts and for a first draw by the vendored Preact.
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.dataset = {}; this.className = ''; this.listeners = {}; this.parentNode = null;
    this.onclick = null; // Preact looks for this name to know that "click" is an event.
  }
  set textContent(text) { this.children = [String(text)]; }
  get textContent() { return this.children.map(child => typeof child === 'string' ? child : child.textContent).join(''); }
  get childNodes() { return this.children; }
  get firstChild() { return this.children[0] ?? null; }
  get nextSibling() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] ?? null; }
  append(...children) {
    for (const child of children) { if (typeof child !== 'string') child.parentNode = this; this.children.push(child); }
  }
  appendChild(child) { this.append(child); return child; }
  prepend(child) { child.parentNode = this; this.children.unshift(child); }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  setAttribute(key, value) {
    if (key === 'class') this.className = value;
    else if (key.startsWith('data-')) this.dataset[key.slice(5).replace(/-(.)/g, (_, letter) => letter.toUpperCase())] = value;
    else this[key] = value;
  }
  addEventListener(type, listener) { this.listeners[type] = listener; }
  matches(selector) {
    const [tag, ...classes] = selector.split('.');
    return (!tag || tag === this.tag) && classes.every(name => this.className.split(' ').includes(name));
  }
  closest(selector) {
    if (selector.includes(',')) return selector.split(',').map(part => this.closest(part.trim())).find(Boolean);
    const parts = selector.split(' ');
    for (let node = this; node; node = node.parentNode) {
      if (!node.matches(parts.at(-1))) continue;
      let parent = node.parentNode;
      let index = parts.length - 2;
      while (parent && index >= 0) { if (parent.matches(parts[index])) index--; parent = parent.parentNode; }
      if (index < 0) return node;
    }
    return null;
  }
  querySelectorAll(selector) {
    return this.children.filter(child => typeof child !== 'string').flatMap(child =>
      [...(child.closest(selector) === child ? [child] : []), ...child.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
}
const web = path.join(__dirname, '../parlor_room/web');
const { css: pageCss, declarations, moduleScript } = require('./web_source.js');
// APP_SOURCE names a single baseline script to check instead of the page's modules.
const baseline = process.env.APP_SOURCE && fs.readFileSync(process.env.APP_SOURCE, 'utf8');
const events = new Node('section');
const timers = [];
const selection = { ranges: [], removeAllRanges() { this.ranges = []; }, addRange(range) { this.ranges.push(range); } };
const env = vm.createContext({
  document: { createElement: tag => new Node(tag), documentElement: new Node('html'),
    createTextNode: text => { const node = new Node('#text'); node.textContent = text; return node; },
    createRange: () => ({ selectNodeContents(node) { this.node = node; } }) },
  window: {}, navigator: {}, events, conversationHistory: { scrollHeight: 100, scrollTop: 0, clientHeight: 100 },
  getSelection: () => selection, setTimeout: callback => timers.push(callback),
});
// The vendored module as a script: its exports become globals of the context, as the imports are in the page.
vm.runInContext(`(() => {${fs.readFileSync(path.join(web, 'vendor/preact-htm.js'), 'utf8').replace(/export\s*\{([^}]*)\};?\s*$/,
  (_, names) => `Object.assign(globalThis, {${names.replace(/(\w+) as (\w+)/g, '$2: $1')}});`)}})();`, env);
for (const name of ['lib/markdown.js', 'messages/transcript-view.js', 'messages/receipt.js', 'messages/bubble.js', 'messages/row.js', 'messages/rows.js']) {
  vm.runInContext(fs.readFileSync(path.join(web, name), 'utf8').replace(/^import .*;$/gm, '').replaceAll('export ', ''), env);
  if (name === 'lib/markdown.js') vm.runInContext('const showToolSteps = false;', env);
}
env.sendAgain = () => {};
vm.runInContext(moduleScript('messages/ui-outbox.js'), env);
vm.runInContext(declarations(['renderEvents', 'copyReply', 'initReplyActions', ...(baseline ? [] : ['sameTranscriptEvent'])], baseline || undefined), env);
vm.runInContext("let displayedActivity = null;", env);
env.initReplyActions();
const codeText = '  const sample = "<tag>";\n\n  sample();';
const fixture = `A reply with \`inline\` code.\n\n\`\`\`js\n${codeText}\n\`\`\`\n\n~~~\nsecond\n~~~\n\n\`\`\`\n\`\`\`\n\n| Name | State |\n| --- | --- |\n| Sample | Ready |`;
const state = { events: ['claude', 'codex', 'gemini'].map(provider =>
  ({ provider, kind: 'message', role: 'assistant', text: fixture })) };
env.renderEvents(state);
assert.equal(events.querySelectorAll('.code-bar').length, 9, 'one bar per fenced reply block, including an empty block');
assert.equal(events.querySelectorAll('table').length, 3, 'tables render for every provider');
assert.equal(events.querySelector('th').textContent, 'Name');
assert.equal(events.querySelector('td').textContent, 'Sample');
for (const pre of events.querySelectorAll('pre')) {
  assert.equal(pre.children[0].className, 'code-bar', 'bar precedes code');
  assert.equal(pre.querySelector('button').textContent, 'Copy');
  assert.equal(pre.querySelector('button').type, 'button');
}
const button = events.querySelector('.code-copy');
const code = events.querySelector('pre code');
// The button acts by itself. A baseline script listens on the conversation instead.
function click(target) {
  const owner = target.listeners.click ? target : events;
  owner.listeners.click.call(owner, { type: 'click', target, currentTarget: owner });
}
// On a phone the bar takes no space until a tap puts show-actions on the message (or the focus is in it). The tap itself
// is in test_transcript_browser.js.
function checkPhoneBar(css) {
  const phone = [];
  const wide = css.replace(/\/\*[\s\S]*?\*\//g, '').replace(/@media \(max-width: 44rem\) \{((?:[^{}]*\{[^{}]*\})*)\s*\}/g,
    (_, body) => { phone.push(body); return ''; });
  const rulesFor = (text, name) => [...text.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .map(([, selector, body]) => ({ selector: selector.trim(), body: body.trim() })).filter(rule => rule.selector.includes(name));
  const hides = /display:\s*none|visibility:\s*hidden/;
  const hiding = rulesFor(phone.join('\n'), '.code-bar').filter(rule => hides.test(rule.body));
  assert.deepEqual(hiding, [{
    selector: '.events .message:not(.show-actions):not(:focus-within) .code-bar', body: 'display: none;',
  }], 'before the tap the bar takes no space, and after it nothing hides the bar');
  const target = rulesFor(phone.join('\n'), '.code-copy').map(rule => rule.body).join('\n');
  assert.match(target, /min-height:\s*44px/);
  assert.match(target, /min-width:\s*44px/);
  // On a desktop the bar is always there.
  assert.deepEqual(rulesFor(wide, '.code-bar').filter(rule => hides.test(rule.body)), []);
  assert(rulesFor(wide, '.code-bar').some(rule => /display:\s*flex/.test(rule.body)));
}
async function check() {
  let copied;
  env.navigator.clipboard = { writeText: async text => { copied = text; } };
  click(button);
  await Promise.resolve();
  assert.equal(copied, codeText, 'copy only code, with whitespace and literal markup');
  assert.equal(button.dataset.done, 'true');
  timers.pop()();
  assert.equal(button.dataset.done, undefined);
  click(events.querySelectorAll('.code-copy')[2]);
  await Promise.resolve();
  assert.equal(copied, '', 'an empty block copies no surrounding text');
  env.navigator.clipboard = { writeText: async () => { throw new Error('denied'); } };
  click(button);
  await Promise.resolve();
  assert.equal(selection.ranges[0].node, code, 'denial selects only code');
  delete env.navigator.clipboard;
  click(button);
  assert.equal(selection.ranges[0].node, code, 'missing clipboard selects only code');
  assert.equal(events.querySelector('.reply-actions'), null, 'per-message Play and Copy buttons are removed');
  assert.equal(events.querySelector('.reply-copy'), null, 'per-message Copy button is removed');
  assert.equal(events.querySelector('.reply-speak'), null, 'per-message Play button is removed');
  env.renderEvents(state);
  assert.equal(events.querySelectorAll('.code-bar').length, 9, 'redraw does not duplicate bars');
  env.renderEvents({ events: [{ kind: 'message', role: 'assistant', text: 'Just `inline` code.' }] });
  assert.equal(events.querySelectorAll('.code-bar').length, 0, 'inline code gets no bar');
  const css = pageCss();
  assert.match(css, /\.markdown table\s*\{[^}]*width:\s*100%/);
  assert.match(css, /\.markdown-table\s*\{[^}]*overflow-x:\s*auto/);
  assert.match(css, /\.code-bar\s*\{[^}]*justify-content:\s*flex-start/);
  assert.match(css, /\.code-copy\s*\{[^}]*min-height:\s*44px/);
  assert.doesNotMatch(css, /\.reply-actions\b/);
  checkPhoneBar(css);
  console.log('Code bars, exact block copy, clipboard fallbacks, redraw, removed reply actions, and tables: PASS');
}
check().catch(error => { console.error(error); process.exitCode = 1; });
