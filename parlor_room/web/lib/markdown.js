// Build only named DOM elements. Model text never enters an HTML parser.
//
// The parser, drawing, limits, and caches, including math tokenization, MathML rendering and source fallback,
// are adapted from fatherdoctor/ha_codex, codex-cli-worker/web/assets/markdown.js.
// Source: https://github.com/fatherdoctor/ha_codex/tree/c2d381147c03
// Revision (joined): c2d381147c036c231de1 + afc02aca62730a7acc83, branch carry-0.7.1-into-0.8.
// License: MIT. The text of the license is in NOTICE.
// Copyright (c) 2026 Yoav Mor
// Copyright (c) 2026 The Backshop
// Changes: the links, addresses, code spans, escapes and headings of this page, a quote without lazy lines, one time
// budget for the parser and the drawing, math that loads its library late, and no formula that is empty or has a backtick.
//
// Marked splits the text into tokens. Its version, copyright lines and license are in notices/markdown.txt.
import "../vendor/marked.umd.js";

const MARKDOWN_MAX_LENGTH = 50000;
const MARKDOWN_BUDGET_MS = 300;
const MARKDOWN_CACHE_SIZE = 200;
const MARKDOWN_MAX_DEPTH = 12;

let markdownDeadline = 0;

// Throws when the time of this text is over. Else `false`, which tells Marked to go on with its own rule.
function markdownTick() {
  if (performance.now() > markdownDeadline) throw new Error('Markdown took too long');
  return false;
}

function markdownNode(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function safeMarkdownLink(value) {
  return /^https?:\/\//i.test(value)
    && !/[\s\u0000-\u001f\u007f\\]/.test(value);
}

// The host that a browser would open, or null for an address that it cannot read.
function linkHost(address) {
  try {
    return new URL(address).host;
  } catch {
    return null;
  }
}

// What reads as a host in the words of a link: what follows "://", or a name with a dot or four numbers where a word can
// start. The rest of that word is its path.
const NAMED_HOST = /(?:(https?:|:)\/\/((?:\[[0-9a-f:.]+\]|[\p{L}\p{M}\p{N}._-]*[\p{L}\p{M}\p{N}])(?::\d+)?)|(?:^|\/\/|[^\p{L}\p{M}\p{N}_.@/-])((?:(?:[\p{L}\p{M}\p{N}-]+\.)+(?:xn--[a-z\d-]+|\p{L}[\p{L}\p{M}]+)|(?:\d{1,3}\.){3}\d{1,3})(?::\d+)?))[^\s,;]*/giu;

function namesOtherHost(words, address) {
  const { host, protocol } = new URL(address);
  for (const [, scheme, explicitHost, bareHost] of words.matchAll(NAMED_HOST)) {
    const shown = `${scheme && scheme !== ':' ? scheme : protocol}//${explicitHost ?? bareHost}`;
    // With a port that cannot be, the name before it still reads as a host.
    const shownHost = linkHost(shown) ?? linkHost(shown.replace(/:\d+$/, ''));
    if (shownHost && shownHost !== host) return true;
  }
  return false;
}

// Text in backticks. The closing run is as long as the opening one, or else the next shorter length that closes. Without one
// the whole run is text, because a shorter start of it finds none either: a long run is looked at once and not for each of its
// backticks.
function codeToken(text) {
  const open = text.match(/^`+/)[0].length;
  const closes = new Map(); // length of a run -> where the first run of that length starts
  for (const { 0: run, index } of text.slice(open).matchAll(/`+/g)) {
    if (!closes.has(run.length)) closes.set(run.length, open + index);
    if (run.length === open) break;
  }
  for (let size = open; size > 0; size--) {
    const end = closes.get(size);
    if (end !== undefined) return { type: 'codespan', raw: text.slice(0, end + size), text: text.slice(size, end) };
  }
  return { type: 'text', raw: text.slice(0, open), text: text.slice(0, open) };
}

function linkToken(text, lexer) {
  // The limits keep a text with many "[" quick: each one looks only so far.
  const link = text.match(/^\[([^\]\n]{1,500})\]\(([^()\s]{1,4000})\)/);
  const host = link && safeMarkdownLink(link[2]) ? linkHost(link[2]) : null;
  if (!host) return undefined;
  const [raw, words, address] = link;
  // Inside a link an address is only text.
  const outer = lexer.state.inLink;
  lexer.state.inLink = true;
  const tokens = lexer.inlineTokens(words);
  lexer.state.inLink = outer;
  // The words can name another place than the address. A formula in them can read differently once its library is there.
  return { type: 'link', raw, address, title: words === address ? null : host, tokens, formula: /\\\(|\$\$/.test(words) };
}

// The address at the start of `text`, or null. What closes the sentence around it is no part of it: a mark at its end, and a
// ")" that the address itself did not open. Brackets stay in the address only when they pair; a following Markdown link
// stands apart.
function bareAddress(text) {
  const found = text.match(/^https?:\/\/(?:\[[0-9a-f:.]+\]|[\p{L}\p{N}])[^\s<>"`\\^{|}\u0000-\u001f\u007f]{0,4000}/iu)?.[0] ?? '';
  // A longer one stays text: a part of it would be another address. The limit keeps a text with many of them quick.
  if (found.length > 4000) return null;
  let end = found.length;
  // Before the query only an IPv6 host has brackets: any other one ends the address, as a note "[1]" after it does.
  const host = /^https?:\/\/(?:\[[0-9a-f:.]+\])?/i.exec(found)?.[0].length ?? 0;
  const early = found.slice(host).search(/[?[\]]/);
  if (early >= 0 && found[host + early] !== '?') end = host + early;
  // In a query each "]" needs a "[" before it, or the address ends here; an opener with no "]" leaves the rest outside.
  // A valid Markdown link following the address starts at its opening bracket.
  const opened = [];
  for (let i = 0; i < end; i++) {
    if (found[i] === '[') opened.push(i);
    else if (found[i] === ']') {
      if (!opened.length) { end = i; break; }
      const open = opened.pop();
      if (open >= host && found[i + 1] === '(') {
        const link = found.slice(open).match(/^\[([^\]\n]{1,500})\]\(([^()\s]{1,4000})\)/);
        if (link && safeMarkdownLink(link[2]) && linkHost(link[2])) { end = open; break; }
      }
    }
  }
  if (opened.length) end = Math.min(end, opened[0]);
  // Only what the brackets left is counted: a ")" after the cut closes nothing of the address.
  const kept = found.slice(0, end);
  let unopened = kept.split(')').length - kept.split('(').length;
  for (; end > 0; end--) {
    if (found[end - 1] === ')' && unopened > 0) unopened--;
    else if (!/[.,;:!?'‘’“”«»…]/.test(found[end - 1])) break;
  }
  return linkHost(found.slice(0, end)) ? found.slice(0, end) : null;
}

function addressToken(text) {
  const address = bareAddress(text);
  if (!address) return undefined;
  // With a user name before it, the host is not what the eye reads first.
  const title = /^[^/]*\/\/[^/?#]*@/.test(address) ? linkHost(address) : null;
  return { type: 'address', raw: address, address, title, authority: address.match(/^https?:\/\/[^/?#]+/i)[0] };
}

// The inline rules of this page. Marked tries them before its own ones, at each place where `start` finds one.
const PAGE_INLINE = {
  name: 'page',
  level: 'inline',
  start: src => src.search(/[\\`[]|\$\$|https?:\/\//i),
  tokenizer(src, tokens) {
    markdownTick();
    const math = mathToken(src);
    if (math) return math;
    if (src[0] === '\\') {
      const escape = src.match(/^\\([^\n])/u);
      return escape ? { type: 'escape', raw: escape[0], text: escape[1] } : undefined;
    }
    if (src[0] === '`') return codeToken(src);
    if (src[0] === '[') return linkToken(src, this.lexer);
    if (this.lexer.state.inLink || !/^https?:/i.test(src)) return undefined;
    // An address starts where a word can start.
    return /[\p{L}\p{N}_]/u.test(tokens.at(-1)?.raw.slice(-1) ?? ' ') ? undefined : addressToken(src);
  },
};

// Read the three delimiter pairs before interpreting a backslash as an escape. A formula has no backtick, so that it never
// runs into code ("$$ is the PID: `echo $$`"), and an empty one stays text ("$$$$").
function mathToken(src) {
  const raw = /^(?:\\\([^`\n]*?\\\)|\\\[[^`]*?\\\]|\$\$[^`]*?\$\$)/.exec(src)?.[0];
  // A tilde fence, also one in a list or a quote, can contain the closing delimiter as literal code. Inside a line, "~~~" is
  // three spaces of a formula.
  if (!raw || /^[ \t]*(?:(?:>|[-*+]|\d{1,9}[.)])[ \t]*)*~~~/m.test(raw)) return;
  const formula = raw.slice(2, -2);
  if (formula.trim()) return { type: 'math', raw, formula, display: !raw.startsWith('\\(') };
}

const DISPLAY_MATH = {
  name: 'math',
  level: 'block',
  // Marked leaves out the first character here, so the start of `src` is no start of a line.
  start(src) {
    const end = src.search(/\n {0,3}(?:\\\[|\$\$)/);
    return end < 0 ? end : end + 1;
  },
  tokenizer(src, tokens) {
    markdownTick();
    const indent = /^ {0,3}/.exec(src)[0].length;
    const token = mathToken(src.slice(indent));
    if (!token?.display) return;
    // Let the inline rules decide when a code span could continue across this line.
    const previous = tokens.at(-1);
    if ((previous?.type === 'paragraph' || previous?.type === 'text')
        && previous.text.includes('`') && src.includes('`')) {
      const joined = previous.text + '\n' + src;
      for (let i = 0; i < previous.text.length;) {
        if (joined[i] === '`') {
          markdownTick();
          i += codeToken(joined.slice(i)).raw.length;
          if (i > previous.text.length) return;
        } else {
          i += joined[i] === '\\' ? 2 : 1;
        }
      }
    }
    const end = /^[ \t]*(?:\n|$)/.exec(src.slice(indent + token.raw.length));
    if (end) return { ...token, source: token.raw, raw: src.slice(0, indent) + token.raw + end[0] };
  },
};

const MATH_MAX_LENGTH = 2000;
const MATH_CACHE_SIZE = 500;
const MATH_SLICE_MS = 50;
const mathCache = new Map();
// The placeholders that still show their source, each with its token: they wait for the library or for a free moment.
const mathWaiting = [];
let mathScript;
let mathLibrary; // null after a failed load, and in a browser that cannot draw MathML

function loadMath() {
  if (mathScript) return;
  mathScript = markdownNode('script');
  mathScript.src = '/vendor/katex.min.js';
  mathScript.onload = mathScript.onerror = () => {
    mathLibrary = (globalThis.MathMLElement && globalThis.katex) || null;
    fillWaiting();
  };
  document.head.append(mathScript);
}

// Many formulas are filled in short turns, so that the page stays quick and none of them is left out.
function fillWaiting() {
  if (!mathLibrary) mathWaiting.length = 0;
  const end = performance.now() + MATH_SLICE_MS;
  while (mathWaiting.length) {
    const [node, token] = mathWaiting.shift();
    // Callers can move the placeholder out of the returned container or discard it on a redraw.
    if (node.isConnected) fillMath(node, token);
    if (performance.now() > end) break;
  }
  if (mathWaiting.length) setTimeout(fillWaiting);
}

function fillMath(node, token) {
  if (token.formula.length > MATH_MAX_LENGTH) return;
  const formula = (token.display ? 'd' : 'i') + token.formula;
  if (!mathCache.has(formula)) {
    let rendered = markdownNode('span');
    try {
      mathLibrary.render(token.formula, rendered, {
        output: 'mathml', throwOnError: true, trust: false, errorColor: 'currentColor',
        displayMode: token.display, maxExpand: 1000, maxSize: 5,
      });
    } catch {
      rendered = null;
    }
    if (mathCache.size >= MATH_CACHE_SIZE) mathCache.clear();
    mathCache.set(formula, rendered);
  }
  const rendered = mathCache.get(formula);
  if (rendered) node.replaceChildren(rendered.cloneNode(true));
}

function mathPlaceholder(token) {
  const node = markdownNode('span');
  node.className = token.display ? 'markdown-math markdown-math-display' : 'markdown-math';
  node.append(markdownNode('code', token.source ?? token.raw));
  if (mathLibrary === null) return node;
  // Formulas take at most half of the time of a text, so that the rest of it is still drawn.
  if (mathLibrary && performance.now() <= markdownDeadline - MARKDOWN_BUDGET_MS / 2) {
    fillMath(node, token);
  } else {
    if (mathLibrary && !mathWaiting.length) setTimeout(fillWaiting);
    mathWaiting.push([node, token]);
    loadMath();
  }
  return node;
}

// The words of a heading, without the spaces at the end and without a closing run of "#" that stands after a space. The run
// is counted by hand: a pattern for it would look at each space again and again.
function headingWords(text) {
  const words = text.trimEnd();
  let end = words.length;
  while (words[end - 1] === '#') end--;
  return (/\s/.test(words[end - 1] ?? '') ? words.slice(0, end).trimEnd() : words) || text;
}

// A rule that gives nothing leaves its text to the rules after it, and in the end to plain text.
const PAGE_RULES = {
  // The first rule that Marked tries for each block.
  space: markdownTick,
  // Only a fence makes a code block. The server reads the names in an indented line too (room/mentions.py).
  code() {},
  // Block HTML still goes through inline tokenization so surrounding Markdown works.
  html() {},
  // Keep attributes together as text without letting raw tags change the lexer state.
  tag(src) {
    const raw = this.rules.inline.tag.exec(src)?.[0];
    if (raw) return { type: /^<br\s*\/?>$/i.test(raw) ? 'cellBreak' : 'html', raw };
  },
  // PAGE_INLINE has the links of this page.
  def() {},
  link() {},
  reflink() {},
  autolink() {},
  url() {},
  heading(src) {
    const found = src.match(/^ {0,3}(#{1,6})[ \t]+([^\n]+)(?:\n+|$)/);
    if (!found) return undefined;
    const text = headingWords(found[2]);
    return { type: 'heading', raw: found[0], depth: found[1].length, text, tokens: this.lexer.inline(text) };
  },
  // A quote ends with its last ">" line, as the server reads it: a name in the line below it is asked.
  blockquote(src) {
    const raw = src.match(/^(?: {0,3}>[^\n]*(?:\n|$))+/)?.[0];
    if (!raw) return undefined;
    const text = raw.replace(/^ {0,3}> ?/gm, '');
    const { state } = this.lexer;
    const outer = state.top;
    state.top = true;
    const tokens = this.lexer.blockTokens(text);
    state.top = outer;
    return { type: 'blockquote', raw, text, tokens };
  },
};

let markdownParser = null;
// A chat is drawn again at each change, so each text is parsed once. The value is null for a text that took too long. The
// drawing only reads the tokens: every draw of the same text gets the same ones.
const markdownCache = new Map();

// The tokens of a text, or null when it must be shown as it is.
function markdownTokens(text) {
  if (text.length > MARKDOWN_MAX_LENGTH) return null;
  if (markdownCache.has(text)) return markdownCache.get(text);
  let tokens = null;
  try {
    markdownParser ??= new globalThis.marked.Marked({ gfm: true, tokenizer: PAGE_RULES, extensions: [PAGE_INLINE, DISPLAY_MATH] });
    const found = markdownParser.lexer(text);
    markdownTick();
    tokens = found;
  } catch {
    // Too slow, or nested too deeply for the parser.
  }
  if (markdownCache.size >= MARKDOWN_CACHE_SIZE) markdownCache.clear();
  markdownCache.set(text, tokens);
  return tokens;
}

// A time or a number stays with its unit ("11:58 AM", "1.8 m"), so a narrow table scrolls and does not break there.
const keepUnits = words => words.replace(/(\d) (?=[a-z°µ%€$£][a-z.²³/]{0,3}(?![\w]))/gi, '$1\u00a0');

function markdownCheckbox({ checked }) {
  const box = markdownNode('input');
  box.type = 'checkbox';
  box.checked = checked;
  box.disabled = true;
  box.setAttribute('aria-label', checked ? 'Done' : 'Not done');
  return box;
}

function markdownLink(parent, token, inCell, depth) {
  const node = markdownNode('a');
  node.href = token.address;
  // In the same tab a phone would lose the chat.
  node.target = '_blank';
  node.rel = 'noreferrer noopener';
  if (token.title) node.title = token.title;
  if (token.type === 'address') {
    node.className = 'address';
    node.textContent = token.address;
  } else {
    markdownInline(node, token.tokens, inCell, depth + 1);
  }
  parent.append(node);
  // A touch screen shows no title. The host stands after the link, because a long address is cut at its end.
  if (token.formula || namesOtherHost(token.authority ?? node.textContent, token.address)) parent.append(` (${linkHost(token.address)})`);
}

function markdownInline(parent, tokens, inCell = false, depth = 0) {
  if (depth >= MARKDOWN_MAX_DEPTH) { parent.append(tokens.map(token => token.raw).join('')); return; }
  for (const token of tokens) {
    markdownTick();
    const { type } = token;
    if (type === 'strong' || type === 'em' || type === 'del') {
      const node = markdownNode(type);
      markdownInline(node, token.tokens, inCell, depth + 1);
      parent.append(node);
    } else if (type === 'link' || type === 'address') {
      markdownLink(parent, token, inCell, depth);
    } else if (type === 'codespan') {
      parent.append(markdownNode('code', token.text));
    } else if (type === 'math') {
      parent.append(mathPlaceholder(token));
    } else if (type === 'checkbox') {
      parent.append(markdownCheckbox(token));
    } else if (type === 'br' || (type === 'cellBreak' && inCell)) {
      parent.append(markdownNode('br'));
    } else {
      // `raw` is the text as typed. An escaped sign is a text node of its own, so an escaped "@name" is no name.
      const words = type === 'escape' ? token.text : token.raw;
      parent.append(inCell && type !== 'html' ? keepUnits(words) : words);
    }
  }
}

function inlineBlock(tag, tokens) {
  const node = markdownNode(tag);
  markdownInline(node, tokens);
  return node;
}

function markdownTable({ header, rows }) {
  const table = markdownNode('table');
  const head = markdownNode('thead');
  const body = markdownNode('tbody');
  const appendRow = (parent, cells, tag) => {
    const row = markdownNode('tr');
    for (const cell of cells) {
      markdownTick();
      const node = markdownNode(tag);
      if (cell.align) node.dataset.align = cell.align;
      markdownInline(node, cell.tokens, true);
      row.append(node);
    }
    parent.append(row);
  };
  appendRow(head, header, 'th');
  for (const cells of rows) appendRow(body, cells, 'td');
  table.append(head, body);
  const scroll = markdownNode('div');
  scroll.className = 'markdown-table';
  scroll.setAttribute('tabindex', '0');
  scroll.setAttribute('role', 'region');
  scroll.setAttribute('aria-label', 'Table');
  scroll.append(table);
  return scroll;
}

function markdownList({ ordered, start, items }, depth) {
  const list = markdownNode(ordered ? 'ol' : 'ul');
  if (ordered) list.setAttribute('start', String(start));
  for (const item of items) {
    const node = markdownNode('li');
    if (item.task) node.className = 'markdown-task';
    markdownBlocks(node, item.tokens, depth + 1);
    list.append(node);
  }
  return list;
}

// Text as it was typed, with its lines.
function plainBlock(text) {
  const node = markdownNode('p', text);
  node.className = 'markdown-plain';
  return node;
}

function markdownBlocks(parent, tokens, depth = 0) {
  for (const token of tokens) {
    markdownTick();
    const { type } = token;
    if (type === 'space') continue;
    if (type === 'heading') {
      parent.append(inlineBlock(`h${token.depth}`, token.tokens));
    } else if (type === 'paragraph') {
      parent.append(inlineBlock('p', token.tokens));
    } else if (type === 'code') {
      const pre = markdownNode('pre');
      pre.append(markdownNode('code', token.text));
      parent.append(pre);
    } else if (type === 'table') {
      parent.append(markdownTable(token));
    } else if (type === 'math') {
      parent.append(mathPlaceholder(token));
    } else if (type === 'hr') {
      parent.append(markdownNode('hr'));
    } else if (type === 'checkbox') {
      parent.append(markdownCheckbox(token));
    } else if (type === 'list' || type === 'blockquote') {
      if (depth >= MARKDOWN_MAX_DEPTH) {
        parent.append(plainBlock(token.raw));
      } else if (type === 'list') {
        parent.append(markdownList(token, depth));
      } else {
        const quote = markdownNode('blockquote');
        markdownBlocks(quote, token.tokens, depth + 1);
        parent.append(quote);
      }
    } else {
      // The words of a list item without empty lines have no paragraph.
      markdownInline(parent, token.tokens ?? [token]);
    }
  }
}

export function renderMarkdown(text, { literal = false } = {}) {
  const container = markdownNode('div');
  container.className = 'copy markdown';
  if (literal) {
    const pre = markdownNode('pre');
    pre.append(markdownNode('code', text));
    container.append(pre);
    return container;
  }
  markdownDeadline = performance.now() + MARKDOWN_BUDGET_MS;
  const tokens = markdownTokens(text);
  if (tokens) {
    try {
      markdownBlocks(container, tokens);
      markdownTick();
      return container;
    } catch {
      // The time was over in the middle: the whole text takes the place of the part that is drawn.
      container.replaceChildren();
    }
  }
  container.append(plainBlock(text));
  return container;
}
