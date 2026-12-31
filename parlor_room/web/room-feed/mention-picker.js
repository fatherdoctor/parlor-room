// The mention picker (room design, section 9.3). It only helps the person who writes: the server reads the final text and
// decides whom it asks.
import { writeDraft } from "../composer/box.js";
import { useStore } from "../core/store.js";
import { currentLook, groupFace } from "../looks.js";
import { html, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { proseAt } from "./asks.js";
import { SiteName, externalOrigin } from "./external.js";
import { Face, formalName, memberName, providerWords, roster, stateWords, useMembers } from "./members.js";
import { takesMention } from "./row.js";

const WHOLE_ROOM = ["everyone", "all"];
const HANDLE = /^[a-z0-9-]{2,24}$/i;
// What may stand before the "@", as in room/mentions.py. It is checked by hand: older iOS versions refuse a page with a
// lookbehind.
const BEFORE = /[\s'"({[<,:;*]/;
const startsMention = (text, at) => at === 0 || BEFORE.test(text[at - 1]);

// The mention at the caret: { start, end, query, token }, or null. `query` is the part before the caret and `token` the
// whole word. A letter that no handle has is still part of it, because a person can also type a member's name. A place
// in a quote, in fenced code or in a code span is plain text, as the server reads it, and offers no choice.
export function mentionAt(text, caret) {
  const before = /@([\p{L}\p{N}_-]*)$/u.exec(text.slice(0, caret));
  if (!before || !startsMention(text, before.index)) return null;
  if (!proseAt(text, before.index)) return null;
  const rest = /^[\p{L}\p{N}_-]*/u.exec(text.slice(caret))[0];
  if (text[caret + rest.length] === "/") return null;
  const query = before[1].toLowerCase();
  return { start: before.index, end: caret + rest.length, query, token: query + rest.toLowerCase() };
}

const starts = (value, query) => typeof value === "string"
  && [value, ...value.split(/[^\p{L}\p{N}]+/u)].some(part => part.toLowerCase().startsWith(query));

// The people of both sites in a shared room. They are no agents, so they stand beside `members` and never in it.
const personsOf = snapshot => Array.isArray(snapshot?.persons)
  ? snapshot.persons.filter(person => typeof person?.id === "string") : [];

function memberOrder(snapshot, sessions) {
  const members = roster(snapshot);
  const bySession = new Map(members.filter(member => member.session).map(member => [member.session, member.id]));
  const order = new Set(Array.isArray(snapshot?.called) ? snapshot.called : []);
  for (const entry of sessions) {
    const id = entry.kind === "room"
      ? (entry.form === "direct" ? entry.members?.[0]?.id : undefined)
      : bySession.get(entry.id);
    if (id !== undefined) order.add(id);
  }
  for (const { id } of members) order.add(id);
  return new Map([...order].map((id, rank) => [id, rank]));
}

// A row is { handle, member }, and Everyone has no member. Members of both sites are offered with their short "@handle".
export function choicesFor(mention, snapshot, sessions = [], order = null) {
  const persons = personsOf(snapshot);
  // With one agent no name is needed to ask it, but there can still be a person to name.
  const offers = takesMention(null, snapshot) || (persons.length > 0 && snapshot.room?.form !== "direct");
  if (!mention || !offers) return [];
  const listed = [...roster(snapshot), ...persons];
  const local = new Set(listed.filter(member => member.site !== "outside").map(member => member.handle?.toLowerCase()));
  const shared = snapshot?.exchange?.state === "confirmed";
  const members = listed.filter(member => member.state !== "offline"
    && HANDLE.test(member.handle ?? "") && !WHOLE_ROOM.includes(member.handle.toLowerCase())
    && (member.site !== "outside" || shared && !local.has(member.handle.toLowerCase())));
  if (!members.length) return [];
  const { query, token } = mention;
  const everyone = WHOLE_ROOM.some(word => word.startsWith(query)) ? [{ handle: "everyone", member: null }] : [];
  // A member answers to its handle, its label, its formal name in the chat list and its chat name.
  const found = members.filter(member => [member.handle, member.label, member.list_name, member.profile?.name]
    .some(value => starts(value, query))).map(member => ({ handle: member.handle, member }));
  const ranks = order ?? memberOrder(snapshot, sessions);
  // A handle that starts with the letters is meant more often than one with such a word inside.
  found.sort((a, b) => b.handle.toLowerCase().startsWith(query) - a.handle.toLowerCase().startsWith(query)
    || (ranks.get(a.member.id) ?? ranks.size) - (ranks.get(b.member.id) ?? ranks.size));
  const rows = [...found, ...everyone];
  // Nothing is left to choose in a complete handle, so Enter sends the message.
  const complete = rows.some(row => isRow(row, token));
  return complete && (rows.length === 1 || query !== token) ? [] : rows;
}

const isRow = ({ handle, member }, word) => member ? handle.toLowerCase() === word : WHOLE_ROOM.includes(word);
const rowId = row => `mention-${row.handle}`;

function Choice({ row, selected, onChoose, site }) {
  const { member, handle } = row;
  const look = useStore(currentLook);
  // The first line is the chat name; the second says the formal name when it differs, and the provider words otherwise.
  const chat = member ? memberName(member) : "Everyone";
  const formal = member && formalName(member);
  const state = member && html`<span class="visually-hidden">${stateWords(member)}</span>`;
  // The press must not take the focus from the text, or the phone keyboard would close.
  return html`
    <li class="member" role="option" id=${rowId(row)} aria-selected=${String(selected)} data-color=${member?.color}
      onMouseDown=${event => event.preventDefault()} onClick=${() => onChoose(row)}>
      ${member ? html`<${Face} member=${member} state />` : html`<${Face} member=${{ face: groupFace(look) }} />`}
      <span class="name">${member ? html`<${SiteName} name=${chat} site=${site}>${state}</${SiteName}>` : chat}</span>
      <small><span class="handle">@${handle}</span> · <span class="provider">${member ? (formal && formal !== chat
        ? formal : member.role === "operator" ? "Person" : providerWords(member)) : "all at once"}</span></small>
    </li>
  `;
}

// MentionPicker({ viewId, text, field }), in the slot `composer-extra:room`. ComposerBox gives the props: the ID of the
// room, the draft, and a ref to the text field. It draws `ul.picker`. The focus stays in the text field.
export function MentionPicker({ viewId, text, field }) {
  const room = useStore(state => state.rooms?.[viewId]);
  const sessions = useStore(state => state.sessions);
  const personFace = useStore(currentLook)?.person;
  // The members with the face and the color that the rest of the room shows. A person has the face of the look.
  const snapshot = { ...room, members: useMembers(room),
    persons: personsOf(room).map(person => ({ ...person, face: personFace })) };
  const [mention, setMention] = useState(null);
  // The row that the arrow keys marked, for one query only: other letters start again at the first row.
  const [marked, setMarked] = useState(null);
  // Where the mention starts that Escape or a choice closed. It stays closed until the caret leaves it.
  const closed = useRef(null);
  const keys = useRef(null);
  const order = useRef(null);

  const rows = choicesFor(mention, snapshot, sessions, order.current);
  // Keep the order while the person chooses, even if the room receives a message.
  order.current = rows.length ? order.current ?? memberOrder(snapshot, sessions ?? []) : null;
  const place = mention && `${mention.start} ${mention.query}`;
  const active = rows.find(row => marked?.place === place && marked.handle === row.handle)
    ?? rows.find(row => isRow(row, mention.query)) ?? rows[0] ?? null;
  const activeId = active && rowId(active);

  function look() {
    const node = field.current;
    const inText = node && document.activeElement === node && node.selectionStart === node.selectionEnd;
    const found = inText ? mentionAt(node.value, node.selectionStart) : null;
    if (found?.start !== closed.current) closed.current = null;
    setMention(closed.current === null ? found : null);
  }

  function choose(row) {
    const node = field.current;
    const next = node.value[mention.end];
    // A space ends the handle, so the next word cannot become a part of it. Before a comma or a bracket none is needed.
    const spaced = next === undefined || !/[\s,;:!?)\]}'"*]/.test(next);
    closed.current = mention.start;
    node.focus();
    node.setRangeText(`@${row.handle}${spaced ? " " : ""}`, mention.start, mention.end, "end");
    if (next === " ") node.setSelectionRange(node.selectionEnd + 1, node.selectionEnd + 1);
    writeDraft(viewId, node.value);
    look();
  }

  keys.current = event => {
    if (!active || event.isComposing || event.keyCode === 229) return;
    if (event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (step) {
      const row = rows[(rows.indexOf(active) + step + rows.length) % rows.length];
      setMarked({ place, handle: row.handle });
    } else if (event.key === "Enter" || event.key === "Tab") {
      choose(active);
    } else if (event.key === "Escape") {
      closed.current = mention.start;
      setMention(null);
    } else {
      return;
    }
    // ComposerBox and the chat list leave a handled key alone.
    event.preventDefault();
  };

  useLayoutEffect(() => {
    const node = field.current;
    const { form } = node;
    // On the way down, so that the picker gets the key before ComposerBox does.
    const press = event => {
      if (event.target === node) keys.current(event);
    };
    form.addEventListener("keydown", press, true);
    node.addEventListener("input", look);
    node.addEventListener("blur", look);
    document.addEventListener("selectionchange", look);
    return () => {
      form.removeEventListener("keydown", press, true);
      node.removeEventListener("input", look);
      node.removeEventListener("blur", look);
      document.removeEventListener("selectionchange", look);
    };
  }, []);

  // Another part of the page can change the draft.
  useLayoutEffect(() => { look(); }, [text]);

  // A screen reader follows the marked row while the focus stays in the text.
  useLayoutEffect(() => {
    if (!activeId) return undefined;
    const node = field.current;
    const state = { "aria-autocomplete": "list", "aria-controls": "mention-picker", "aria-activedescendant": activeId };
    for (const [name, value] of Object.entries(state)) node.setAttribute(name, value);
    document.getElementById(activeId)?.scrollIntoView({ block: "nearest" });
    return () => { for (const name of Object.keys(state)) node.removeAttribute(name); };
  }, [activeId]);

  const siteOf = member => externalOrigin({}, room?.exchange, member)?.label ?? null;

  if (!active) return null;
  return html`
    <ul class="picker" id="mention-picker" role="listbox" aria-label="Members to mention">
      ${rows.map(row => html`<${Choice} key=${row.handle} row=${row} selected=${row === active}
        site=${siteOf(row.member)} onChoose=${choose} />`)}
    </ul>
  `;
}
