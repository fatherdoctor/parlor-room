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
  replaceChildren(...children) {
    for (const child of this.children) if (typeof child !== 'string') child.parentNode = null;
    this.children = [];
    this.append(...children);
  }
  get isConnected() { return this.parentNode?.isConnected ?? this.tag === 'body'; }
  cloneNode(deep) {
    const copy = Object.assign(new Node(this.tag), this, { children: [], parentNode: null });
    if (deep) copy.append(...this.children.map(child => typeof child === 'string' ? child : child.cloneNode(true)));
    return copy;
  }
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
// The clock of the renderer. With a `step` each look at it finds that so many more milliseconds are over.
const clock = { step: 0, extra: 0, now: () => performance.now() + (clock.extra += clock.step) };
const context = vm.createContext({ URL, performance: clock, document: { createElement: tag => new Node(tag), createTextNode } });
const web = path.join(__dirname, '../parlor_room/web');
const script = name => fs.readFileSync(path.join(web, name), 'utf8').replace(/^import .*;$/gm, '').replaceAll('export ', '');
vm.runInContext(fs.readFileSync(path.join(web, 'vendor/marked.umd.js'), 'utf8'), context);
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
// `shown`: the words name another host, so the host of the link stands behind them.
const plainAddress = 'https://example.org/path';
// Joined here, because the whole would look like a mail address.
const withUser = `https://${['example.org', 'pebble.example'].join('@')}/`;
for (const [what, words, address, link] of [
  ['the address as text', plainAddress, plainAddress, { title: null }],
  ['words as text', 'the guide', plainAddress, { title: 'example.org' }],
  ['another address as text', plainAddress, 'https://pebble.example:8443/path', { title: 'pebble.example:8443', shown: true }],
  ['a user name before the host', 'example.org', withUser, { title: 'pebble.example', shown: true }],
  ['another host after a comma', 'example.org,pebble.example', plainAddress, { title: 'example.org', shown: true }],
  ['another host in a sentence', 'see example.org/path now', 'https://pebble.example/', { title: 'pebble.example', shown: true }],
  ['another host with a port', 'http://localhost:8080/', 'https://pebble.example/', { title: 'pebble.example', shown: true }],
  ['four numbers', '192.0.2.1', 'https://pebble.example/', { title: 'pebble.example', shown: true }],
  ['the same host without a scheme', 'Example.org', plainAddress, { title: 'example.org' }],
  ['the same host with the default port for its scheme', 'http://example.org:80/', plainAddress, { title: 'example.org' }],
  ['the same host with an invalid port', 'example.org:99999', plainAddress, { title: 'example.org' }],
  ['another host with an invalid port', 'https://example.org:99999/', 'https://pebble.example/', { title: 'pebble.example', shown: true }],
  ['the same host with another path', 'https://example.org/', plainAddress, { title: 'example.org' }],
  ['the same host, and another one in the path', 'example.org/?to=https://pebble.example', plainAddress, { title: 'example.org' }],
  ['a path of a file and a version', 'lib/markdown.js in v0.5', plainAddress, { title: 'example.org' }],
  ['a port that cannot be', 'wrong', 'https://example.org:99999/', null],
  ['no host', 'wrong', 'https://:80/', null],
  ['a script', 'wrong', 'javascript:alert', null],
]) {
  const source = `[${words}](${address})`;
  const drawn = context.renderMarkdown(source);
  const found = descendants(drawn, 'a').map(node => [node.href, node.target, node.rel, node.title ?? null]);
  assert.deepEqual(found, link ? [[address, '_blank', 'noreferrer noopener', link.title]] : [], what);
  assert.equal(drawn.textContent, link ? words + (link.shown ? ` (${link.title})` : '') : source, what);
}
// Marks inside the words do not hide the host that they name.
assert.equal(context.renderMarkdown('[example.**org**](https://pebble.example/) next').textContent, 'example.org (pebble.example) next');
assert.equal(context.renderMarkdown('unclosed **text').textContent, 'unclosed **text');
// An address in the text is a link, without what closes the sentence around it.
const page = 'https://example.org/a_b_c?d=1&e=2#f';
for (const [source, ...addresses] of [
  [`See ${page}.`, page], [`(${page})`, page], [`"${page}", he said`, page], [`“${page}”!`, page], [`'${page}'?`, page], [`${page}...`, page],
  [`${page}; ${page}:`, page, page], [`**${page.slice(0, 20)}** and`, page.slice(0, 20)], [`- ${page}`, page], [`| A |\n| --- |\n| ${page} |`, page],
  ['Look at https://example.org/Tide_(sea).', 'https://example.org/Tide_(sea)'], ['(https://example.org/Tide_(sea))', 'https://example.org/Tide_(sea)'],
  ['https://example.org/a,b;c is one', 'https://example.org/a,b;c'], ['HTTP://example.org:8080', 'HTTP://example.org:8080'],
  // Brackets in a query are part of the address when they pair; the marks around it stay outside.
  ['https://example.org/?q=[]', 'https://example.org/?q=[]'],
  ['https://example.org/?q=[a](b)', 'https://example.org/?q=[a](b)'],
  ['https://example.org/?filter[state]=open', 'https://example.org/?filter[state]=open'],
  ['“https://example.org/?q=[a]”, he said', 'https://example.org/?q=[a]'],
  // A bracket that does not pair stays out: the address ends before the first opener that no "]" closes, and before a "]".
  ['https://example.org/?q=[a', 'https://example.org/?q='], ['https://example.org/?q=[a[b', 'https://example.org/?q='],
  ['https://example.org/x]y', 'https://example.org/x'],
  [`https://example.org/x]${'a'.repeat(4000)}`, 'https://example.org/x'],
  [`https://example.org/?q=[${'a'.repeat(4000)}]`],
  // Outside a query a bracket ends the address, and a ")" past the cut takes none of the address with it.
  ['See https://example.org[1].', 'https://example.org'], ['https://example.org/page[1]', 'https://example.org/page'],
  ['https://example.org/?q=open#top[1]', 'https://example.org/?q=open#top'],
  ['https://example.org/?q=[]#top[1]', 'https://example.org/?q=[]#top'],
  ['https://example.org/#top?q=[1]', 'https://example.org/#top?q='],
  ['([https://example.org/Tide_(sea)])', 'https://example.org/Tide_(sea)'],
  ['https://[::1]:8443/x]', 'https://[::1]:8443/x'], ['<https://example.org/x>', 'https://example.org/x'],
  // None of these is one.
  ['`https://example.org`'], ['```\nhttps://example.org\n```'], ['xhttps://example.org'], ['https://'], ['https://...'], ['https:example.org'],
  ['ftp://example.org javascript:alert file:///etc www.example.org'], ['https://example.org:99999/'], ['\\https://example.org/x'],
]) {
  const drawn = context.renderMarkdown(source);
  assert.deepEqual(descendants(drawn, 'a').map(node => [node.href, node.textContent, node.target, node.rel, node.className]),
    addresses.map(address => [address, address, '_blank', 'noreferrer noopener', 'address']), source);
}
// A bracket pair that a "(" follows reads as the words and address of a link, so the bare address ends before it and the
// link that follows stands on its own.
const pairThenLink = context.renderMarkdown('https://example.org/?q=[a][b](https://pebble.example/)');
assert.deepEqual(descendants(pairThenLink, 'a').map(node => [node.href, node.textContent]),
  [['https://example.org/?q=[a]', 'https://example.org/?q=[a]'], ['https://pebble.example/', 'b']]);
// Inside a link an address is only its text, and the address of the link counts.
const inside = context.renderMarkdown('[see https://example.org/x](https://pebble.example/y) [**https://example.org/x**](https://pebble.example/y)');
assert.deepEqual(descendants(inside, 'a').map(node => node.href), ['https://pebble.example/y', 'https://pebble.example/y']);
// Joined here, because the whole would look like a mail address.
const user = `https://${['example.org', 'pebble.example'].join('@')}/`;
const drawnUser = context.renderMarkdown(user);
assert.deepEqual(descendants(drawnUser, 'a').map(node => node.title), ['pebble.example']);
assert.equal(drawnUser.textContent, `${user} (pebble.example)`);
assert.equal(context.renderMarkdown(`See ${page}.`).textContent, `See ${page}.`);
const commaPath = 'https://example.org/a,pebble.example';
assert.equal(context.renderMarkdown(commaPath).textContent, commaPath);
assert.deepEqual(descendants(context.renderMarkdown(`https://example.org/${'a'.repeat(5000)}`), 'a'), [], 'a very long one stays text');
// The closing run of backticks is as long as the opening one, or else the next shorter length that closes.
for (const [source, ...codes] of [['``a`b``', 'a`b'], ['``a`', '`a'], ['```a`` b`', '`a'], ['`a``b`', 'a``b'], ['``` a'], ['` ``']]) {
  const drawn = context.renderMarkdown(`x ${source}`);
  assert.deepEqual(descendants(drawn, 'code').map(node => node.textContent), codes, source);
  if (!codes.length) assert.equal(drawn.textContent, `x ${source}`);
}
// A heading loses the spaces at its end and a closing run of "#" that stands after a space.
for (const [source, tag, words] of [
  ['# a', 'h1', 'a'], ['##   a  b  ', 'h2', 'a  b'], ['# a ##  ', 'h1', 'a'], ['# a#', 'h1', 'a#'], ['# a # #', 'h1', 'a #'], ['# ##', 'h1', '##'],
]) {
  assert.deepEqual(descendants(context.renderMarkdown(source), tag).map(node => node.textContent), [words], source);
}
// A long run of one mark, or of the start of something that never ends, does not keep the page busy. The first size is one that
// the parser takes, and the second one is over its limit.
for (const size of [40000, 100000]) {
  const long = part => part.repeat(Math.ceil(size / part.length));
  for (const [what, source] of [
    ...['[', '`', '*', '_', '~', '>', '<', '[a', '[a](', '`` ', '*a ', '**a', '_a*', '~~a ', '\\', '(', 'https://a.example/)', 'https://a:99999/-',
      `[${'a.'.repeat(240)}](https://a.example/)`].map(part => [part, `x ${long(part)}`]),
    ['quotes in quotes', long('>')],
    ['spaces in a heading', `# a${long(' ')}b`], ['spaces and "#" in a heading', `# a${long(' #')}b`],
  ]) {
    const start = performance.now();
    context.renderMarkdown(source);
    assert.ok(performance.now() - start < 1500, `${size}, ${what}: ${Math.round(performance.now() - start)} ms`);
  }
}
// The forms of GitHub's Markdown: what is read from the drawn text, and what it must be. `literal` shows the source as code.
// `slow` says where the time runs out, while the text is read or while it is drawn: then the whole source stands there.
const texts = tag => drawn => descendants(drawn, tag).map(node => node.textContent);
const boxes = drawn => descendants(drawn, 'input').map(box => [box.type, box.disabled, box.checked]);
const wholeText = drawn => [drawn.textContent, descendants(drawn, 'blockquote').length];
const cell = words => `| a |\n| --- |\n| ${words} |`;
const tasks = '- [x] done\n- [ ] open';
const overLimit = `> ${'word '.repeat(10001)}`;
const partial = 'First paragraph\n\n> **Second block**\n\nLast paragraph';
for (const [what, source, read, expected, { literal = false, slow = null, step = 1000 } = {}] of [
  ['a quote', '> one\n> **two**\n\nthree', texts('blockquote'), ['one\ntwo']],
  ['a list in a quote', '> one\n> - two', drawn => descendants(drawn, 'blockquote').flatMap(texts('li')), ['two']],
  ['a line below a quote is not in it', '> one\ntwo', texts('blockquote'), ['one']],
  ['strikeout', 'a ~~b~~ c', texts('del'), ['b']],
  ['a rule', 'a\n\n---\n\nb', drawn => descendants(drawn, 'hr').length, 1],
  ['task boxes', tasks, boxes, [['checkbox', true, true], ['checkbox', true, false]]],
  ['task boxes with empty lines between', tasks.replace('\n', '\n\n'), boxes, [['checkbox', true, true], ['checkbox', true, false]]],
  ['the words of the tasks', tasks, texts('li'), ['done', 'open']],
  ['the place of the text in a column', '| a | b | c | d |\n| :-- | :-: | --: | --- |\n| 1 | 2 | 3 | 4 |',
    drawn => descendants(drawn, 'td').map(node => node.dataset.align ?? null), ['left', 'center', 'right', null]],
  ['a break in a cell', cell('1<br>2<BR />3'), drawn => [descendants(drawn, 'br').length, ...texts('td')(drawn)], [2, '123']],
  ['a break in the code of a cell', cell('`<br>`'), texts('code'), ['<br>']],
  ['a break outside of a cell', 'a<br>b', texts('p'), ['a<br>b']],
  ['other tags in a cell', cell('<b>1</b><img alt="**text** 1 m <br>">'), texts('td'), ['<b>1</b><img alt="**text** 1 m <br>">']],
  ['a number with its unit', cell('1.8 m'), texts('td'), ['1.8\u00a0m']],
  ['a table takes the keyboard', cell('1'), drawn => descendants(drawn, 'div').map(node => node.tabindex), ['0']],
  ['a link in a cell', cell('[a](https://example.org/x)'), drawn => descendants(drawn, 'a').map(node => node.href), ['https://example.org/x']],
  ['escaped pipes in headers and cells', '| Name \\| Alias | State |\n| --- | --- |\n| left \\| mid \\| end | Ready |',
    drawn => [texts('th')(drawn), texts('td')(drawn)], [['Name | Alias', 'State'], ['left | mid | end', 'Ready']]],
  ['words with "_" inside', 'the_long_name', texts('em'), []],
  ['the literal path', '> **a**', texts('code'), ['> **a**'], { literal: true }],
  ['a text over the limit', overLimit, wholeText, [overLimit, 0]],
  ['no time left after reading', '> slow **one**', wholeText, ['> slow **one**', 0], { slow: 'reading' }],
  ['no time left between blocks', partial, texts('p'), [partial], { slow: 'drawing', step: 110 }],
  ['the same text with time enough', partial, texts('blockquote'), ['Second block']],
  ['no time left during the second block', partial, texts('p'), [partial], { slow: 'drawing', step: 65 }],
]) {
  // A text that was read before is only drawn.
  if (slow === 'drawing') context.renderMarkdown(source);
  clock.step = slow ? step : 0;
  const drawn = context.renderMarkdown(source, { literal });
  clock.step = 0;
  assert.deepEqual(read(drawn), expected, what);
}
// A chat is drawn again at each change: a text that did not change is parsed once, each draw of it is as the first one, and the
// number of texts that are kept has a limit.
const [parser, cache, limit] = vm.runInContext('[markdownParser, markdownCache, MARKDOWN_CACHE_SIZE]', context);
const parse = parser.lexer;
let parses = 0;
parser.lexer = (...values) => { parses++; return parse.apply(parser, values); };
const shape = node => JSON.stringify(node, (key, value) => key === 'parentNode' ? undefined : value);
for (const [what, source, slow] of [
  ['all kinds of blocks', `${fixture}\n\n> quote ~~old~~ ${page}\n\n${tasks}\n\n---\n\n${cell('1.8 m<br>\\| 2')}`, false],
  ['a text that took too long', '> too **slow**', true],
]) {
  cache.clear();
  parses = 0;
  clock.step = slow ? 1000 : 0;
  const fresh = shape(context.renderMarkdown(source));
  clock.step = 0;
  const kept = JSON.stringify(cache.get(source));
  for (let draw = 0; draw < 3; draw++) assert.equal(shape(context.renderMarkdown(source)), fresh, what);
  assert.equal(parses, 1, what);
  assert.equal(JSON.stringify(cache.get(source)), kept, `${what}: a draw changes nothing that is kept`);
}
for (let index = 0; index < 2 * limit + 5; index++) {
  assert.equal(context.renderMarkdown(`text **${index}**`).textContent, `text ${index}`);
  assert.ok(cache.size <= limit, `${cache.size} texts are kept`);
}
parser.lexer = parse;
for (const file of require('./web_source.js').scripts) {
  assert.equal(/\(\?<[=!]/.test(fs.readFileSync(path.join(web, file), 'utf8')), false, `${file} must avoid lookbehind regex`);
}
console.log('Markdown fixtures cover all three providers, required elements, and unsafe HTML/links.');

async function checkMath() {
  const requests = new Node('head');
  const body = new Node('body');
  const timers = [];
  Object.assign(context, { MathMLElement: Node, setTimeout: run => timers.push(run) });
  Object.assign(context.document, {
    head: requests,
    compatMode: 'CSS1Compat',
    createElementNS: (namespace, tag) => new Node(tag),
    createElement: tag => Object.assign(new Node(tag), { style: {} }),
  });
  const katex = fs.readFileSync(path.join(web, 'vendor/katex.min.js'), 'utf8');
  const inline = String.raw`Before \(x^2\) after`;
  const bracket = String.raw`\[\frac{1}{2}\]`;
  const bad = String.raw`\(\frac{1}\)`;
  const replacedRow = new Node('body');
  let old;
  let newer;
  for (const [what, source, tag, expected, count, before, codes = [bracket, '$$x$$']] of [
    ['plain answer', 'A plain answer with $5', 'p', 0, 0],
    ['a tilde fence after a delimiter', '$$ open\n~~~sh\n$$\n~~~', 'pre', 0, 0],
    ['a tilde fence in a list after a delimiter', '$$ open\n- ~~~\n  $$\n  ~~~', 'pre', 0, 0],
    ['multiline code span', '`one\n$$x$$\ntwo`', 'code', 0, 0, null, ['one\n$$x$$\ntwo']],
    ['multiline code in a list', '- `one\n  $$x$$\n  two`', 'code', 0, 0, null, ['one\n$$x$$\ntwo']],
    ['code spans and fences', 'Code `' + bracket + '`\n\n```\n$$x$$\n```', 'code', 0, 0],
    ['a delimiter before code spans', '$$ is the PID: `' + bracket + '` and `$$x$$`', 'code', 0, 0],
    ['empty delimiters are text', 'It costs $$$$', 'p', 0, 0],
    ['a sign before a delimiter', '$$$ for two', 'p', 0, 0],
    ['failed load keeps the source', inline, 'p', 0, 1, 'failure'],
    ['first draw keeps the source', inline, 'p', 0, 1],
    ['another draw while loading', bracket, 'body', 0, 1, 'discarded'],
    ['same live placeholder after loading', null, 'p', 1, 1, 'load'],
    ['bracket delimiters', bracket, 'body', 1, 1],
    ['double dollar delimiters', '$$\na+b\n$$\n\nAfter', 'body', 1, 1],
    ['list item', '- ' + inline, 'li', 1, 1],
    ['table cell', cell(bracket), 'td', 1, 1],
    ['bad formula keeps the source', bad, 'p', 0, 1],
    ['spaces of a formula are no fence', String.raw`\(a~~~b\)`, 'p', 1, 1],
    ['formulas past the time of the draw are filled later', String.raw`\(a\) \(b\) \(c\)`, 'p', 3, 1, 'slow'],
    ['untrusted link command',String.raw`\(\href{https://example.org}{x}\)`, 'p', 1, 1],
    ['late load leaves the newer draw in place', 'New answer', 'p', 0, 1, 'check replacement'],
  ]) {
    const row = before === 'discarded' || before === 'check replacement' ? replacedRow : body;
    if (before === 'load') {
      old = replacedRow.firstChild;
      replacedRow.replaceChildren(...context.renderMarkdown('New answer').childNodes);
      newer = replacedRow.firstChild;
      const placeholder = descendants(body, 'span')[0];
      // The source names no host, but the formula will read as one: the host of the link stands there from the first draw.
      const words = String.raw`\(\text{example}\text{.org}\)`;
      assert.equal(context.renderMarkdown(`[${words}](https://pebble.example/)`).textContent, `${words} (pebble.example)`);
      vm.runInContext(katex, context);
      requests.firstChild.onload();
      await Promise.resolve();
      assert.equal(descendants(placeholder, 'math')[0], descendants(body, 'math')[0], what);
    } else if (before === 'check replacement') {
      // The pending bracket draw was detached when the newer paragraph was attached.
      assert.equal(descendants(old, 'math').length, 0, what);
      assert.equal(old.textContent, bracket, what);
      assert.equal(replacedRow.firstChild, newer, what);
    } else {
      // A text that was read before is only drawn. The time for its formulas ends after the first one.
      if (before === 'slow') {
        context.renderMarkdown(source);
        clock.step = 26;
      }
      row.replaceChildren(...context.renderMarkdown(source).childNodes);
      if (before === 'slow') {
        assert.equal(descendants(row, 'math').length, 1, what);
        // Each turn has time for one formula.
        clock.step = 60;
        while (timers.length) timers.shift()();
        clock.step = 0;
      }
      if (before === 'failure') {
        requests.firstChild.onerror();
        await Promise.resolve();
      }
    }
    assert.equal(requests.children.length, count, what);
    if (count) assert.equal(requests.firstChild.src, '/vendor/katex.min.js', what);
    assert.equal(descendants(row, 'math').length, expected, what);
    if (expected && tag !== 'body') assert.equal(descendants(row, tag).flatMap(texts('math')).length, expected, what);
    if (expected) assert.equal(descendants(row, 'a').length, 0, what);
    else if (tag === 'pre') assert.deepEqual(texts('pre')(row), ['$$'], what);
    else if (tag === 'code') assert.deepEqual(texts('code')(row), codes, what);
    else assert.equal(row.textContent, source, what);
    if (before === 'failure') {
      // The next rows are those of a page that did not try yet.
      requests.replaceChildren();
      vm.runInContext('mathScript = mathLibrary = undefined;', context);
    }
  }
}
checkMath().catch(error => { console.error(error); process.exitCode = 1; });
