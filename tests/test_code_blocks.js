const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

class Node {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.className = ''; this.listeners = {}; }
  set textContent(text) { this.children = [String(text)]; }
  get textContent() { return this.children.map(child => typeof child === 'string' ? child : child.textContent).join(''); }
  append(...children) {
    for (const child of children) { if (typeof child !== 'string') child.parent = this; this.children.push(child); }
  }
  prepend(child) { child.parent = this; this.children.unshift(child); }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  setAttribute(key, value) { this[key] = value; }
  addEventListener(type, listener) { this.listeners[type] = listener; }
  matches(selector) {
    const [tag, ...classes] = selector.split('.');
    return (!tag || tag === this.tag) && classes.every(name => this.className.split(' ').includes(name));
  }
  closest(selector) {
    if (selector.includes(',')) return selector.split(',').map(part => this.closest(part.trim())).find(Boolean);
    const parts = selector.split(' ');
    for (let node = this; node; node = node.parent) {
      if (!node.matches(parts.at(-1))) continue;
      let parent = node.parent;
      let index = parts.length - 2;
      while (parent && index >= 0) { if (parent.matches(parts[index])) index--; parent = parent.parent; }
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
const { css: pageCss, declarations } = require('./web_source.js');
// APP_SOURCE names a single baseline script to check instead of the page's modules.
const baseline = process.env.APP_SOURCE && fs.readFileSync(process.env.APP_SOURCE, 'utf8');
const events = new Node('section');
const timers = [];
const selection = { ranges: [], removeAllRanges() { this.ranges = []; }, addRange(range) { this.ranges.push(range); } };
const env = vm.createContext({
  document: { createElement: tag => new Node(tag), documentElement: new Node('html'),
    createRange: () => ({ selectNodeContents(node) { this.node = node; } }) },
  window: {}, navigator: {}, events, conversationHistory: { scrollHeight: 100, scrollTop: 0, clientHeight: 100 },
  getSelection: () => selection, setTimeout: callback => timers.push(callback),
});
for (const name of ['markdown.js', 'transcript-view.js']) {
  vm.runInContext(fs.readFileSync(path.join(web, name), 'utf8').replace(/^import .*;$/gm, '').replaceAll('export ', ''), env);
  if (name === 'markdown.js') vm.runInContext('const showToolSteps = false;', env);
}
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
function click(target) { events.listeners.click({ target }); }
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
  env.navigator.clipboard = { writeText: async text => { copied = text; } };
  click(events.querySelector('.reply-copy'));
  await Promise.resolve();
  assert.equal(copied, fixture, 'reply Copy still preserves raw Markdown');
  delete env.navigator.clipboard;
  click(events.querySelector('.reply-copy'));
  assert.equal(selection.ranges[0].node, events.querySelector('.copy'), 'reply selection still covers the message');
  env.renderEvents(state);
  assert.equal(events.querySelectorAll('.code-bar').length, 9, 'redraw does not duplicate bars');
  env.renderEvents({ events: [{ kind: 'message', role: 'assistant', text: 'Just `inline` code.' }] });
  assert.equal(events.querySelectorAll('.code-bar').length, 0, 'inline code gets no bar');
  const css = pageCss();
  assert.match(css, /\.markdown table\s*\{[^}]*width:\s*100%/);
  assert.match(css, /\.markdown-table\s*\{[^}]*overflow-x:\s*auto/);
  assert.match(css, /\.code-bar\s*\{[^}]*justify-content:\s*flex-start/);
  assert.match(css, /\.code-copy\s*\{[^}]*min-height:\s*44px/);
  console.log('Code bars, exact block copy, clipboard fallbacks, redraw, reply copy, and tables: PASS');
}
check().catch(error => { console.error(error); process.exitCode = 1; });
