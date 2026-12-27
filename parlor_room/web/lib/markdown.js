// Build only named DOM elements. Model text never enters an HTML parser.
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
    if (end !== undefined) return { size: end + size, node: markdownNode('code', text.slice(size, end)) };
  }
  return { size: open, text: text.slice(0, open) };
}

function inlineToken(text) {
  if (text[0] === '\\' && text.length > 1) return { size: 2, text: text[1] };
  if (text[0] === '`') return codeToken(text);
  // The limits keep a text with many "[" quick: each one looks only so far.
  const link = text.match(/^\[([^\]\n]{1,500})\]\(([^()\s]{1,4000})\)/);
  const host = link && safeMarkdownLink(link[2]) ? linkHost(link[2]) : null;
  if (host) {
    const node = markdownNode('a');
    node.href = link[2];
    // In the same tab a phone would lose the chat.
    node.target = '_blank';
    node.rel = 'noreferrer noopener';
    // The words can name another place than the address.
    if (link[1] !== link[2]) node.title = host;
    return { size: link[0].length, node, inner: link[1], address: link[2] };
  }
  for (const marker of ['**', '__', '*', '_']) {
    if (!text.startsWith(marker)) continue;
    const end = text.indexOf(marker, marker.length);
    if (end <= marker.length || /\s/.test(text[marker.length]) || /\s/.test(text[end - 1])) continue;
    return { size: end + marker.length, node: markdownNode(marker.length === 2 ? 'strong' : 'em'),
      inner: text.slice(marker.length, end) };
  }
  return null;
}

// The address at the start of `text`, or null. What closes the sentence around it is no part of it: a mark at its end, and a
// ")" that the address itself did not open.
function bareAddress(text) {
  const found = text.match(/^https?:\/\/(?:\[[0-9a-f:.]+\]|[\p{L}\p{N}])[^\s<>"`\\^{|}[\]\u0000-\u001f\u007f]{0,4000}/iu)?.[0] ?? '';
  // A longer one stays text: a part of it would be another address. The limit keeps a text with many of them quick.
  if (found.length > 4000) return null;
  let end = found.length;
  let unopened = found.split(')').length - found.split('(').length;
  for (; end > 0; end--) {
    if (found[end - 1] === ')' && unopened > 0) unopened--;
    else if (!/[.,;:!?'‘’“”«»…]/.test(found[end - 1])) break;
  }
  return linkHost(found.slice(0, end)) ? found.slice(0, end) : null;
}

function addressToken(text) {
  const address = bareAddress(text);
  if (!address) return null;
  const node = markdownNode('a', address);
  node.className = 'address';
  node.href = address;
  node.target = '_blank';
  node.rel = 'noreferrer noopener';
  // With a user name before it, the host is not what the eye reads first.
  if (/^[^/]*\/\/[^/?#]*@/.test(address)) node.title = linkHost(address);
  const authority = address.match(/^https?:\/\/[^/?#]+/i)[0];
  return { size: address.length, node, address, authority };
}

// `linked` is true inside a link, where an address is only text.
function markdownInline(parent, text, depth = 0, linked = false) {
  if (depth >= 12) { parent.append(text); return; }
  let plain = '';
  for (let index = 0; index < text.length;) {
    let token = null;
    if (/[\\`\[*_]/.test(text[index])) token = inlineToken(text.slice(index));
    // An address starts where a word can start.
    else if (!linked && /h/i.test(text[index]) && !/[\p{L}\p{N}_]/u.test(text[index - 1] ?? ' ')) token = addressToken(text.slice(index));
    if (!token) { plain += text[index++]; continue; }
    if (plain) { parent.append(plain); plain = ''; }
    if (token.inner !== undefined) markdownInline(token.node, token.inner, depth + 1, linked || token.node.href !== undefined);
    parent.append(token.node ?? token.text);
    // A touch screen shows no title. The host stands after the link, because a long address is cut at its end.
    if (token.address && namesOtherHost(token.authority ?? token.node.textContent, token.address)) plain = ` (${linkHost(token.address)})`;
    index += token.size;
  }
  if (plain) parent.append(plain);
}

function inlineBlock(tag, text) {
  const node = markdownNode(tag);
  markdownInline(node, text);
  return node;
}

function tableCells(line) {
  const parts = line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|');
  const cells = [];
  for (const part of parts) {
    // Re-join escaped pipes without a regex lookbehind (unsupported before iOS Safari 16.4).
    if (cells.length && cells[cells.length - 1].endsWith('\\')) {
      cells[cells.length - 1] += '|' + part;
    } else {
      cells.push(part);
    }
  }
  return cells.map(cell => cell.trim());
}

function tableStart(lines, index) {
  if (!lines[index]?.includes('|') || !lines[index + 1]?.includes('|')) return false;
  const cells = tableCells(lines[index + 1]);
  return cells.length === tableCells(lines[index]).length && cells.every(cell => /^:?-{3,}:?$/.test(cell));
}

// A time or a number stays with its unit ("11:58 AM", "1.8 m"), so a narrow table scrolls and does not break there.
const keepUnits = cell => cell.includes('`') ? cell : cell.replace(/(\d) (?=[a-z°µ%€$£][a-z.²³/]{0,3}(?![\w]))/gi, '$1\u00a0');

function markdownTable(lines, index) {
  const table = markdownNode('table');
  const header = markdownNode('thead');
  const body = markdownNode('tbody');
  const labels = tableCells(lines[index]);
  const appendRow = (parent, cells, tag) => {
    const row = markdownNode('tr');
    for (let column = 0; column < labels.length; column++) row.append(inlineBlock(tag, keepUnits(cells[column] ?? '')));
    parent.append(row);
  };
  appendRow(header, labels, 'th');
  index += 2;
  while (index < lines.length && lines[index].trim() && lines[index].includes('|')) {
    appendRow(body, tableCells(lines[index++]), 'td');
  }
  table.append(header, body);
  const scroll = markdownNode('div');
  scroll.className = 'markdown-table';
  scroll.setAttribute('tabindex', '0');
  scroll.setAttribute('role', 'region');
  scroll.setAttribute('aria-label', 'Table');
  scroll.append(table);
  return { node: scroll, next: index };
}

function listMatch(line) {
  return line?.match(/^( *)([-+*]|\d+[.)])\s+(.+)$/);
}

function markdownList(lines, index, depth = 0) {
  const first = listMatch(lines[index]);
  const ordered = /^\d/.test(first[2]);
  const list = markdownNode(ordered ? 'ol' : 'ul');
  if (ordered) list.setAttribute('start', String(parseInt(first[2], 10)));
  let item;
  while (index < lines.length) {
    const match = listMatch(lines[index]);
    if (!match || match[1].length < first[1].length) break;
    if (match[1].length > first[1].length && item && depth < 12) {
      const nested = markdownList(lines, index, depth + 1);
      item.append(nested.node);
      index = nested.next;
      continue;
    }
    if (match[1].length !== first[1].length || /^\d/.test(match[2]) !== ordered) break;
    item = inlineBlock('li', match[3]);
    list.append(item);
    index++;
  }
  return { node: list, next: index };
}

function fenceMatch(line) { return line?.match(/^ {0,3}(`{3,}|~{3,})(.*)$/); }

function markdownFence(lines, index) {
  const fence = fenceMatch(lines[index++]);
  const content = [];
  while (index < lines.length) {
    const end = fenceMatch(lines[index]);
    if (end && end[1][0] === fence[1][0] && end[1].length >= fence[1].length && !end[2].trim()) {
      index++;
      break;
    }
    content.push(lines[index++]);
  }
  const pre = markdownNode('pre');
  pre.append(markdownNode('code', content.join('\n')));
  return { node: pre, next: index };
}

function startsBlock(lines, index) {
  return !lines[index].trim() || /^ {0,3}#{1,6}\s/.test(lines[index])
    || fenceMatch(lines[index]) || listMatch(lines[index]) || tableStart(lines, index);
}

// The words of a heading, without the spaces at the end and without a closing run of "#" that stands after a space. The run
// is counted by hand: a pattern for it would look at each space again and again.
function headingWords(text) {
  const words = text.trimEnd();
  let end = words.length;
  while (words[end - 1] === '#') end--;
  return (/\s/.test(words[end - 1] ?? '') ? words.slice(0, end).trimEnd() : words) || text;
}

function markdownBlock(lines, index) {
  if (fenceMatch(lines[index])) return markdownFence(lines, index);
  if (tableStart(lines, index)) return markdownTable(lines, index);
  if (listMatch(lines[index])) return markdownList(lines, index);
  const heading = lines[index].match(/^ {0,3}(#{1,6})\s+([^]+)$/);
  if (heading) return { node: inlineBlock(`h${heading[1].length}`, headingWords(heading[2])), next: index + 1 };
  const paragraph = [lines[index++]];
  while (index < lines.length && !startsBlock(lines, index)) paragraph.push(lines[index++]);
  return { node: inlineBlock('p', paragraph.join('\n')), next: index };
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
  const lines = text.replace(/\r\n?/g, '\n').split('\n');
  for (let index = 0; index < lines.length;) {
    if (!lines[index].trim()) { index++; continue; }
    const block = markdownBlock(lines, index);
    container.append(block.node);
    index = block.next;
  }
  return container;
}
