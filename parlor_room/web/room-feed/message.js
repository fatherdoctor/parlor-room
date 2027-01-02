// One message of a room: its row in the feed, with the sender, the text, the image and the mark.
//
// A row is the Bubble of messages/bubble.js, the same as in a one-on-one chat, with a face and the line of the sender.
// lib/markdown.js draws the text, so model HTML stays plain text here too.
import { writeDraft } from "../composer/box.js";
import { request } from "../core/api.js";
import { can, me } from "../core/me.js";
import { useStore } from "../core/store.js";
import { renderMarkdown } from "../lib/markdown.js";
import { currentLook } from "../looks.js";
import { Bubble } from "../messages/bubble.js";
import { NotSentMenu } from "../messages/not-sent.js";
import { Receipt } from "../messages/receipt.js";
import { addCodeBar } from "../messages/row.js";
import { rowClock, rowDate } from "../messages/transcript-view.js";
import { usePerson } from "../settings/person.js";
import { html, render, useLayoutEffect, useMemo, useRef, useState } from "../vendor/preact-htm.js";
import { External, externalOrigin } from "./external.js";
import { MessageImage, Preview } from "./image.js";
import { markOf, sendPostAgain } from "./outbox.js";
import { Face, formalName, memberName, pressName, providerWords, text } from "./members.js";
import { PitchCard, parse } from "./pitch.js";

export const record = value => value && typeof value === "object" && !Array.isArray(value) ? value : {};

// --- A message in a room shared with another site ---

// Why a message stayed here, for the menu at "Not sent".
const NOT_SENT = new Map([
  ["secret", "It looks like a password or key."],
  ["unsupported", "The other side needs a newer Parlor."],
  ["not_confirmed", "The other side has not confirmed you yet."],
]);
const NOT_TAKEN = new Map([
  ["rate", "over their limit"],
  ["paused", "paused there"],
  ["muted", "muted there"],
  ["window", "outside their hours"],
  ["late", "too late"],
  ["unknown_member", "not confirmed there"],
  ["shape", "invalid message format"],
  ["unknown_type", "message type not recognized there"],
  ["unknown_kind", "message kind not recognized there"],
  ["skipped", "skipped there"],
]);
const STAYED = "It stayed here.";
const CHECK_STOPPED = "The secret check cannot run. It goes out by itself when that is repaired.";
const ON_ITS_WAY = { delivery: "sent", sign: false };

// What one `outbound` entry of the snapshot, {state, why?}, says at its message: a receipt mark, a status note,
// or a reason for the menu when it was not sent. `edit` says that the text can go out again as a new message.
// Null when the entry says nothing.
function crossingOf(entry) {
  const { state, why } = record(entry);
  switch (state) {
    case "taken":
      return { delivery: "delivered", sign: true };
    case "published":
      return { delivery: "sent", sign: true };
    case "unconfirmed":
      return { note: "Not confirmed" };
    case "not_taken": {
      const refusal = NOT_TAKEN.get(why);
      return { note: refusal ? `Not taken: ${refusal}` : "Not taken" };
    }
    case "queued":
      return ON_ITS_WAY;
    case "waiting":
      return why === "access" || why === "secret_files" ? { reason: CHECK_STOPPED, edit: false } : ON_ITS_WAY;
    case "not_sent":
      return { reason: NOT_SENT.get(why) ?? STAYED, edit: true };
    default:
      return null;
  }
}

// Puts a text into the message box of the room, or answers why not. It sends nothing.
function editAgain(roomId, source) {
  let full = false;
  writeDraft(roomId, draft => {
    full = Boolean(draft);
    return full ? draft : source;
  });
  return full ? "Send or clear your draft first." : "";
}

// Removes a message, or answers with the words of the refusal. The words stand in the exchange folder, and only a refusal
// asks for them: a room that is not shared loads nothing of that folder.
async function removeMessage(roomId, seq) {
  try {
    await request("/api/exchange/delete", { room: roomId, seq });
    return "";
  } catch (error) {
    return (await import("../exchange/status.js")).errorText(error);
  }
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
    return html`<${External} item=${item} member=${member} origin=${origin}
      time=${html`<${Time} stamp=${item.timestamp} />`} sent=${html`<${Time} stamp=${origin.sent} />`}>
      <${Reference} item=${item} links=${snapshot.room?.links} />
    </${External}>`;
  }
  return html`<${LocalMessage} ...${props} />`;
}

// A dialog that leaves the document for a moment is not modal any more, and a refresh of the feed can move a row. So the
// menu is drawn outside of the feed, and drawn again with each draw of its row, which keeps its reason and entries current.
function OutsideMenu(props) {
  const host = useRef(null);
  useLayoutEffect(() => {
    const node = document.createElement("div");
    node.style.display = "contents";
    (props.opener.closest(".room") ?? document.body).append(node);
    host.current = node;
    return () => { render(null, node); node.remove(); };
  }, []);
  useLayoutEffect(() => { render(html`<${NotSentMenu} ...${props} />`, host.current); });
  return null;
}

// `opens(member)` says whether the menu of a member has anything to offer. `onPerson` is null for a person who changes
// nothing. A name that opens nothing is no button.
function LocalMessage({ item, post, feed, follows, continuation, members, snapshot, roomId, direct, opens, onMember, onPerson }) {
  const source = typeof item.text === "string" ? item.text : "";
  const kind = item.role === "system" ? "notice" : "message";
  const account = useStore(state => me(state).account);
  const administers = useStore(state => can("administer", state));
  const writes = useStore(state => can("write", state));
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
  const pitched = Boolean(sender.member) && administers && !isNote(item);
  const pitch = useMemo(() => pitched ? parse(source) : null, [source, pitched]);
  const image = feed.images[item.id];
  // In a shared room the mark says whether the message arrived at the other site, and only the snapshot knows that.
  const shared = snapshot.room?.kind === "shared" || Boolean(snapshot.exchange);
  const outbound = record(snapshot.exchange?.outbound);
  const crossing = shared && !post ? crossingOf(outbound[item.seq]) : null;
  // The owner of a page without accounts wrote every post, but no answer of an agent.
  const mine = own && item.role === "user";
  // Only a person who may administer sees the options for a message that stayed here.
  const unsent = crossing?.reason && administers ? crossing : null;
  const hereOnly = outbound[item.seq]?.state === "removed" && outbound[item.seq].why === "here_only";
  const mark = shared ? sharedMark() : markOf(item, post);
  const [options, setOptions] = useState(null);
  // The message can go out by itself while its menu is open. The menu then does not come back.
  useLayoutEffect(() => { if (!unsent) setOptions(null); }, [!unsent]);

  function sharedMark() {
    if (post) {
      const way = markOf(item, post);
      return way.line ? way : ON_ITS_WAY;
    }
    if (unsent) return { delivery: "unsent", line: "Not sent.", more: "Check options" };
    if (!mine || !crossing?.delivery) return null;
    return crossing.delivery === "delivered" && !isNewestTaken() ? { ...crossing, sign: false } : crossing;
  }

  // One filled mark says it for the messages before it too. The snapshot goes first: an older part of the talk can be on
  // the page.
  function isNewestTaken() {
    const taken = one => one?.role === "user" && (account === null || one.sender_id === account)
      && outbound[one.seq]?.state === "taken";
    return (snapshot.messages?.findLast(taken) ?? feed.messages?.findLast(taken))?.seq === item.seq;
  }

  function openOptions(button) {
    // The browser gives the focus back to what had it when the menu opened.
    button.focus();
    setOptions(button);
  }

  const optionsMenu = () => html`<${OutsideMenu} reason=${unsent.reason} opener=${options} onClose=${() => setOptions(null)} entries=${[
    unsent.edit && writes && { words: "Edit and send again", act: () => editAgain(roomId, source),
      then: () => options.closest(".room")?.querySelector(".composer textarea")?.focus() },
    administers && { words: "Remove", act: () => removeMessage(roomId, item.seq) },
  ].filter(Boolean)} />`;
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
      after=${mark && html`<${Receipt} ...${mark} again=${unsent ? openOptions : () => sendPostAgain(roomId, item.id)} />
        ${unsent && options && optionsMenu()}`} data-color=${(sender.member ?? sender.person)?.color}
      data-marked=${shared && mark?.sign ? "" : undefined}
      data-short=${drawn.short && !image && !item.ref && !pitch ? "true" : undefined} data-folded=${folded ? "true" : undefined} data-seq=${item.seq}
      data-follows=${follows ? "" : undefined}
      data-other=${item.role === "user" && !own ? "" : undefined}
      data-note=${isNote(item) ? "true" : undefined} data-to-person=${drawn.atPerson ? "true" : undefined}>
      <${Copy} drawn=${drawn} codeBars=${sender.role === "agent"} />
      ${kind === "notice" && html`<${Time} stamp=${item.timestamp} />`}
      <${Reference} item=${item} links=${snapshot.room?.links} />
      ${(mine || item.role === "assistant" && administers) && crossing?.note && html`<p class="exchange-note" role="status">${crossing.note}</p>`}
      ${hereOnly && html`<p class="exchange-note">Removed here only</p>`}
      ${image && html`<${MessageImage} item=${item} image=${image} roomId=${roomId} senderName=${sender.name} />`}
      ${isLong(source) && html`<button type="button" class="fold quiet" aria-expanded=${String(!folded)}
        onClick=${() => setFolded(!folded)}>${folded ? "Show all" : "Show less"}</button>`}
      ${pitch && html`<${PitchCard} roomId=${roomId} member=${sender.member} pitch=${pitch} />`}
      ${post?.image && html`<figure class="image"><${Preview} file=${post.image} /></figure>`}
    </${Bubble}>
  `;
}
