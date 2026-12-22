// The delivery chip under one of the operator's messages (room design, section 6.4).
//
// DeliveryChip({ item, receipts, members, onShow })
//   item       the message
//   receipts   its value in the `receipts` key: one record for each member ID, or undefined
//   members    the roster of the snapshot
//   onShow     onShow(seq) brings the message with that number into view
// It draws `ul.receipts` with one `li.receipt[data-word]` (`.sign`, `.word`) for each member that the message names, or
// one short summary when it names nobody. Its last entry is the button that opens the list of every member.
import { html, useState } from "../vendor/preact-htm.js";

// The same name as `memberName` of feed.js. It is written again here because feed.js imports this file, and page
// imports run one way. tests/test_room_chip.js holds the two together.
export function receiptName(member) {
  return [member.profile?.name, member.label, member.handle]
    .find(value => typeof value === "string" && value.trim()) ?? member.id;
}

// The word of a record: its sign and its text. The server chose the word; the page only writes it.
const WORDS = new Map(Object.entries({
  muted: ["⊘", "Muted"],
  replied: ["✓", "Replied"],
  declined: ["✕", "Declined"],
  failed: ["!", "Failed"],
  timeout: ["◷", "Timed out"],
  stopped: ["■", "Stopped"],
  working: ["…", "Working"],
  read: ["◉", "Read"],
  delivered: ["→", "Delivered"],
  no_response: ["–", "No response"],
  not_confirmed: ["?", "Not confirmed"],
  woken: ["↑", "Woken"],
  offline: ["○", "Offline"],
  left_to_mailbox: ["□", "Left to the mailbox"],
  waiting: ["◔", "Waiting"],
}));

// A member ended its ask with one of these. Each can say that an action outside the room is not confirmed.
const ENDED = new Set(["replied", "declined", "failed", "timeout", "stopped"]);

// The message reached the member. A "stopped" ask proves nothing: the operator can stop it before the member reads.
const REACHED = new Set(["replied", "declined", "failed", "timeout", "working", "read", "delivered"]);

// Why a member waits: the text after "Waiting:", and the line in the list.
const REASONS = new Map(Object.entries({
  busy: ["busy", "The member is busy with something else."],
  reply_limit: ["reply limit", "The member has no reply left for now."],
  floor: ["floor", "The member was woken a short time ago."],
  window: ["window", "The room is outside its active hours."],
  off: ["off", "Waking is off for this member."],
}));

const hasLink = record => Number.isSafeInteger(record.reply_seq);

// { word, sign, text } of one record. `word` is the record's word, or a word of the same form where the text says more.
export function receiptWord(record) {
  // `no_response` with a number is an acknowledgement that no final reply followed (room/fanout.py).
  if (record.word === "no_response" && hasLink(record)) return { word: "no_final_reply", sign: "–", text: "No final reply" };
  const [sign, text] = WORDS.get(record.word) ?? [];
  if (!text) return { word: "unknown", sign: "?", text: "Unknown" };
  if (ENDED.has(record.word) && record.outcome) {
    return { word: `${record.word}_not_confirmed`, sign: "?", text: `${text}, outcome not confirmed` };
  }
  const reason = record.word === "waiting" && REASONS.get(record.reason);
  return { word: record.word, sign, text: reason ? `${text}: ${reason[0]}` : text };
}

// { rows, shown, summary }: a row for every member with a record, in roster order; the rows that show while the list is
// closed; and the summary that stands in their place when the message names nobody.
export function receiptRows(item, receipts, members) {
  const records = receipts && typeof receipts === "object" ? receipts : {};
  const known = members.filter(member => Object.hasOwn(records, member.id));
  // A member that left the roster keeps its receipt, with its ID as the name.
  const gone = Object.keys(records).filter(id => !known.some(member => member.id === id)).map(id => ({ id }));
  const rows = [...known, ...gone].filter(member => records[member.id])
    .map(member => ({ member, record: records[member.id], ...receiptWord(records[member.id]) }));
  const named = rows.filter(row => Array.isArray(item.mentions) && item.mentions.includes(row.member.id));
  // With one member, as in a direct room, every message is for that member.
  if (named.length || members.length === 1) return { rows, shown: named.length ? named : rows, summary: null };

  const count = rows.filter(({ record, word }) => REACHED.has(record.word) || word === "no_final_reply").length;
  const same = rows.length > 0 && rows.every(row => row.word === rows[0].word);
  const word = count ? "delivered" : same ? rows[0].word : "waiting";
  const sign = count || !same ? WORDS.get(word)[0] : rows[0].sign;
  return { rows, shown: [], summary: { word, sign, text: `Delivered to ${count} of ${rows.length}` } };
}

const fullDate = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

function Earliest({ stamp }) {
  // The server's time can have a fraction. The next full second is never too early.
  const date = new Date(Number.isFinite(stamp) && stamp > 0 ? Math.ceil(stamp) * 1000 : NaN);
  if (Number.isNaN(date.getTime())) return null;
  return html`<span class="receipt-detail">Earliest time: <time dateTime=${date.toISOString()}>${fullDate.format(date)}</time></span>`;
}

function Details({ record }) {
  const reason = record.word === "waiting" && REASONS.get(record.reason);
  const image = { fetched: "Image fetched", not_fetched: "Image not fetched" }[record.image];
  return html`
    ${reason && html`${" "}<span class="receipt-detail">${reason[1]}</span>`}
    ${record.word === "waiting" && html`${" "}<${Earliest} stamp=${record.earliest} />`}
    ${image && html`${" "}<span class="receipt-detail">${image}</span>`}
  `;
}

function Receipt({ row, open, onShow }) {
  const { member, record, word, sign, text } = row;
  const target = record.word === "replied" ? "Show the reply" : "Show the acknowledgement";
  return html`
    <li class="receipt" data-word=${word}>
      <span class="sign" aria-hidden="true">${sign}</span>
      ${" "}<span class="receipt-member">${receiptName(member)}</span>
      ${open && member.handle && html`${" "}<span class="handle">@${member.handle}</span>`}
      ${" "}<span class="word">${hasLink(record)
        ? html`<button type="button" class="quiet" title=${target} onClick=${() => onShow(record.reply_seq)}>${text}</button>`
        : text}</span>
      ${open && html`<${Details} record=${record} />`}
    </li>
  `;
}

export function DeliveryChip({ item, receipts, members, onShow }) {
  const [open, setOpen] = useState(false);
  const { rows, shown, summary } = receiptRows(item, receipts, members);
  if (!rows.length) return null;
  // Safari takes the list role away from a list without markers, so the role is written.
  return html`
    <ul class="receipts" role="list" aria-label="Delivery" data-open=${open ? "true" : undefined}>
      ${(open ? rows : shown).map(row => html`<${Receipt} key=${row.member.id} row=${row} open=${open} onShow=${onShow} />`)}
      ${!open && summary && html`<li class="receipt" data-word=${summary.word}>
        <span class="sign" aria-hidden="true">${summary.sign}</span> <span class="word">${summary.text}</span>
      </li>`}
      <li class="receipt-more"><button type="button" class="quiet" aria-expanded=${String(open)}
        onClick=${() => setOpen(!open)}>Delivery details</button></li>
    </ul>
  `;
}
