// One message of a room: its row in the feed, with the sender, the text, the image and the mark.
//
// The row is drawn here and not with MessageRow of messages/row.js: a look needs the parts of a room message
// (`.face`, `.body`, `.by`) in fixed places, and the props of MessageRow have no place for them. Both use
// lib/markdown.js for the text, so model HTML stays plain text here too.
import { can, me } from "../core/me.js";
import { useStore } from "../core/store.js";
import { renderMarkdown } from "../lib/markdown.js";
import { currentLook } from "../looks.js";
import { Receipt } from "../messages/receipt.js";
import { usePerson } from "../settings/person.js";
import { html, useLayoutEffect, useMemo, useRef, useState } from "../vendor/preact-htm.js";
import { MessageImage, Preview } from "./image.js";
import { markOf, sendPostAgain } from "./outbox.js";
import { Face, memberName, pressName, providerWords, text } from "./members.js";
import { PitchCard, parse } from "./pitch.js";

export const record = value => value && typeof value === "object" && !Array.isArray(value) ? value : {};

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
  return {
    role: "agent", member, face: member, name: memberName(member), handle: text(member.handle), provider: providerWords(member),
  };
}

// Long enough to push the talk around it off the screen.
const isLong = source => source.length > 1500 || source.split("\n").length > 24;

// `opens(member)` says whether the menu of a member has anything to offer. `onPerson` is null for a person who changes
// nothing. A name that opens nothing is no button.
export function Message({ item, post, feed, members, snapshot, roomId, opens, onMember, onPerson }) {
  const source = typeof item.text === "string" ? item.text : "";
  const kind = item.role === "system" ? "notice" : "message";
  const account = useStore(state => me(state).account);
  const renames = useStore(state => can("administer", state));
  const look = useStore(currentLook);
  // Without an account there is one owner, who wrote every post. A post that the room did not show yet is of this page.
  const own = account === null || Boolean(post) || item.sender_id === account;
  const sender = senderOf(item, { members, people: feed.people, person: usePerson(), own, face: look?.person });
  const named = Array.isArray(item.mentions) ? item.mentions : [];
  // `handles` also holds the old handles that still work. A server from before has only `handle`.
  const handles = members.filter(member => named.includes(member.id))
    .flatMap(member => [member.handle, ...(Array.isArray(member.handles) ? member.handles : [])])
    .filter(text).map(handle => handle.toLowerCase());
  // Both words ask the whole room, in a message of a person only.
  if (sender.role === "operator") handles.push("everyone", "all");
  const drawn = useMemo(() => drawText(source, handles), [source, handles.join(" ")]);
  const [folded, setFolded] = useState(false);
  // Only a sender that is in the room now has a member, and a person never has one. The card renames the agent.
  const pitched = Boolean(sender.member) && renames;
  const pitch = useMemo(() => pitched ? parse(source) : null, [source, pitched]);
  const image = feed.images[item.id];
  const mark = markOf(item, post);
  const memberOpens = Boolean(sender.member) && opens(sender.member);
  const personOpens = Boolean(sender.person && onPerson);
  return html`
    <article class="message" data-kind=${kind} data-role=${sender.role} data-color=${(sender.member ?? sender.person)?.color}
      data-short=${drawn.short && !image && !item.ref && !pitch ? "true" : undefined} data-folded=${folded ? "true" : undefined}
      data-message-id=${item.id} data-seq=${item.seq}>
      ${kind !== "notice" && html`<${Face} member=${sender.person ?? sender.face}
        onClick=${memberOpens || personOpens ? pressName : undefined} />`}
      <div class="body">
        ${kind !== "notice" && html`<div class="by">
          ${memberOpens ? html`<button type="button" class="name" aria-haspopup="menu"
            onClick=${event => onMember(sender.member, event.currentTarget)}>${sender.name}</button>`
            : personOpens ? html`<button type="button" class="name" aria-haspopup="dialog" title="Your name and icon"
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
