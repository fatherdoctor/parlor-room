const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Enough of a DOM for lib/markdown.js and for a first draw by the vendored Preact.
class Node {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.className = ''; this.parentNode = null; }
  set textContent(text) { this.children = [String(text)]; }
  get textContent() { return this.children.map(child => typeof child === 'string' ? child : child.textContent).join(''); }
  get childNodes() { return this.children; }
  get firstChild() { return this.children[0] ?? null; }
  get nextSibling() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] ?? null; }
  append(...children) {
    for (const child of children) { if (typeof child !== 'string') child.parentNode = this; this.children.push(child); }
  }
  appendChild(child) { this.append(child); return child; }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  // Code bars are the subject of test_code_blocks.js; here no block is found for one.
  querySelectorAll() { return []; }
  setAttribute(key, value) {
    if (key === 'class') this.className = value;
    else if (key.startsWith('data-')) this.dataset[key.slice(5).replace(/-(.)/g, (_, letter) => letter.toUpperCase())] = value;
    else this[key] = value;
  }
  addEventListener() {}
}
const createTextNode = text => { const node = new Node('#text'); node.textContent = text; return node; };
const context = vm.createContext({ URL, document: { createElement: tag => new Node(tag), createTextNode } });
const web = path.join(__dirname, '../parlor_room/web');
const script = name => fs.readFileSync(path.join(web, name), 'utf8').replace(/^import .*;$/gm, '').replaceAll('export ', '');
vm.runInContext(script('lib/markdown.js'), context);
vm.runInContext('const showToolSteps = false;', context);
if (process.env.BASELINE_APP) {
  const transcript = fs.readFileSync(process.env.BASELINE_APP, 'utf8').split('function isToolStep(')[1].split('function renderEvents(')[0];
  vm.runInContext("function textElement(tag, text, className = '') { const node = document.createElement(tag); node.textContent = text; node.className = className; return node; }", context);
  vm.runInContext('function isToolStep(' + transcript, context);
} else {
  // The vendored module as a script: its exports become globals of the context, as the imports are in the page.
  vm.runInContext(`(() => {${fs.readFileSync(path.join(web, 'vendor/preact-htm.js'), 'utf8').replace(/export\s*\{([^}]*)\};?\s*$/,
    (_, names) => `Object.assign(globalThis, {${names.replace(/(\w+) as (\w+)/g, '$2: $1')}});`)}})();`, context);
  for (const name of ['transcript-view.js', 'receipt.js', 'bubble.js', 'row.js', 'rows.js']) vm.runInContext(script(`messages/${name}`), context);
}
function descendants(node, tag) {
  return node.children.filter(child => typeof child !== 'string').flatMap(child =>
    [...(child.tag === tag ? [child] : []), ...descendants(child, tag)]);
}
const fixture = '# Heading\n\nA **bold** and *italic* reply with `inline()` and [a link](https://example.org).\n\n- First\n- Second\n\n1. One\n2. Two\n\n| Name | State |\n| --- | --- |\n| Example | Ready |\n\n```js\nconst safe = "<script>";\n```';
for (const provider of ['claude', 'codex', 'gemini']) {
  const [rendered] = context.eventRows([{ provider, kind: 'message', role: 'assistant', text: fixture }]);
  for (const tag of ['h1', 'strong', 'em', 'code', 'a', 'ul', 'ol', 'table', 'th', 'td', 'pre']) {
    assert.ok(descendants(rendered, tag).length, `${provider}: ${tag}`);
  }
  assert.equal(rendered.dataset.rawText, fixture);
  assert.equal(descendants(rendered, 'a')[0].href, 'https://example.org');
  assert.equal(descendants(rendered, 'li').length, 4);
  assert.equal(descendants(rendered, 'pre')[0].textContent, 'const safe = "<script>";');
}
const hostile = context.renderMarkdown('<img src=x onerror=alert(1)>\n\n[bad](javascript:alert) [bad](JaVaScRiPt:alert) [bad](data:text/html,test) [bad](//example.org) [bad](/local) [bad](../local) [bad](#section)\n\n`**literal**`');
assert.equal(descendants(hostile, 'img').length, 0);
assert.equal(descendants(hostile, 'a').length, 0);
assert.ok(hostile.textContent.includes('<img src=x onerror=alert(1)>'));
assert.ok(hostile.textContent.includes('[bad](/local)'));
assert.ok(hostile.textContent.includes('[bad](../local)'));
assert.ok(hostile.textContent.includes('[bad](#section)'));
assert.equal(descendants(hostile, 'code')[0].textContent, '**literal**');
const mixedScheme = context.renderMarkdown('[mixed](HtTpS://example.org/path) [plain](HTTP://example.org)');
assert.deepEqual(descendants(mixedScheme, 'a').map(node => node.href), ['HtTpS://example.org/path', 'HTTP://example.org']);
// A link opens in a new tab and says its host when its text is not its address. `title` null: no title; no row: plain text.
const plainAddress = 'https://example.org/path';
// Joined here, because the whole would look like a mail address.
const withUser = `https://${['example.org', 'pebble.example'].join('@')}/`;
for (const [what, words, address, link] of [
  ['the address as text', plainAddress, plainAddress, { title: null }],
  ['words as text', 'the guide', plainAddress, { title: 'example.org' }],
  ['another address as text', plainAddress, 'https://pebble.example:8443/path', { title: 'pebble.example:8443' }],
  ['a user name before the host', 'example.org', withUser, { title: 'pebble.example' }],
  ['a port that cannot be', 'wrong', 'https://example.org:99999/', null],
  ['no host', 'wrong', 'https://:80/', null],
  ['a script', 'wrong', 'javascript:alert', null],
]) {
  const source = `[${words}](${address})`;
  const drawn = context.renderMarkdown(source);
  const found = descendants(drawn, 'a').map(node => [node.href, node.target, node.rel, node.title ?? null]);
  assert.deepEqual(found, link ? [[address, '_blank', 'noreferrer noopener', link.title]] : [], what);
  assert.equal(drawn.textContent, link ? words : source, what);
}
assert.equal(context.renderMarkdown('unclosed **text').textContent, 'unclosed **text');
const escapedTable = context.renderMarkdown('| Name \\| Alias | State |\n| --- | --- |\n| left \\| mid \\| end | Ready |');
assert.deepEqual(descendants(escapedTable, 'th').map(node => node.textContent), ['Name | Alias', 'State']);
assert.deepEqual(descendants(escapedTable, 'td').map(node => node.textContent), ['left | mid | end', 'Ready']);
for (const file of require('./web_source.js').scripts) {
  assert.equal(/\(\?<[=!]/.test(fs.readFileSync(path.join(web, file), 'utf8')), false, `${file} must avoid lookbehind regex`);
}
console.log('Markdown fixtures cover all three providers, required elements, and unsafe HTML/links.');
