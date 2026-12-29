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
  const slug = text(row?.sender_site) ?? text(item.sender_site) ??
    (member?.site === "outside" ? text(partner?.slug) : null);
  const label = text(item.site_label) ?? (slug && slug === partner?.slug ? text(partner.label) : null);
  return { slug, label: label ?? slug ?? "Outside site", sent: row?.sent };
}

// Adapted from Alibaba ChatUI, MessageStatus/index.tsx, 06c3126ad25a, MIT.
// The stored origin supplies the status directly. There are no timers or actions.
function ExternalMark({ site }) {
  return html`<div class="external-origin">
    <span class="external-chip">External · Information only</span>
    <span><bdi>${site}</bdi></span>
    <span class="external-verified">Origin verified</span>
  </div>`;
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
  const address = origin.slug && handle ? `@${origin.slug}/${handle}` : null;
  const agent = member && role === "agent" ? providerWords(member) : null;
  const model = text(member?.model);
  const color = member?.look ? colorWords([{ id: member.id, color: member.look }]).get(member.id) : member?.color;
  const face = member && { ...member, color };
  const head = html`
    <div class="by">
      <details class="external-sender">
        <summary class="name"><bdi>${name}</bdi></summary>
        <div class="external-details">
          ${address && html`<div><bdi>${address}</bdi></div>`}
          <div><bdi>${origin.label}</bdi></div>
          ${agent && html`<div><bdi>${agent}</bdi></div>`}
          ${model && html`<div><bdi>${model}</bdi></div>`}
          ${origin.sent && html`<div>Sent ${sent} by the site's clock</div>`}
        </div>
      </details>
      ${time}
    </div>
    <${ExternalMark} site=${origin.label} />`;
  return html`
    <${Bubble} id=${item.id} role=${role} name="external-message" face=${html`<${Face} member=${face} />`}
      head=${head} data-seq=${item.seq} data-color=${color} data-other="">
      <${ExternalBody} source=${typeof item.text === "string" ? item.text : ""} />
      ${children}
    </${Bubble}>`;
}
