// The feed of a room: the messages the page holds, how a snapshot and an earlier page join them, and their rows.
//
// A row is the Bubble of messages/bubble.js, the same as in a one-on-one chat, with a face and the line of the sender.
import { request } from "../core/api.js";
import { useStore } from "../core/store.js";
import { renderMarkdown } from "../lib/markdown.js";
import { currentLook } from "../looks.js";
import { Bubble } from "../messages/bubble.js";
import { Receipt } from "../messages/receipt.js";
import { rowClock, rowDate } from "../messages/transcript-view.js";
import { usePerson } from "../settings/person.js";
import { html, useEffect, useLayoutEffect, useMemo, useRef, useState } from "../vendor/preact-htm.js";
import { MessageImage, Preview } from "./image.js";
import { isOwn, markOf, postsOf, sendPostAgain } from "./outbox.js";
import { Face, memberName, pressName, providerWords, text } from "./members.js";
import { roomUi, setRoomUi } from "./state.js";
import { FirstPage, PitchCard, parse, useNameless } from "./pitch.js";

export { roomUi, setRoomUi };

// --- The messages the page holds ---

const record = value => value && typeof value === "object" && !Array.isArray(value) ? value : {};
const cursor = value => Number.isSafeInteger(value) ? value : null;

function validMessages(rows) {
  const known = new Set();
  return (Array.isArray(rows) ? rows : []).filter(item => {
    if (typeof item?.id !== "string" || !Number.isSafeInteger(item.seq) || known.has(item.id)) return false;
    known.add(item.id);
    return true;
  }).sort((a, b) => a.seq - b.seq);
}

// The list after a snapshot. The older messages stay only when the list and the snapshot share a message: else there
// can be a hole between them, and the snapshot replaces the list. "Earlier messages" then reads the hole.
export function joinSnapshot(held, snapshot) {
  const messages = validMessages(snapshot.messages);
  const next = {
    generation: snapshot.room_generation ?? null, source: snapshot.messages, messages,
    earlier: cursor(snapshot.earlier), images: record(snapshot.images),
    loading: null, failed: false,
  };
  if (!held || held.generation !== next.generation) return next;
  const live = new Set(messages.map(item => item.seq));
  if (!held.messages.some(item => live.has(item.seq))) return next;
  const older = held.messages.filter(item => item.seq < messages[0].seq);
  const earlier = older.length ? held.earlier : next.earlier;
  return {
    ...next, earlier, messages: [...older, ...messages],
    images: { ...held.images, ...next.images },
    // A page that is on its way still fits when it starts at the same message.
    loading: earlier === held.earlier ? held.loading : null, failed: held.failed,
  };
}

export function joinPage(feed, page) {
  return {
    ...feed, messages: validMessages([...feed.messages, ...validMessages(page.messages)]),
    earlier: cursor(page.earlier),
    images: { ...record(page.images), ...feed.images },
    loading: null, failed: false,
  };
}

export async function loadEarlier(roomId) {
  const feed = roomUi().feeds[roomId];
  if (!feed || feed.earlier === null || feed.loading !== null) return;
  const before = feed.earlier;
  setRoomUi("feeds", roomId, { ...feed, loading: before, failed: false });
  let page = null;
  try {
    page = await request(`/api/room/history?${new URLSearchParams({ room: roomId, before })}`);
  } catch {
    // Shown beside the button, which stays for another try.
  }
  const current = roomUi().feeds[roomId];
  // The list was replaced while the page was on its way, so the page belongs to a list that is gone.
  if (!current || current.generation !== feed.generation || current.loading !== before) return;
  setRoomUi("feeds", roomId, page ? joinPage(current, page) : { ...current, loading: null, failed: true });
}

// Runs after every write of the store. Joining here and not in the view keeps the list when the view is closed.
export function followSnapshots(state) {
  const rooms = state.rooms ?? {};
  for (const [id, room] of Object.entries(rooms)) {
    const held = roomUi().feeds[id];
    if (Array.isArray(room?.messages) && held?.source !== room.messages) {
      setRoomUi("feeds", id, joinSnapshot(held, room));
    }
  }
  // A room that left the list, or a refused cookie, takes its messages out of the page's memory.
  for (const id of Object.keys(roomUi().feeds)) if (!Object.hasOwn(rooms, id)) setRoomUi("feeds", id, undefined);
}

// --- What this device has seen ---

const seenKey = roomId => `parlor-room:room-seen:${roomId}`;

function storedSeen(roomId) {
  try {
    const value = JSON.parse(localStorage.getItem(seenKey(roomId)));
    return Number.isSafeInteger(value?.seq) ? value : null;
  } catch {
    return null; // Storage can be turned off. The count then lives as long as the page.
  }
}

// The newest `seq` this device showed, or null when it never showed this room.
export function seenSeq(roomId, generation) {
  const seen = roomUi().seen[roomId] ?? storedSeen(roomId);
  return seen && seen.generation === generation ? seen.seq : null;
}

// A deleted room comes never back, so what this browser keeps for it goes.
export function forgetSeen(roomId) {
  try {
    localStorage.removeItem(seenKey(roomId));
  } catch {
    // As above.
  }
  setRoomUi("seen", roomId, undefined);
}
// The same as { generation, seq } or null, for a question to the server before the page knows the generation.
export const seenHere = roomId => roomUi().seen[roomId] ?? storedSeen(roomId);

export function markSeen(roomId, generation, seq) {
  const known = seenSeq(roomId, generation);
  if (known !== null && known >= seq) return;
  const seen = { generation, seq };
  try {
    localStorage.setItem(seenKey(roomId), JSON.stringify(seen));
  } catch {
    // As above.
  }
  setRoomUi("seen", roomId, seen);
}

export const newestSeq = feed => feed?.messages.at(-1)?.seq ?? 0;

// --- One message ---

export function Time({ stamp }) {
  if (!Number.isSafeInteger(stamp) || stamp <= 0) return null;
  const date = new Date(stamp * 1000);
  if (!Number.isFinite(date.getTime())) return null;
  return html`<time dateTime=${date.toISOString()} title=${rowDate.format(date)}>${rowClock.format(date)}</time>`;
}

const HANDLES = /(^|[^\w.@/-])(@([a-z0-9-]{2,24}))(?![\w-])/gi;
const AT_PERSON = "mention at-person";
// The person's name of today, and the word that agents know the person by.
const personWords = name => [name, "operator"].map(word => word.toLowerCase());
const personPattern = name => new RegExp(`(^|[^\\p{L}\\p{N}_.@/-])(@(${
  personWords(name).map(word => word.replace(/[\\^$.*+?()[\]{}|/]/g, "\\$&")).join("|")}))(?![\\p{L}\\p{N}_-])`, "giu");
// What stands there: the person's name for that word, else the name as it was typed.
const personShown = name => typed => typed.toLowerCase() === "@operator" ? `@${name}` : typed;

function markMentions(node, words, pattern = HANDLES, mark = "mention", shown = typed => typed) {
  for (const child of [...node.childNodes]) {
    if (child.nodeType !== 3) {
      // Text in code, in a link or in a quote names nobody, and a name that is marked is done.
      if (!["CODE", "PRE", "A", "BLOCKQUOTE"].includes(child.nodeName) && !child.classList.contains("mention")) {
        markMentions(child, words, pattern, mark, shown);
      }
      continue;
    }
    const parts = [];
    let from = 0;
    for (const match of child.data.matchAll(pattern)) {
      if (!words.includes(match[3].toLowerCase())) continue;
      const at = match.index + match[1].length;
      const mention = document.createElement("span");
      mention.className = mark;
      mention.textContent = shown(match[2]);
      parts.push(child.data.slice(from, at), mention);
      from = at + match[2].length;
    }
    if (parts.length) child.replaceWith(...[...parts, child.data.slice(from)].filter(part => part !== ""));
  }
}

// Puts the name that a message goes to before its text. This is display only: the stored text never has it. A text that
// begins with the same name keeps its own.
function addressTo(box, name, mark) {
  const start = document.createTreeWalker(box, NodeFilter.SHOW_TEXT).nextNode();
  const own = start?.data.slice(0, name.length).toLowerCase() === name.toLowerCase() && !/^[\p{L}\p{N}_-]/u.test(start.data.slice(name.length));
  if (own && start.parentNode.className === mark) return;
  const mention = document.createElement("span");
  if (mark) mention.className = mark;
  mention.textContent = own ? start.data.slice(0, name.length) : name;
  if (own) {
    start.data = start.data.slice(name.length);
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
function drawText(source, handles, to, person) {
  const box = renderMarkdown(source);
  if (person) markMentions(box, personWords(person), personPattern(person), AT_PERSON, personShown(person));
  if (to) addressTo(box, to.name, to.mark);
  if (handles.length) markMentions(box, handles);
  for (const table of box.querySelectorAll(".markdown-table")) table.classList.add("table-scroll");
  const short = box.children.length === 1 && box.firstElementChild.localName === "p"
    && !box.querySelector("code, a, img") && [...box.textContent.trim()].length <= 40;
  return { nodes: [...box.childNodes], short, atPerson: box.querySelector(".at-person") !== null };
}

// Preact owns only the box: the nodes change only with the text, so another redraw leaves a selection alone.
function Copy({ drawn }) {
  const box = useRef(null);
  useLayoutEffect(() => {
    box.current.replaceChildren(...drawn.nodes);
  }, [drawn]);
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
const isNote = item => item.kind === "note";

// Who a message goes to, with the name of today, or null: the person, for an answer to a message of the person; or the
// member of a note. A member without a seat here has its ID as plain text.
function addressee(item, members, person) {
  if (item.to_person === true) return { name: `@${person.name}`, mark: AT_PERSON };
  const id = isNote(item) && Array.isArray(item.mentions) ? item.mentions[0] : null;
  if (typeof id !== "string") return null;
  const handle = text(members.find(member => member.id === id)?.handle);
  return { name: `@${handle ?? id}`, mark: handle !== null ? "mention" : "" };
}

function senderOf(item, members, person) {
  if (item.role === "user") return { ...person, member: null, person };
  if (item.role !== "assistant") return { name: "Room" };
  const member = members.find(({ id }) => id === item.sender_id);
  if (!member) return { role: "agent", name: String(item.sender_id ?? "Unknown"), provider: "agent, not in this room now" };
  // With a chat name of its own the member needs no more words here. Its menu has the handle and the provider.
  const more = text(member.profile?.name) ? {} : { handle: text(member.handle), provider: providerWords(member) };
  return { role: "agent", member, face: member, name: memberName(member), ...more };
}

// Long enough to push the talk around it off the screen.
const isLong = source => source.length > 1500 || source.split("\n").length > 24;

function Message({ item, post, feed, members, snapshot, roomId, direct, onMember, onPerson }) {
  const source = typeof item.text === "string" ? item.text : "";
  const kind = item.role === "system" ? "notice" : "message";
  const person = usePerson();
  const sender = senderOf(item, members, person);
  // In a direct room every message is for the person, so none says it.
  const to = direct ? null : addressee(item, members, person);
  const personName = sender.role === "agent" && !direct ? person.name : null;
  // An @ in the text of a note names nobody.
  const named = Array.isArray(item.mentions) && !isNote(item) ? item.mentions : [];
  // `handles` also holds the old handles that still work. A server from before has only `handle`.
  const handles = members.filter(member => named.includes(member.id))
    .flatMap(member => [member.handle, ...(Array.isArray(member.handles) ? member.handles : [])])
    .filter(text).map(handle => handle.toLowerCase());
  // Both words ask the whole room, in a message of the person only.
  if (sender.role === "operator") handles.push("everyone", "all");
  const drawn = useMemo(() => drawText(source, handles, to, personName), [source, handles.join(" "), to?.name, to?.mark, personName]);
  const [folded, setFolded] = useState(false);
  // Only a sender that is in the room now has a member, and the person never has one.
  const pitch = useMemo(() => sender.member && !isNote(item) ? parse(source) : null, [source, !sender.member, item.kind]);
  const image = feed.images[item.id];
  const mark = markOf(item, post);
  const face = kind !== "notice" && html`<${Face} member=${sender.person ?? sender.face} onClick=${(sender.member || sender.person) && pressName} />`;
  const head = kind !== "notice" && html`<div class="by">
      ${sender.member ? html`<button type="button" class="name" aria-haspopup="menu"
        onClick=${event => onMember(sender.member, event.currentTarget)}>${sender.name}</button>`
        : sender.person ? html`<button type="button" class="name" aria-haspopup="dialog" title="Your name and icon"
          onClick=${onPerson}>${sender.name}</button>`
        : html`<span class="name">${sender.name}</span>`}
      ${" "}${sender.handle && html`<span class="handle">@${sender.handle}</span>`}
      ${" "}${sender.provider && html`<span class="provider">${sender.provider}</span>`}
      ${" "}<${Time} stamp=${item.timestamp} />
    </div>`;
  return html`
    <${Bubble} id=${item.id} kind=${kind} role=${sender.role} face=${face} head=${head}
      after=${mark && html`<${Receipt} ...${mark} again=${() => sendPostAgain(roomId, item.id)} />`} data-color=${(sender.member ?? sender.person)?.color}
      data-short=${drawn.short && !image && !item.ref && !pitch ? "true" : undefined} data-folded=${folded ? "true" : undefined} data-seq=${item.seq}
      data-note=${isNote(item) ? "true" : undefined} data-to-person=${drawn.atPerson ? "true" : undefined}>
      <${Copy} drawn=${drawn} />
      ${kind === "notice" && html`<${Time} stamp=${item.timestamp} />`}
      <${Reference} item=${item} links=${snapshot.room?.links} />
      ${image && html`<${MessageImage} item=${item} image=${image} roomId=${roomId} senderName=${sender.name} />`}
      ${isLong(source) && html`<button type="button" class="fold quiet" aria-expanded=${String(!folded)}
        onClick=${() => setFolded(!folded)}>${folded ? "Show all" : "Show less"}</button>`}
      ${pitch && html`<${PitchCard} roomId=${roomId} member=${sender.member} pitch=${pitch} />`}
      ${post?.image && html`<figure class="image"><${Preview} file=${post.image} /></figure>`}
    </${Bubble}>
  `;
}

// An acknowledgement ("On it.") stays in the data: the busy sign at the face says as much. So does an entry of a
// kind that this page does not know.
export const isShown = item => item.kind === "message" || item.kind === "notice" || isNote(item);

// --- The list ---

// This close to the end counts as the end: a reader who is there wants to see the next message.
const NEAR_END = 40;
const atEnd = node => node.scrollHeight - node.scrollTop - node.clientHeight <= NEAR_END;

// Where the reader is: the first message in view and its distance from the top edge.
function placeOf(node) {
  const { top } = node.getBoundingClientRect();
  for (const row of node.querySelectorAll(".message")) {
    const box = row.getBoundingClientRect();
    if (box.bottom > top) return { end: atEnd(node), id: row.dataset.messageId, offset: box.top - top };
  }
  return { end: atEnd(node), id: null };
}

function returnTo(node, place) {
  for (const row of node.querySelectorAll(".message")) {
    if (row.dataset.messageId !== place.id) continue;
    node.scrollTop += row.getBoundingClientRect().top - node.getBoundingClientRect().top - place.offset;
    return;
  }
}

function EmptyRoom({ members, about, direct, onChoose }) {
  return html`
    <div class="empty-room">
      <div class="faces" aria-hidden="true">${members.map(member => html`<${Face} key=${member.id} member=${member} />`)}</div>
      ${about && html`<p class="room-line">${about}</p>`}
      <p>${direct ? `Every message is for ${memberName(direct)}: no @ is needed.`
        : "No messages yet. Name a member with @ to ask it for a reply."}</p>
      <div class="choices">
        ${members.filter(member => text(member.handle)).map(member => html`<button type="button" class="secondary"
          key=${member.id} onClick=${() => onChoose(member)}>Write to ${memberName(member)}</button>`)}
      </div>
    </div>
  `;
}

export function Feed({ roomId, snapshot, members, about, direct, onMember, onPerson, onChoose, onAsk, onName }) {
  const feed = useStore(state => roomUi(state).feeds[roomId]);
  // Read below through seenSeq; this line draws again when it moves.
  useStore(state => roomUi(state).seen[roomId]);
  const messages = (feed?.messages ?? []).filter(isShown);
  // The person's messages that the room did not show yet stand at the end. The key of a message is the ID that this page
  // gave it, so the copy of the room takes over its row and nothing is drawn anew.
  const posts = useStore(state => postsOf(roomId, state)).filter(post => !messages.some(item => item.client_msg_id === post.id));
  const rows = [...messages.map(item => ({ key: isOwn(item) ? item.client_msg_id : item.id, item })),
    ...posts.map(post => ({ key: post.id, post, item: { id: post.id, kind: "message", role: "user", text: post.text,
      timestamp: post.at, mentions: members.map(member => member.id) } }))];
  // An acknowledgement or an earlier page says that the talk began. A note does not: the person did not speak yet.
  const first = useNameless(roomId, members) && feed?.messages.every(isNote) === true && !posts.length && feed.earlier === null;
  const scroller = useRef(null);
  const opened = useRef(false);
  const pinned = useRef(true);
  // This runs before Preact changes the rows, so it is the place the reader sees now.
  const place = scroller.current && placeOf(scroller.current);
  // The look can arrive after the messages and make them higher. A reader who was at the end stays there.
  const look = useStore(currentLook);
  const drawnIn = useRef(look);
  const follow = !opened.current || !place || place.end || (pinned.current && drawnIn.current !== look);
  const seen = feed ? seenSeq(roomId, feed.generation) : null;
  const arrivals = follow || seen === null ? 0 : messages.filter(item => item.seq > seen && !isNote(item)).length;

  function settle() {
    if (!scroller.current) return; // A scroll event can arrive after the person left the room.
    pinned.current = atEnd(scroller.current);
    if (pinned.current && feed) markSeen(roomId, feed.generation, newestSeq(feed));
  }

  function toEnd() {
    scroller.current.scrollTop = scroller.current.scrollHeight;
    settle();
  }

  // The person's own message is always in sight at the moment it is sent.
  const newest = posts.at(-1)?.id;
  const sentHere = useRef(newest);

  useLayoutEffect(() => {
    drawnIn.current = look;
    if (!feed) return;
    opened.current = true;
    const sent = newest !== undefined && newest !== sentHere.current;
    sentHere.current = newest ?? sentHere.current;
    if (follow || sent) return toEnd();
    returnTo(scroller.current, place);
    settle();
  });

  // The phone keyboard and a growing text field make the feed shorter. A reader at the end stays there.
  useEffect(() => {
    const node = scroller.current;
    const observer = new ResizeObserver(() => {
      if (pinned.current) node.scrollTop = node.scrollHeight;
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  // role=log would read each row aloud. Only the arrival line speaks.
  return html`
    <section class="feed" role="log" aria-live="off" aria-label="Messages" tabindex="0" ref=${scroller} onScroll=${settle}>
      ${feed && feed.earlier !== null && html`<div class="actions">
        <button type="button" class="earlier secondary" disabled=${feed.loading !== null}
          onClick=${() => loadEarlier(roomId)}>${feed.loading !== null ? "Loading…" : "Earlier messages"}</button>
        ${feed.failed && html`<p role="status">Could not load earlier messages. Try again.</p>`}
      </div>`}
      ${first && html`<${FirstPage} roomId=${roomId} members=${members} about=${about} onAsk=${onAsk} onName=${onName} />`}
      ${feed && !rows.length && !first && html`<${EmptyRoom}members=${members} about=${about} direct=${direct}
        onChoose=${onChoose} />`}
      ${feed && rows.map(({ key, item, post }) => html`<${Message} key=${key} item=${item} post=${post} feed=${feed}
        members=${members} snapshot=${snapshot} roomId=${roomId} direct=${direct} onMember=${onMember} onPerson=${onPerson} />`)}
      <div class="new-line" role="status" data-new=${arrivals ? "true" : undefined} key="new-line">
        ${arrivals > 0 && html`<button type="button" class="primary" onClick=${() => {
          toEnd();
          scroller.current.focus({ preventScroll: true });
        }}>${arrivals === 1 ? "1 new message" : `${arrivals} new messages`} <span aria-hidden="true">↓</span></button>`}
      </div>
    </section>
  `;
}
