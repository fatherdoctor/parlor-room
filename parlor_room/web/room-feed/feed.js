// The feed of a room: the messages the page holds, how a snapshot and an earlier page join them, and their rows.
//
// The rows are drawn here and not with MessageRow of messages/row.js: a look needs the parts of a room message
// (`.face`, `.body`, `.by`) in fixed places, and the props of MessageRow have no place for them. Both use
// lib/markdown.js for the text, so model HTML stays plain text here too.
import { request } from "../core/api.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { renderMarkdown } from "../lib/markdown.js";
import { colorWords, currentLook, faceWords } from "../looks.js";
import { html, useEffect, useLayoutEffect, useMemo, useRef, useState } from "../vendor/preact-htm.js";
import { DeliveryChip } from "./chip.js";
import { MessageImage } from "./image.js";
import { TurnStrip } from "./turn.js";

// This module's own slice. Each part has one value for each room ID.
//   feeds      the messages the page holds (joinSnapshot)
//   seen       { generation, seq }: the newest message this device showed; also in local storage
//   summaries  the last answer of /api/room/summary (row.js)
//   posts      the message on its way to the room (index.js)
const slice = createSlice("ui.room-feed", { feeds: {}, seen: {}, summaries: {}, posts: {} });

export function roomUi(state = getState()) {
  return state["ui.room-feed"];
}

// `undefined` takes the value out.
export function setRoomUi(part, roomId, value) {
  slice.update(ui => {
    if (ui[part][roomId] === value) return ui;
    const { [roomId]: _, ...rest } = ui[part];
    return { ...ui, [part]: value === undefined ? rest : { ...rest, [roomId]: value } };
  });
}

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
    earlier: cursor(snapshot.earlier), receipts: record(snapshot.receipts), images: record(snapshot.images),
    loading: null, failed: false,
  };
  if (!held || held.generation !== next.generation) return next;
  const live = new Set(messages.map(item => item.seq));
  if (!held.messages.some(item => live.has(item.seq))) return next;
  const older = held.messages.filter(item => item.seq < messages[0].seq);
  const earlier = older.length ? held.earlier : next.earlier;
  return {
    ...next, earlier, messages: [...older, ...messages],
    receipts: { ...held.receipts, ...next.receipts }, images: { ...held.images, ...next.images },
    // A page that is on its way still fits when it starts at the same message.
    loading: earlier === held.earlier ? held.loading : null, failed: held.failed,
  };
}

export function joinPage(feed, page) {
  return {
    ...feed, messages: validMessages([...feed.messages, ...validMessages(page.messages)]),
    earlier: cursor(page.earlier),
    receipts: { ...record(page.receipts), ...feed.receipts }, images: { ...record(page.images), ...feed.images },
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

// --- Members ---

const text = value => typeof value === "string" && value.trim() ? value : null;
// A color or a face is a word for the look. Anything else never reaches the markup.
const word = value => typeof value === "string" && /^[a-z]{2,16}$/.test(value) ? value : undefined;

export function roster(snapshot) {
  return Array.isArray(snapshot?.members) ? snapshot.members.filter(member => typeof member?.id === "string") : [];
}

export function memberName(member) {
  return text(member.profile?.name) ?? text(member.label) ?? text(member.handle) ?? member.id;
}

// The roster with the `face` and the `color` of each member as words for the look. Every place that shows a member takes
// both from here, so that they agree.
export function useMembers(snapshot) {
  const look = useStore(currentLook);
  const members = roster(snapshot);
  const faces = faceWords(members.map(({ id, role, profile }) => ({ id, role, face: word(profile?.face) })), look);
  const colors = colorWords(members.map(({ id, role, profile }) => ({ id, role, color: word(profile?.look) })));
  return members.map(member => ({ ...member, face: faces.get(member.id), color: colors.get(member.id) }));
}

export function providerName(member) {
  const name = text(member.provider);
  return name && name[0].toUpperCase() + name.slice(1);
}

export function providerWords(member) {
  const name = providerName(member);
  return name ? `${name} agent` : "Agent";
}

// The person who runs the room is not in the roster.
export function peopleWords(members) {
  return `1 person · ${members.length} ${members.length === 1 ? "agent" : "agents"}`;
}

export function Face({ member }) {
  return html`<span class="face" data-face=${member?.face ?? "blank"} data-color=${member?.color} aria-hidden="true"></span>`;
}

// The members that work now: a runner whose call runs, and the member whose step of a whole-room turn is asking. A step
// that still waits for its wake is not work.
export function workingMembers(snapshot, feed) {
  const working = new Set(roster(snapshot).filter(member => member.running === true).map(member => member.id));
  const { turn } = snapshot;
  if (turn?.state === "running" && Array.isArray(turn.steps)) {
    const asked = feed?.messages.find(item => item.seq === turn.seq);
    for (const step of turn.steps) {
      const waits = feed?.receipts[asked?.id]?.[step.member]?.word === "waiting";
      if (step.state === "working" || (step.state === "asking" && !waits)) working.add(step.member);
    }
  }
  return working;
}

const STATES = {
  offline: ["○", "Offline"], paused: ["‖", "Paused"], muted: ["⊘", "Muted"], working: ["…", "Working"],
  active: ["●", "Active"], still_working: ["⊘", "Muted, still working"],
};

// Each state is an attribute for the look and, always, a sign and a word in the text.
export function memberStates(member, working) {
  const states = ["offline", "paused", "muted", "working"].filter(state => ({
    offline: member.state === "offline", paused: member.paused === true, muted: member.muted === true, working,
  })[state]);
  // A mute stops the next wake and not the work that runs, so the two are one state in words.
  if (working && member.muted === true) states.splice(-2, 2, "still_working");
  return states.length ? states : ["active"];
}

export function StateWords({ states }) {
  return states.map(state => html`<span class="state" data-state=${state} key=${state}>
    <span class="sign" aria-hidden="true">${STATES[state][0]}</span> <span class="word">${STATES[state][1]}</span>
  </span>`);
}

export function MemberCard({ member, working }) {
  const facts = [
    ["Handle", text(member.handle) ? `@${member.handle}` : "None"],
    ["Provider", providerName(member) ?? "Not reported"],
    ["Model", text(member.model) ?? "Not reported"],
    ["Kind", member.kind === "runner" ? "Per-turn runner" : "Live session"],
    ["Label", text(member.label) ?? "None"],
  ];
  return html`
    <div class="member-card" data-color=${member.color}>
      <${Face} member=${member} />
      <dl class="facts">
        ${facts.map(([name, value]) => html`<dt>${name}</dt><dd>${value}</dd>`)}
        <dt>State</dt><dd><${StateWords} states=${memberStates(member, working)} /></dd>
      </dl>
    </div>
  `;
}

// --- One message ---

const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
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

function senderOf(item, members, look) {
  if (item.role === "user") {
    return { role: "operator", name: "You", provider: "Operator", member: null, face: { face: look?.person } };
  }
  if (item.role !== "assistant") return { name: "Room" };
  const member = members.find(({ id }) => id === item.sender_id);
  if (!member) return { role: "agent", name: String(item.sender_id ?? "Unknown"), provider: "agent, not in this room now" };
  return {
    role: "agent", member, face: member, name: memberName(member), handle: text(member.handle), provider: providerWords(member),
  };
}

// Long enough to push the talk around it off the screen.
const isLong = source => source.length > 1500 || source.split("\n").length > 24;

function Message({ item, feed, members, snapshot, roomId, onMember, onShow }) {
  const source = typeof item.text === "string" ? item.text : "";
  const kind = item.kind === "working" || item.role === "system" ? { working: "working" }[item.kind] ?? "notice" : "message";
  const sender = senderOf(item, members, useStore(currentLook));
  const named = Array.isArray(item.mentions) ? item.mentions : [];
  const handles = members.filter(member => named.includes(member.id) && text(member.handle))
    .map(member => member.handle.toLowerCase());
  // Both words ask the whole room, in a message of the person only.
  if (sender.role === "operator") handles.push("everyone", "all");
  const drawn = useMemo(() => drawText(source, handles), [source, handles.join(" ")]);
  const [folded, setFolded] = useState(false);
  const image = feed.images[item.id];
  const { turn } = snapshot;
  return html`
    <article class="message" data-kind=${kind} data-role=${sender.role} data-color=${sender.member?.color}
      data-short=${drawn.short && !image && !item.ref ? "true" : undefined} data-folded=${folded ? "true" : undefined}
      data-message-id=${item.id} data-seq=${item.seq}>
      ${kind !== "notice" && html`<${Face} member=${sender.face} />`}
      <div class="body">
        ${kind !== "notice" && html`<div class="by">
          ${sender.member ? html`<button type="button" class="name" aria-haspopup="dialog"
            onClick=${() => onMember(sender.member.id)}>${sender.name}</button>`
            : html`<span class="name">${sender.name}</span>`}
          ${" "}${kind === "message" && sender.handle && html`<span class="handle">@${sender.handle}</span>`}
          ${" "}${kind === "message" && sender.provider && html`<span class="provider">${sender.provider}</span>`}
          ${" "}${kind === "working" && html`<span class="state">
            <span class="sign" aria-hidden="true">✓</span> <span class="word">Acknowledged</span></span>`}
          ${" "}<${Time} stamp=${item.timestamp} />
        </div>`}
        <${Copy} drawn=${drawn} />
        ${kind === "notice" && html`<${Time} stamp=${item.timestamp} />`}
        <${Reference} item=${item} links=${snapshot.room?.links} />
        ${image && html`<${MessageImage} item=${item} image=${image} roomId=${roomId} senderName=${sender.name} />`}
        ${turn && turn.seq === item.seq && html`<${TurnStrip} turn=${turn} members=${members} roomId=${roomId} />`}
        ${sender.role === "operator" && html`<${DeliveryChip} item=${item} receipts=${feed.receipts[item.id]}
          members=${members} onShow=${onShow} />`}
        ${isLong(source) && html`<button type="button" class="fold quiet" aria-expanded=${String(!folded)}
          onClick=${() => setFolded(!folded)}>${folded ? "Show all" : "Show less"}</button>`}
      </div>
    </article>
  `;
}

// `seq` order, with each acknowledgement moved under the message it answers when the page holds that message.
export function arrange(messages) {
  const answered = new Set(messages.filter(item => item.kind !== "working").map(item => item.seq));
  const lines = new Map();
  for (const item of messages) {
    if (item.kind === "working" && answered.has(item.for_seq)) {
      lines.set(item.for_seq, [...lines.get(item.for_seq) ?? [], item]);
    }
  }
  return messages.flatMap(item => item.kind === "working" ? answered.has(item.for_seq) ? [] : [item]
    : [item, ...lines.get(item.seq) ?? []]);
}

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

function EmptyRoom({ members, onChoose }) {
  return html`
    <div class="empty-room">
      <div class="faces" aria-hidden="true">${members.map(member => html`<${Face} key=${member.id} member=${member} />`)}</div>
      <p>No messages yet. Name a member with @ to ask it for a reply.</p>
      <div class="choices">
        ${members.filter(member => text(member.handle)).map(member => html`<button type="button" class="secondary"
          key=${member.id} onClick=${() => onChoose(member)}>Write to ${memberName(member)}</button>`)}
      </div>
    </div>
  `;
}

export function Feed({ roomId, snapshot, members, onMember, onChoose }) {
  const feed = useStore(state => roomUi(state).feeds[roomId]);
  // Read below through seenSeq; this line draws again when it moves.
  useStore(state => roomUi(state).seen[roomId]);
  const scroller = useRef(null);
  const opened = useRef(false);
  const pinned = useRef(true);
  // This runs before Preact changes the rows, so it is the place the reader sees now.
  const place = scroller.current && placeOf(scroller.current);
  const follow = !opened.current || !place || place.end;
  const seen = feed ? seenSeq(roomId, feed.generation) : null;
  const arrivals = follow || seen === null ? 0 : feed.messages.filter(item => item.seq > seen).length;

  function settle() {
    pinned.current = atEnd(scroller.current);
    if (pinned.current && feed) markSeen(roomId, feed.generation, newestSeq(feed));
  }

  function toEnd() {
    scroller.current.scrollTop = scroller.current.scrollHeight;
    settle();
  }

  useLayoutEffect(() => {
    if (!feed) return;
    opened.current = true;
    if (follow) return toEnd();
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

  function show(seq) {
    scroller.current.querySelector(`[data-seq="${Number(seq)}"]`)?.scrollIntoView({ block: "center" });
  }

  // role=log would read each row aloud. Only the arrival line speaks.
  return html`
    <section class="feed" role="log" aria-live="off" aria-label="Messages" tabindex="0" ref=${scroller} onScroll=${settle}>
      ${feed && feed.earlier !== null && html`<div class="actions">
        <button type="button" class="earlier secondary" disabled=${feed.loading !== null}
          onClick=${() => loadEarlier(roomId)}>${feed.loading !== null ? "Loading…" : "Earlier messages"}</button>
        ${feed.failed && html`<p role="status">Could not load earlier messages. Try again.</p>`}
      </div>`}
      ${feed && !feed.messages.length && html`<${EmptyRoom} members=${members} onChoose=${onChoose} />`}
      ${feed && arrange(feed.messages).map(item => html`<${Message} key=${item.id} item=${item} feed=${feed}
        members=${members} snapshot=${snapshot} roomId=${roomId} onMember=${onMember} onShow=${show} />`)}
      <div class="new-line" role="status" data-new=${arrivals ? "true" : undefined} key="new-line">
        ${arrivals > 0 && html`<button type="button" class="primary" onClick=${() => {
          toEnd();
          scroller.current.focus({ preventScroll: true });
        }}>${arrivals === 1 ? "1 new message" : `${arrivals} new messages`} <span aria-hidden="true">↓</span></button>`}
      </div>
    </section>
  `;
}
