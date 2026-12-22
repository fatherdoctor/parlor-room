// The feed of a room: the messages the page holds, how a snapshot and an earlier page join them, and their rows.
//
// The rows are drawn here and not with MessageRow of messages/row.js: a look needs the parts of a room message
// (`.face`, `.body`, `.by`) in fixed places, and the props of MessageRow have no place for them. Both use
// lib/markdown.js for the text, so model HTML stays plain text here too.
import { request } from "../core/api.js";
import { useStore } from "../core/store.js";
import { renderMarkdown } from "../lib/markdown.js";
import { currentLook } from "../looks.js";
import { Receipt } from "../messages/receipt.js";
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

const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const fullDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function Time({ stamp }) {
  if (!Number.isSafeInteger(stamp) || stamp <= 0) return null;
  const date = new Date(stamp * 1000);
  if (!Number.isFinite(date.getTime())) return null;
  return html`<time dateTime=${date.toISOString()} title=${fullDate.format(date)}>${clock.format(date)}</time>`;
}

function markMentions(node, handles) {
  for (const child of [...node.childNodes]) {
    if (child.nodeType !== 3) {
      // Text in code or in a link names nobody.
      if (!["CODE", "PRE", "A"].includes(child.nodeName)) markMentions(child, handles);
      continue;
    }
    const parts = [];
    let from = 0;
    for (const match of child.data.matchAll(/(^|[^\w.@/-])(@([a-z0-9-]{2,24}))(?![\w-])/gi)) {
      if (!handles.includes(match[3].toLowerCase())) continue;
      const at = match.index + match[1].length;
      const mention = document.createElement("span");
      mention.className = "mention";
      mention.textContent = match[2];
      parts.push(child.data.slice(from, at), mention);
      from = at + match[2].length;
    }
    if (parts.length) child.replaceWith(...parts, child.data.slice(from));
  }
}

function drawText(source, handles) {
  const box = renderMarkdown(source);
  if (handles.length) markMentions(box, handles);
  for (const table of box.querySelectorAll(".markdown-table")) table.classList.add("table-scroll");
  const short = box.children.length === 1 && box.firstElementChild.localName === "p"
    && !box.querySelector("code, a, img") && [...source.trim()].length <= 40;
  return { nodes: [...box.childNodes], short };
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

function senderOf(item, members, person) {
  if (item.role === "user") return { ...person, member: null, person };
  if (item.role !== "assistant") return { name: "Room" };
  const member = members.find(({ id }) => id === item.sender_id);
  if (!member) return { role: "agent", name: String(item.sender_id ?? "Unknown"), provider: "agent, not in this room now" };
  return {
    role: "agent", member, face: member, name: memberName(member), handle: text(member.handle), provider: providerWords(member),
  };
}

// Long enough to push the talk around it off the screen.
const isLong = source => source.length > 1500 || source.split("\n").length > 24;

function Message({ item, post, feed, members, snapshot, roomId, onMember, onPerson }) {
  const source = typeof item.text === "string" ? item.text : "";
  const kind = item.role === "system" ? "notice" : "message";
  const sender = senderOf(item, members, usePerson());
  const named = Array.isArray(item.mentions) ? item.mentions : [];
  const handles = members.filter(member => named.includes(member.id) && text(member.handle))
    .map(member => member.handle.toLowerCase());
  // Both words ask the whole room, in a message of the person only.
  if (sender.role === "operator") handles.push("everyone", "all");
  const drawn = useMemo(() => drawText(source, handles), [source, handles.join(" ")]);
  const [folded, setFolded] = useState(false);
  // Only a sender that is in the room now has a member, and the person never has one.
  const pitch = useMemo(() => sender.member ? parse(source) : null, [source, !sender.member]);
  const image = feed.images[item.id];
  const mark = markOf(item, post);
  return html`
    <article class="message" data-kind=${kind} data-role=${sender.role} data-color=${(sender.member ?? sender.person)?.color}
      data-short=${drawn.short && !image && !item.ref && !pitch ? "true" : undefined} data-folded=${folded ? "true" : undefined}
      data-message-id=${item.id} data-seq=${item.seq}>
      ${kind !== "notice" && html`<${Face} member=${sender.person ?? sender.face} onClick=${(sender.member || sender.person) && pressName} />`}
      <div class="body">
        ${kind !== "notice" && html`<div class="by">
          ${sender.member ? html`<button type="button" class="name" aria-haspopup="menu"
            onClick=${event => onMember(sender.member, event.currentTarget)}>${sender.name}</button>`
            : sender.person ? html`<button type="button" class="name" aria-haspopup="dialog" title="Your name and icon"
              onClick=${onPerson}>${sender.name}</button>`
            : html`<span class="name">${sender.name}</span>`}
          ${" "}${sender.handle && html`<span class="handle">@${sender.handle}</span>`}
          ${" "}${sender.provider && html`<span class="provider">${sender.provider}</span>`}
          ${" "}<${Time} stamp=${item.timestamp} />
        </div>`}
        <${Copy} drawn=${drawn} />
        ${kind === "notice" && html`<${Time} stamp=${item.timestamp} />`}
        <${Reference} item=${item} links=${snapshot.room?.links} />
        ${image && html`<${MessageImage} item=${item} image=${image} roomId=${roomId} senderName=${sender.name} />`}
        ${isLong(source) && html`<button type="button" class="fold quiet" aria-expanded=${String(!folded)}
          onClick=${() => setFolded(!folded)}>${folded ? "Show all" : "Show less"}</button>`}
        ${pitch && html`<${PitchCard} roomId=${roomId} member=${sender.member} pitch=${pitch} />`}
        ${post?.image && html`<figure class="image"><${Preview} file=${post.image} /></figure>`}
      </div>
      ${mark && html`<${Receipt} ...${mark} again=${() => sendPostAgain(roomId, item.id)} />`}
    </article>
  `;
}

// --- Notes ---

const isNote = item => item.kind === "note";

// The rows of the feed: each message alone, and the notes of one agent that follow each other as one row.
export function rowsOf(messages) {
  const rows = [];
  for (const item of messages) {
    const last = rows.at(-1);
    if (last && isNote(item) && isNote(last[0]) && last[0].sender_id === item.sender_id) last.push(item);
    else rows.push([item]);
  }
  return rows;
}

function noteTo(item, members) {
  const id = Array.isArray(item.mentions) ? item.mentions[0] : null;
  if (typeof id !== "string") return null;
  const member = members.find(other => other.id === id);
  return member ? memberName(member) : id;
}

// One note in one line of text. `name` is the sender, before the first line only.
function NoteLine({ item, name, open, members, children }) {
  const source = typeof item.text === "string" ? item.text : "";
  // An @ in a note is text: it names nobody.
  const drawn = useMemo(() => drawText(source, []), [source]);
  const to = noteTo(item, members);
  return html`
    <div class="note-line">
      ${name}${(name || to) && html`<span class="note-to">${to && `${name ? " " : ""}to ${to}`}: </span>`}<${Copy} drawn=${drawn} />
      ${" "}<span class=${open ? undefined : "visually-hidden"}><${Time} stamp=${item.timestamp} /></span>${children}
    </div>
  `;
}

// Lines between agents that ask nobody: small, without a bubble. The row has the newest note. A press opens it: the notes
// before it, the times, and a way to write to the sender.
function Note({ items, members, onMember, onChoose }) {
  const [open, setOpen] = useState(false);
  const sender = senderOf({ ...items[0], role: "assistant" }, members, null);
  const before = items.length - 1;
  function press(event) {
    // A link, a name and a button do their own work, and a text that is being selected is no press.
    if (!event.target.closest("a, button, .face") && !String(getSelection())) setOpen(!open);
  }
  const name = sender.member ? html`<button type="button" class="name" aria-haspopup="menu"
    onClick=${event => onMember(sender.member, event.currentTarget)}>${sender.name}</button>` : html`<span class="name">${sender.name}</span>`;
  // The first note names the row, so that the reader's place and an open row stay when another note joins.
  return html`
    <article class="message" data-kind="note" data-role="agent" data-color=${sender.member?.color}
      data-message-id=${items[0].id} data-seq=${items.at(-1).seq} onClick=${press}>
      <${Face} member=${sender.face} onClick=${sender.member && pressName} />
      <div class="body">
        ${(open ? items : items.slice(-1)).map((item, index) => html`<${NoteLine} key=${item.id} item=${item} open=${open}
          members=${members} name=${index === 0 && name}>
          ${!open && before > 0 && html` <button type="button" class="note-more" aria-expanded="false"
            onClick=${() => setOpen(true)}>and ${before} more</button>`}
        </${NoteLine}>`)}
        ${open && html`<div class="note-line">
          ${sender.member && html`<button type="button" class="note-more" onClick=${() => onChoose(sender.member)}>Write to ${sender.name}</button> `}
          <button type="button" class="note-more" aria-expanded="true" onClick=${() => setOpen(false)}>Show less</button>
        </div>`}
      </div>
    </article>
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
  const rows = [...rowsOf(messages).map(items => ({ key: isOwn(items[0]) ? items[0].client_msg_id : items[0].id, items })),
    ...posts.map(post => ({ key: post.id, post, items: [{ id: post.id, kind: "message", role: "user", text: post.text,
      timestamp: post.at, mentions: members.map(member => member.id) }] }))];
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
      ${feed && rows.map(({ key, items, post }) => isNote(items[0])
        ? html`<${Note} key=${key} items=${items} members=${members} onMember=${onMember} onChoose=${onChoose} />`
        : html`<${Message} key=${key} item=${items[0]} post=${post} feed=${feed}
          members=${members} snapshot=${snapshot} roomId=${roomId} onMember=${onMember} onPerson=${onPerson} />`)}
      <div class="new-line" role="status" data-new=${arrivals ? "true" : undefined} key="new-line">
        ${arrivals > 0 && html`<button type="button" class="primary" onClick=${() => {
          toEnd();
          scroller.current.focus({ preventScroll: true });
        }}>${arrivals === 1 ? "1 new message" : `${arrivals} new messages`} <span aria-hidden="true">↓</span></button>`}
      </div>
    </section>
  `;
}
