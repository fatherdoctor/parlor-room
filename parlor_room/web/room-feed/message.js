// One message of a room: its row in the feed, with the sender, the text, the image and the mark.
//
// A row is the Bubble of messages/bubble.js, the same as in a one-on-one chat, with a face and the line of the sender.
// lib/markdown.js draws the text, so model HTML stays plain text here too.
import { can, me } from "../core/me.js";
import { useStore } from "../core/store.js";
import { renderMarkdown } from "../lib/markdown.js";
import { currentLook } from "../looks.js";
import { Bubble } from "../messages/bubble.js";
import { Receipt } from "../messages/receipt.js";
import { addCodeBar } from "../messages/row.js";
import { rowClock, rowDate } from "../messages/transcript-view.js";
import { usePerson } from "../settings/person.js";
import { html, useLayoutEffect, useMemo, useRef, useState } from "../vendor/preact-htm.js";
import { External, externalOrigin } from "./external.js";
import { MessageImage, Preview } from "./image.js";
import { markOf, sendPostAgain } from "./outbox.js";
import { Face, formalName, memberName, pressName, providerWords, text } from "./members.js";
import { PitchCard, parse } from "./pitch.js";

export const record = value => value && typeof value === "object" && !Array.isArray(value) ? value : {};

// The two lines a shared room adds to a row of the feed, and the words they are made of (design 3.10, F15, F23).
// The row owns its own line, so the words stand here: the feed draws its rows without asking the exchange folder for
// a module, as tests/test_exchange_page_skeleton.js holds the page to. exchange/status.js re-exports these two, so
// the words stand in one place and the names of that folder stay as they are.
const NOT_TAKEN_WAYS = {
  rate: "over their limit",
  paused: "paused there",
  muted: "muted there",
  window: "outside their hours",
  late: "too late",
  unknown_member: "not confirmed there",
};
// The site of the other side, for the one line that names it and for a room whose snapshot has no label yet.
const OTHER_SITE = "the partner";
const named = name => typeof name === "string" && name.trim() !== "";
const placed = (file, of) => Number.isSafeInteger(file) && Number.isSafeInteger(of) && file > 0 && file <= of;
// The state of one own message. `entry` is one `outbound` value of the snapshot: {state, why?}. `unconfirmed` says
// "not confirmed" and infers no failure, and nothing is sent again because of it.
export function outboundLine(entry, partner = OTHER_SITE) {
  if (!entry || typeof entry.state !== "string") return null;
  const { state, why } = entry;
  if (state === "queued") return "Queued";
  if (state === "published") return "Published";
  if (state === "taken") return "Taken";
  if (state === "unconfirmed") return "Not confirmed";
  if (state === "waiting") {
    if (why === "not_confirmed" && named(entry.name)) return `Waits until the other house confirms ${entry.name}`;
    if (why === "access") return "Waits here: the sign-in list cannot be read, so the secret check cannot run";
    if (why === "secret_files" && placed(entry.file, entry.of)) {
      return `Waits here: secret file ${entry.file} of ${entry.of} cannot be read, so the secret check cannot run`;
    }
    return "Waits here";
  }
  if (state === "removed") {
    if (why === "here_only") return "Removed here only";
    if (why === "not_sent") return "Removed from the room. It was not sent.";
    return null;
  }
  if (state === "not_taken") {
    const way = Object.hasOwn(NOT_TAKEN_WAYS, why) ? NOT_TAKEN_WAYS[why] : null;
    return way ? `Not taken: ${way}` : "Not taken";
  }
  if (state === "not_sent") {
    if (why === "not_confirmed" && named(entry.name)) {
      return `Not sent: the other house has not confirmed ${entry.name} yet`;
    }
    if (why === "secret") return "Not sent: looked like a secret; stayed local";
    if (why === "unsupported") return `Not sent: ${partner}'s release does not read this`;
    return "Not sent: it stayed local";
  }
  return null;
}
// A message from the partner that crossed with own messages: `count` is how many of this site's own messages the
// partner had not taken when it wrote. A row that crossed nothing says nothing.
export function crossedLine(count) {
  if (!Number.isSafeInteger(count) || count <= 0) return null;
  return count === 1 ? "Written before your last message arrived there"
    : `Written before your last ${count} messages arrived there`;
}

export function Time({ stamp, className }) {
  if (!Number.isSafeInteger(stamp) || stamp <= 0) return null;
  const date = new Date(stamp * 1000);
  if (!Number.isFinite(date.getTime())) return null;
  return html`<time class=${className} dateTime=${date.toISOString()} title=${rowDate.format(date)}>${rowClock.format(date)}</time>`;
}

const HANDLES = /(^|[^\w.@/-])(@([a-z0-9-]{2,24}))(?![\w-])/gi;
const AT_PERSON = "mention at-person";
// The person's name of today, and the word that agents know the person by. Longest first so a shorter prefix does not
// shadow a longer name.
const personWords = name => [...new Set([name, "operator"].map(word => word.toLowerCase()))]
  .sort((a, b) => b.length - a.length);
const personPattern = name => new RegExp(`(^|[^\\p{L}\\p{N}_.@/-])(@(${
  personWords(name).map(word => word.replace(/[\\^$.*+?()[\]{}|/]/g, "\\$&")).join("|")}))(?![\\p{L}\\p{N}_-])`, "giu");
// What stands there: the person's name, without the "@".
const personShown = name => () => name;

function markMentions(node, words, pattern = HANDLES, mark = "mention", shown = typed => typed, title = () => "") {
  for (const child of [...node.childNodes]) {
    if (child.nodeType !== 3) {
      // Text in code, in a link or in a quote names nobody, and a name that is marked is done.
      if (!["CODE", "PRE", "A", "BLOCKQUOTE"].includes(child.nodeName) && !child.classList.contains("mention")) {
        markMentions(child, words, pattern, mark, shown, title);
      }
      continue;
    }
    const parts = [];
    let from = 0;
    for (const match of child.data.matchAll(pattern)) {
      const word = match[3].toLowerCase();
      if (!words.includes(word)) continue;
      const at = match.index + match[1].length;
      const mention = document.createElement("span");
      mention.className = mark;
      mention.textContent = shown(match[2], word);
      const tip = title(match[2], word);
      if (tip) mention.title = tip;
      parts.push(child.data.slice(from, at), mention);
      from = at + match[2].length;
    }
    if (parts.length) child.replaceWith(...[...parts, child.data.slice(from)].filter(part => part !== ""));
  }
}

// Puts the name that a message goes to before its text. This is display only: the stored text never has it. A text that
// begins with the same name keeps its own.
function addressTo(box, { name, mark, title, prefixes = [] }) {
  const start = document.createTreeWalker(box, NodeFilter.SHOW_TEXT).nextNode();
  if (start && mark && start.parentElement?.className === mark) return;
  const plain = start && !start.parentElement?.closest("code, pre, a, blockquote");
  const matched = plain && prefixes.find(word =>
    start.data.slice(0, word.length).toLowerCase() === word.toLowerCase() && !/^[\p{L}\p{N}_-]/u.test(start.data.slice(word.length)));
  const mention = document.createElement("span");
  if (mark) mention.className = mark;
  if (title) mention.title = title;
  mention.textContent = mark ? name : matched ? start.data.slice(0, matched.length) : name;
  if (matched) {
    start.data = start.data.slice(matched.length);
    start.before(mention);
  } else if (box.firstElementChild?.localName === "p") {
    box.firstElementChild.prepend(mention, " ");
  } else {
    const line = document.createElement("p");
    line.append(mention);
    box.prepend(line);
  }
}

// `person` is the person's name in a message of an agent, else null: each "@name" there is one to the person.
// `mentions` maps each handle in lower case to `{ name, title }` for a member, or null to keep the typed text.
function drawText(source, mentions, to, person) {
  const box = renderMarkdown(source);
  if (person) markMentions(box, personWords(person), personPattern(person), AT_PERSON, personShown(person), typed => typed);
  if (to) addressTo(box, to);
  if (mentions.size) {
    markMentions(box, [...mentions.keys()], HANDLES, "mention",
      (typed, word) => mentions.get(word)?.name ?? typed,
      (_typed, word) => mentions.get(word)?.title ?? "");
  }
  for (const table of box.querySelectorAll(".markdown-table")) table.classList.add("table-scroll");
  const short = box.children.length === 1 && box.firstElementChild.localName === "p"
    && !box.querySelector("code, a, img") && [...box.textContent.trim()].length <= 40;
  return { nodes: [...box.childNodes], short, atPerson: box.querySelector(".at-person") !== null };
}

// Preact owns only the box: the nodes change only with the text, so another redraw leaves a selection alone.
function Copy({ drawn, codeBars }) {
  const box = useRef(null);
  useLayoutEffect(() => {
    box.current.replaceChildren(...drawn.nodes);
    // A code box of an agent has its copy button, as in a one-on-one chat.
    if (codeBars) for (const pre of box.current.querySelectorAll("pre")) addCodeBar(pre);
  }, [drawn, codeBars]);
  return html`<div class="copy markdown" ref=${box}></div>`;
}

// The address comes from the site's own pattern and the ID is encoded, so an agent cannot choose the host or the path.
// An ID of dots only would be a step in the path, which encoding does not change.
export function referenceLink(ref, links) {
  const link = Object.hasOwn(record(links), ref.kind) ? links[ref.kind] : null;
  if (typeof link?.url !== "string" || !/^https?:\/\//i.test(link.url) || !link.url.includes("{id}")
    || !/[^.]/.test(ref.id)) return null;
  return { label: text(link.label) ?? ref.kind, href: link.url.replace("{id}", () => encodeURIComponent(ref.id)) };
}

function Reference({ item, links }) {
  const { ref } = item;
  if (typeof ref?.kind !== "string" || typeof ref.id !== "string") return null;
  const link = referenceLink(ref, links);
  return html`<p class="reference">${link
    ? html`<a href=${link.href} target="_blank" rel="noopener noreferrer" title=${ref.id}>${link.label}</a>`
    : `${ref.kind}: ${ref.id}`}</p>`;
}

// A line between two agents that asks nobody. It looks like every other message; only its kind tells them apart.
export const isNote = item => item.kind === "note";

// Who a message goes to, with the name of today, or null: the person, for an answer to a message of the person; or the
// member of a note. A member without a seat here has its ID as plain text.
function addressee(item, members, person) {
  if (item.to_person === true) return person && { name: person.name, mark: AT_PERSON, title: `@${person.name}` };
  const id = isNote(item) && Array.isArray(item.mentions) ? item.mentions[0] : null;
  if (typeof id !== "string") return null;
  const member = members.find(one => one.id === id);
  const handle = text(member?.handle);
  if (handle === null) return { name: `@${id}`, mark: "", title: "", prefixes: [`@${id}`] };
  const handles = [handle, ...(Array.isArray(member.handles) ? member.handles : [])].filter(text);
  return { name: memberName(member), mark: "mention", title: `@${handle}`,
    prefixes: [...new Set(handles.map(word => `@${word.toLowerCase()}`))].sort((a, b) => b.length - a.length) };
}

// Maps each handle in lower case to `{ name, title }` for a mentioned member, or null for whole-room words (`@everyone`,
// `@all`), which stay as typed. Current handles win over old ones when two members have shared a handle.
function memberMentions(members, named, wholeRoom) {
  const map = new Map();
  const mentioned = members.filter(member => named.includes(member.id));
  const hold = (handle, member) => {
    const word = text(handle);
    if (word) map.set(word.toLowerCase(), { name: memberName(member), title: `@${text(member.handle) ?? word}` });
  };
  for (const member of mentioned) if (Array.isArray(member.handles)) for (const handle of member.handles) hold(handle, member);
  for (const member of mentioned) if (Array.isArray(member.reserved)) for (const entry of member.reserved) hold(entry?.handle, member);
  for (const member of mentioned) hold(member.handle, member);
  if (wholeRoom) {
    map.set("everyone", null);
    map.set("all", null);
  }
  return map;
}

// The name of another person. `people` has the label of each account by its ID. "operator" is the sender of every post
// from before the accounts.
function personLabel(id, people) {
  if (id === "operator") return "Operator";
  return (Object.hasOwn(people, id) ? text(people[id]) : null) ?? "A person who left";
}

// `person` is the reader, `own` says that the reader wrote this post, and `face` is the look's face for a person.
function senderOf(item, { members, people, person, own, face }) {
  if (item.role === "user") {
    // Another person has the role of a person for the look, but no dialog and no menu.
    return own ? { ...person, member: null, person } : { role: "operator", name: personLabel(item.sender_id, people), face: { face } };
  }
  if (item.role !== "assistant") return { name: "Room" };
  const member = members.find(({ id }) => id === item.sender_id);
  if (!member) return { role: "agent", name: String(item.sender_id ?? "Unknown"), provider: "agent, not in this room now" };
  // With a chat name of its own the member needs no more words here. Its menu has the handle and the provider.
  const more = text(member.profile?.name) ? {} : { handle: text(member.handle), provider: providerWords(member) };
  // The formal name goes with the sender for the title of its name; the row still shows the chat name.
  return { role: "agent", member, face: member, name: memberName(member), formal: formalName(member), ...more };
}

// Long enough to push the talk around it off the screen.
const isLong = source => source.length > 1500 || source.split("\n").length > 24;

export function Message(props) {
  const { item, members, snapshot } = props;
  const member = members.find(({ id }) => id === item.sender_id);
  const origin = externalOrigin(item, snapshot.exchange, member);
  if (origin) {
    // F23 and design 3.10: how many of this site's own messages the partner had not taken when it wrote this one,
    // as the `external` key of the snapshot keeps it. A row that crossed nothing says nothing.
    const crossed = crossedLine(record(snapshot.exchange?.external)[item.seq]?.crossed);
    return html`<${External} item=${item} member=${member} origin=${origin}
      time=${html`<${Time} stamp=${item.timestamp} />`} sent=${html`<${Time} stamp=${origin.sent} />`}>
      <${Reference} item=${item} links=${snapshot.room?.links} />
      ${crossed && html`<p class="exchange-note">${crossed}</p>`}
    </${External}>`;
  }
  return html`<${LocalMessage} ...${props} />`;
}

// `opens(member)` says whether the menu of a member has anything to offer. `onPerson` is null for a person who changes
// nothing. A name that opens nothing is no button.
function LocalMessage({ item, post, feed, follows, continuation, members, snapshot, roomId, direct, opens, onMember, onPerson }) {
  const source = typeof item.text === "string" ? item.text : "";
  const kind = item.role === "system" ? "notice" : "message";
  const account = useStore(state => me(state).account);
  const renames = useStore(state => can("administer", state));
  const look = useStore(currentLook);
  const person = usePerson();
  // Without an account there is one owner, who wrote every post. A post that the room did not show yet is of this page.
  const own = account === null || Boolean(post) || item.sender_id === account;
  const sender = senderOf(item, { members, people: feed.people, person, own, face: look?.person });
  // In a direct room every message is for the person, so none says it. Among several people the room does not say yet whose
  // ask an answer is for, so the page does not guess.
  const onlyOne = !direct && account === null;
  const to = isNote(item) || onlyOne ? addressee(item, members, onlyOne ? person : null) : null;
  const personName = sender.role === "agent" && onlyOne ? person.name : null;
  // An @ in the text of a note names nobody.
  const named = Array.isArray(item.mentions) && !isNote(item) ? item.mentions : [];
  // Both words ask the whole room, in a message of a person only.
  const mentions = memberMentions(members, named, sender.role === "operator");
  const mentionKey = JSON.stringify([...mentions]);
  const drawn = useMemo(() => drawText(source, mentions, to, personName),
    [source, mentionKey, to?.name, to?.mark, to?.title, to?.prefixes?.join(" "), personName]);
  const [folded, setFolded] = useState(false);
  // Only a sender that is in the room now has a member, and a person never has one. The card renames the agent.
  const pitched = Boolean(sender.member) && renames && !isNote(item);
  const pitch = useMemo(() => pitched ? parse(source) : null, [source, pitched]);
  const image = feed.images[item.id];
  const mark = markOf(item, post);
  // Design 3.10 and F15: the state of an own message, as the `outbound` key of the snapshot keeps it by the sequence
  // of the message. A message that never left this site has no row of its own in it, and the one line that names the
  // other site takes its label from the snapshot.
  const outbound = outboundLine(record(snapshot.exchange?.outbound)[item.seq], snapshot.exchange?.partner?.label);
  const memberOpens = Boolean(sender.member) && opens(sender.member);
  const personOpens = Boolean(sender.person && onPerson);
  const face = kind !== "notice" && !continuation && html`<${Face} member=${sender.person ?? sender.face}
    onClick=${memberOpens || personOpens ? pressName : undefined} />`;
  // The formal name on hover when it differs from the chat name; a tap on the name already opens the menu.
  const title = sender.formal && sender.formal !== sender.name ? sender.formal : undefined;
  const head = continuation ? html`<span class="visually-hidden">${sender.name}</span>${" "}
    <${Time} stamp=${item.timestamp} className="group-time" />`
    : kind !== "notice" && html`<div class="by">
      ${memberOpens ? html`<button type="button" class="name" aria-haspopup="menu" title=${title}
        onClick=${event => onMember(sender.member, event.currentTarget)}>${sender.name}</button>`
        : personOpens ? html`<button type="button" class="name" aria-haspopup="dialog" title="Your name and icon"
          onClick=${onPerson}>${sender.name}</button>`
        : html`<span class="name" title=${title}>${sender.name}</span>`}
      ${" "}${sender.handle && html`<span class="handle">@${sender.handle}</span>`}
      ${" "}${sender.provider && html`<span class="provider">${sender.provider}</span>`}
      ${" "}<${Time} stamp=${item.timestamp} />
    </div>`;
  return html`
    <${Bubble} id=${item.id} kind=${kind} role=${sender.role} face=${face} head=${head}
      after=${mark && html`<${Receipt} ...${mark} again=${() => sendPostAgain(roomId, item.id)} />`} data-color=${(sender.member ?? sender.person)?.color}
      data-short=${drawn.short && !image && !item.ref && !pitch ? "true" : undefined} data-folded=${folded ? "true" : undefined} data-seq=${item.seq}
      data-follows=${follows ? "" : undefined}
      data-other=${item.role === "user" && !own ? "" : undefined}
      data-note=${isNote(item) ? "true" : undefined} data-to-person=${drawn.atPerson ? "true" : undefined}>
      <${Copy} drawn=${drawn} codeBars=${sender.role === "agent"} />
      ${kind === "notice" && html`<${Time} stamp=${item.timestamp} />`}
      <${Reference} item=${item} links=${snapshot.room?.links} />
      ${outbound && html`<p class="exchange-note">${outbound}</p>`}
      ${image && html`<${MessageImage} item=${item} image=${image} roomId=${roomId} senderName=${sender.name} />`}
      ${isLong(source) && html`<button type="button" class="fold quiet" aria-expanded=${String(!folded)}
        onClick=${() => setFolded(!folded)}>${folded ? "Show all" : "Show less"}</button>`}
      ${pitch && html`<${PitchCard} roomId=${roomId} member=${sender.member} pitch=${pitch} />`}
      ${post?.image && html`<figure class="image"><${Preview} file=${post.image} /></figure>`}
    </${Bubble}>
  `;
}
