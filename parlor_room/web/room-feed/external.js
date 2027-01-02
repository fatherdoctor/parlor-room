import { colorWords } from "../looks.js";
import { renderMarkdown } from "../lib/markdown.js";
import { Bubble } from "../messages/bubble.js";
import { html, useLayoutEffect, useRef } from "../vendor/preact-htm.js";
import { Face, memberName, providerWords, text } from "./members.js";

export function externalOrigin(item, exchange, member) {
  const rows = exchange?.external;
  const row = rows && Object.hasOwn(rows, item.seq) ? rows[item.seq] : null;
  // The outside ID survives a cut and the removal of a member from the roster.
  if (!row && member?.site !== "outside" && !text(item.sender_id)?.startsWith("out.")) return null;
  const partner = exchange?.partner;
  const slug = text(row?.sender_site) ?? text(item.sender_site);
  const supplied = text(item.site_label);
  const current = (row || member?.site === "outside") && (!slug || slug === partner?.slug);
  const label = (supplied !== slug ? supplied : null) ?? (current ? text(partner?.label) : null);
  return { label: label ?? "Outside site", sent: row?.sent, crossed: row?.crossed };
}

// The one mark of a member of the other site: a globe of lines on a grid of 16 by 16. `site` is the label that
// `externalOrigin` gives, or null for a local member. The word "blue" lets the look give the color, as for a member.
export function SiteMark({ site }) {
  if (!site) return null;
  const words = `External, ${site}`;
  return html`<span class="site-mark" role="img" data-color="blue" title=${words} aria-label=${words}>
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path
      d="M1.5 8a6.5 6.5 0 1 0 13 0a6.5 6.5 0 1 0-13 0M1.5 8h13M8 1.5C4.6 5 4.6 11 8 14.5M8 1.5C11.4 5 11.4 11 8 14.5" /></svg>
  </span>`;
}

// A name with the mark directly after it. Only the name gives way when the line is too short, so the mark is always
// seen. A local name stays as it is. `children` are the states of the member, for a screen reader.
export function SiteName({ name, site, children }) {
  if (!site) return html`${name}${children}`;
  return html`<span class="site-name"><bdi title=${name}>${name}</bdi>${children}<${SiteMark} site=${site} /></span>`;
}

// Adapted from Alibaba ChatUI, MessageStatus/index.tsx, 06c3126ad25a, MIT.
// The stored origin supplies the status directly. There are no timers or actions.
function OriginFacts({ site }) {
  return html`
    <div><bdi>${site}</bdi></div>
    <div>Information only</div>
    <div>Origin verified</div>`;
}

// Adapted from Hugging Face Chat UI, markedLight.ts, cb524e11a5d6, Apache-2.0.
// Use the room's DOM renderer for the text fallback, with no upgrade to rich content.
function ExternalBody({ source }) {
  const box = useRef(null);
  useLayoutEffect(() => {
    const drawn = renderMarkdown(source);
    for (const table of drawn.querySelectorAll(".markdown-table")) table.classList.add("table-scroll");
    box.current.replaceChildren(...drawn.childNodes);
  }, [source]);
  return html`<div class="copy markdown" ref=${box}></div>`;
}

export function External({ item, member, origin, time, sent, children }) {
  const role = item.role === "user" ? "operator" : "agent";
  const name = text(member?.name) ?? (member ? memberName(member) : role === "operator" ? "Operator" : item.sender_id);
  const handle = text(member?.handle);
  const address = handle ? `@${handle}` : null;
  const agent = member && role === "agent" ? providerWords(member) : null;
  const model = text(member?.model);
  const color = member?.look ? colorWords([{ id: member.id, color: member.look }]).get(member.id) : member?.color;
  const face = member && { ...member, color };
  const head = html`
    <div class="by">
      <details class="external-sender">
        <summary class="name"><${SiteName} name=${name} site=${origin.label} /></summary>
        <div class="external-details">
          <${OriginFacts} site=${origin.label} />
          ${address && html`<div><bdi>${address}</bdi></div>`}
          ${agent && html`<div><bdi>${agent}</bdi></div>`}
          ${model && html`<div><bdi>${model}</bdi></div>`}
          ${origin.sent && html`<div>Sent ${sent} by the site's clock</div>`}
        </div>
      </details>
      ${time}
    </div>`;
  // The partner wrote this reply before the last `crossed` messages of this site had arrived there (F23), so the two
  // orders crossed in transit, and the note under the message says it (design 3.10). A count of none says nothing; a
  // count of one drops the number, as the design's F23 row reads.
  const crossed = origin.crossed ?? 0;
  const note = crossed === 1 ? "Written before your last message arrived there"
    : crossed > 0 ? `Written before your last ${crossed} messages arrived there` : null;
  return html`
    <${Bubble} id=${item.id} role=${role} name="external-message" face=${html`<${Face} member=${face} />`}
      head=${head} data-seq=${item.seq} data-color=${color} data-other="">
      <${ExternalBody} source=${typeof item.text === "string" ? item.text : ""} />
      ${children}
      ${note && html`<p class="exchange-note">${note}</p>`}
    </${Bubble}>`;
}
