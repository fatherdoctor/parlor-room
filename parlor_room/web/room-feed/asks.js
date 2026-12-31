// Whom the text in the box asks, and the line that says it. The rules are those of room/mentions.py. This only informs:
// the server reads the final text and decides.
//
// The mention pattern follows the one of room/mentions.py, which is adapted from Zulip, zerver/lib/mention.py.
// Source: https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/mention.py
// License: Apache-2.0. Copyright lines and the list of changes: notices/room-mentions.txt.
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { memberName } from "./members.js";

const WHOLE_ROOM = ["everyone", "all"];
const MAX_MENTIONS = 8;

// What may stand before the "@" is checked by hand: older iOS versions refuse a page with a lookbehind.
const BEFORE = /[\s'"({[<,:;*]/;
const MENTION = /@([A-Za-z0-9-]{2,24})(?![\p{L}\p{N}_@\\-]|[./][\p{L}\p{N}_])/uy;
const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)/;
const QUOTE = /^[ \t]*(?:(?:[-+*]|[0-9]+[.)])[ \t]+)*>/;
// A heading or a list item: a block of one line.
const ONE_LINE = /^(?: {0,3}#{1,6}\s| *(?:[-+*]|[0-9]+[.)])\s+\S)/;

// The lines of the text, each with the place where it begins in `text`.
function linesOf(text) {
  const lines = [];
  let start = 0;
  for (const match of text.matchAll(/([^\r\n]*)(\r\n?|\n|$)/g)) {
    lines.push({ line: match[1], start });
    start += match[0].length;
    if (!match[2]) break;
  }
  return lines;
}

// The paragraphs, headings and list items without fenced code and quoted lines, each with the place where it begins. A
// code span ends with its block.
function blocksOf(text) {
  const blocks = [];
  let paragraph = [];
  let fence = null;
  const end = () => {
    if (paragraph.length) {
      const first = paragraph[0].start;
      const last = paragraph[paragraph.length - 1];
      blocks.push({ text: text.slice(first, last.start + last.line.length), start: first });
    }
    paragraph = [];
  };
  for (const { line, start } of linesOf(text)) {
    const mark = FENCE.exec(line);
    if (fence) {
      if (mark && mark[1][0] === fence[0] && mark[1].length >= fence.length && !mark[2].trim()) fence = null;
      continue;
    }
    const quoted = QUOTE.test(line);
    const alone = ONE_LINE.test(line);
    if (!mark && !quoted && !alone && line.trim()) {
      paragraph.push({ line, start });
      continue;
    }
    end();
    if (mark) fence = mark[1];
    else if (alone && !quoted) blocks.push({ text: line, start });
  }
  end();
  return blocks;
}

// The runs of backticks of a block, by their length: where the runs of one length start.
function runsOf(block) {
  const runs = new Map();
  for (const { 0: run, index } of block.matchAll(/`+/g)) {
    if (!runs.has(run.length)) runs.set(run.length, []);
    runs.get(run.length).push(index);
  }
  return runs;
}

// Where the code span that opens at `start` ends. The closing run is as long as the opening one, or else the next
// shorter length that closes; when nothing closes it, the end of its backticks.
function spanEnd(block, runs, start) {
  let end = start;
  while (block[end] === "`") end += 1;
  for (let length = end - start; length > 0; length -= 1) {
    const close = runs.get(length)?.find(index => index >= end);
    if (close !== undefined) return close + length;
  }
  return end;
}

// Whether the place `at` of a block stands inside a code span that opens before it.
function inSpan(block, at) {
  const runs = runsOf(block);
  for (let place = 0; place < at;) {
    if (block[place] === "`") {
      const end = spanEnd(block, runs, place);
      if (end > at) return true;
      place = end;
    } else if (block[place] === "\\") place += 2;
    else place += 1;
  }
  return false;
}

// Every word after an "@" of a block that is not in a code span and not escaped, in lower case.
function wordsOf({ text: block }) {
  const runs = runsOf(block);
  const words = [];
  for (let at = 0; at < block.length;) {
    if (block[at] === "\\") at += 2;
    else if (block[at] === "`") at = spanEnd(block, runs, at);
    else if (block[at] === "@" && (at === 0 || BEFORE.test(block[at - 1]))) {
      MENTION.lastIndex = at;
      const found = MENTION.exec(block);
      if (found) words.push(found[1].toLowerCase());
      at += found ? found[0].length : 1;
    } else at += 1;
  }
  return words;
}

// Whether the place `at` of a text is prose that a mention can stand in: not a quoted line, not a line inside fenced
// code and not inside a code span. The picker asks this before it offers a choice, so that the page offers as the
// server reads.
export function proseAt(text, at) {
  for (const { text: block, start } of blocksOf(text)) {
    if (at >= start && at <= start + block.length) return !inSpan(block, at - start);
  }
  return false;
}

// A shared handle names one member of either site. The other site decides whether to ask its agent.
const isLocal = member => member.site !== "outside";

// { everyone, named, outside }: whether the text asks the whole room, the members of this site that it names, in the
// order of the text, and whether it names a member of the other site.
export function askedBy(text, everybody) {
  const members = everybody.filter(isLocal);
  const holders = new Map();
  const hold = (handle, member) => { if (typeof handle === "string") holders.set(handle.toLowerCase(), member); };
  const each = (key, read) => {
    for (const member of members) if (Array.isArray(member[key])) for (const item of member[key]) read(item, member);
  };
  // A later line wins. Two members can have had one old handle: a reserved one belongs to the last of them.
  each("handles", hold);
  each("reserved", (entry, member) => hold(entry?.handle, member));
  // A present handle of the other site comes before an old one of this site.
  for (const member of everybody) if (!isLocal(member)) hold(member.handle, member);
  for (const member of members) hold(member.handle, member);

  const words = blocksOf(text).flatMap(wordsOf);
  const found = new Set(words.filter(word => !WHOLE_ROOM.includes(word)).map(word => holders.get(word)).filter(Boolean));
  const named = [...found].slice(0, MAX_MENTIONS);
  return { everyone: words.some(word => WHOLE_ROOM.includes(word)), named: named.filter(isLocal),
    outside: named.some(member => !isLocal(member)) };
}

// Why a member is not asked now, or null.
const awayWord = member => member.state === "offline" ? "offline" : member.muted === true ? "muted"
  : member.paused === true ? "paused" : null;

// The line is empty for a blank draft or a draft that names only members of the other site. When `everybody` is true,
// a draft with no recognized name asks all local agents. A person's name counts for matching the draft.
export function askWords(text, members, everybody = false, persons = []) {
  if (!text.trim()) return "";
  const { everyone, named, outside } = askedBy(text, [...members, ...persons]);
  const own = members.filter(isLocal);
  const whole = own.length > 0 && (everyone || (everybody && !named.length && !outside));
  const agents = named.filter(member => member.role !== "operator");
  const reached = (whole ? own : agents).filter(member => !awayWord(member));
  if (whole) {
    return reached.length === own.length ? `Asks all ${own.length}` : `Asks ${reached.length} of ${own.length}`;
  }
  if (reached.length > 2) return `Asks ${reached.length}`;
  if (reached.length) return `Asks ${reached.map(memberName).join(" and ")}`;
  return agents.map(member => `${memberName(member)} is ${awayWord(member)}`).join(", ")
    || (outside ? "" : "No one is asked");
}

const SAID_AFTER_MS = 1000;
// Long enough for a screen reader to take the words. After that only the button holds them, so they are not read twice.
const SAID_FOR_MS = 3000;

// The words as a button that opens the "@" list, in a place that is there the whole time. `words` is "" while a reason of
// the send has the line. `field` gives the text field.
export function Asks({ words, draft, field, onPress }) {
  const [said, setSaid] = useState("");
  const last = useRef("");
  const button = useRef(null);
  const empty = !draft.trim();
  useEffect(() => {
    if (empty) {
      last.current = "";
      setSaid("");
    }
    if (!words) return undefined;
    // Each key starts the wait again.
    const timer = setTimeout(() => {
      if (words === last.current) return;
      last.current = words;
      setSaid(words);
    }, SAID_AFTER_MS);
    return () => clearTimeout(timer);
  }, [words, draft]);
  useEffect(() => {
    if (!said) return undefined;
    const timer = setTimeout(() => setSaid(""), SAID_FOR_MS);
    return () => clearTimeout(timer);
  }, [said]);

  // The focus must not go with the button.
  const focused = button.current !== null && document.activeElement === button.current;
  useLayoutEffect(() => { if (focused && !words) field()?.focus(); }, [words]);

  // The press is stopped so that the field keeps its focus and the phone keyboard stays open.
  return html`
    <div class="asks">${words && html`<button type="button" class="quiet" ref=${button} title=${words} aria-haspopup="listbox"
      onMouseDown=${event => event.preventDefault()} onClick=${onPress}><span>${words}</span></button>`}</div>
    <span class="asks-said visually-hidden" role="status">${said}</span>
  `;
}
