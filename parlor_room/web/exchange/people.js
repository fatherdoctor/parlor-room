// The Exchange window of a room (docs/designs/v05-exchange-room.md, sections 3.3, 3.7, 3.10 and 3.12), in this order: the
// repository, the check digits with their Confirm, both rosters with the asks switch, and the removal and the cut of
// exchange/status.js. The server decides every change. This part shows what it answered, and draws every name as text.
//
// GET /api/exchange/status?room=   {exchange, carrier}, and for an owner alone {revision, pending_confirm, repository}
// GET /api/exchange/members?room=  {pair, local, outside, takes, roster_refusal}
// The first answers for a room whose pairing has not started with the state `unpaired` (the word of UNPAIRED in
// exchange/api.py), no pair and a null revision, and the second with a null pair and two empty rosters: the room still opens, and the
// line below names the command that starts the pairing in its own words (exchange/status.js PAIR_COMMAND).
// POST /api/exchange/confirm       {room, pair, revision}
// POST /api/exchange/asks          {room, member_id, on, revision}
import { answered, request } from "../core/api.js";
import { touchRefusal } from "../core/touch.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";
import { PARTNER, UNPAIRED, PAIR_COMMAND, ThisLink, linkLine } from "./status.js";

const WAIT_MS = 20000;
const PAIRING = "pairing";
const ASKS_NOTE = "exchange-asks-note";
const SIX_DIGITS = /^\d{3} \d{3}$/;

// The sentence of one refusal code of the exchange API. exchange/status.js says the same of the same word at its
// own buttons, and tests/test_exchange_page.js builds its table from this map, so the two stay together.
export const REFUSED = {
  exchange_state: "Nothing was changed: this is not open any more. It was changed, or it was confirmed here already.",
  exchange_cut: "Nothing was changed: the pairing is cut off.",
  handle_taken: "Taken here: another member of that site has this handle or this name, or the word is reserved.",
  no_free_place: "No free place: this room takes no more outside members now.",
  invalid_setting: "Nothing was changed: this switch is only for an agent of this site.",
  stale_revision: "Changed meanwhile. Look at it again before you decide.",
  no_exchange: "Nothing was changed: the exchange of this room is not running.",
};

function refusal(error) {
  // core/touch.js has the words for these three.
  if (["touch_cancelled", "touch_failed", "passkey_needed"].includes(error.error)) return error.message;
  if (touchRefusal(error.error)) return touchRefusal(error.error);
  if (Object.hasOwn(REFUSED, error.error ?? "")) return REFUSED[error.error];
  if (error.status === 401) return "You are signed out. Nothing was changed.";
  if (error.status === 403) return "Only an owner may do this. Nothing was changed.";
  // The change can have been made although its answer was lost.
  if (error.status === undefined) return "No answer came. Look at the state before you try again.";
  return "Could not save. Try again.";
}

const ROSTER_REFUSALS = {
  secret: "It looks like a password or key.",
  access: "The secret check cannot run.",
  secret_files: "The secret check cannot run.",
  handle_taken: REFUSED.handle_taken,
  no_free_place: REFUSED.no_free_place,
  exchange_state: REFUSED.exchange_state,
  exchange_unavailable: "Could not save. Try again.",
};

const isConfirmed = row => row.state === "confirmed" && row.confirmed_rev === row.rev;
const memberFacts = row => [row.handle && `@${row.handle}`, row.role === "agent" ? "Agent" : "Person"];
const openOne = pending => JSON.stringify([pending.pair, pending.epoch, pending.kind]);

// One open confirmation. The caller gives it a new `key` with other digits, so the box is never set for digits that the
// owner did not see.
function Pairing({ pending, given, busy, onConfirm }) {
  const [compared, setCompared] = useState(false);
  const rekey = pending.kind === "rekey";
  const readable = typeof pending.digits === "string" && SIX_DIGITS.test(pending.digits);
  return html`
    <div class="account-question" data-pairing=${pending.kind}>
      <h4>${rekey ? "Confirm the key change" : "Confirm the pairing"}</h4>
      <p>With <strong><bdi>${pending.partner_label}</bdi></strong></p>
      ${given ? html`<p>You confirmed. The change is complete when the other site confirmed too.</p>` : !readable ? html`
        <p>The number cannot be shown, so there is nothing to confirm.</p>
      ` : html`
        <p data-digits>${pending.digits.split(" ").map((group, place) => [place ? " " : "", html`<code>${group}</code>`])}</p>
        <p class="dialog-note">Compare this number with the other owner, by phone or in person. If it differs, do not
          confirm.</p>
        ${pending.distrust ? html`<p class="dialog-note">Confirm closes the old key at once. Messages under it that did not
          arrive here yet are not taken.</p>` : null}
        <label class="account-choice">
          <input type="checkbox" checked=${compared} onChange=${event => setCompared(event.target.checked)} />
          <span>We both see this number</span>
        </label>
        <button type="button" class="primary" disabled=${!compared} onClick=${onConfirm}>${busy ? "Confirming…" : "Confirm"}</button>
      `}
    </div>
  `;
}

function Member({ row, state, note, children }) {
  const facts = [...memberFacts(row), state].filter(Boolean).join(" · ");
  return html`
    <div data-member=${row.crossing_id} role="group" aria-label=${row.name} tabindex="-1">
      <p><strong class="account-name"><bdi>${row.name}</bdi></strong> <span class="account-facts">${facts}</span></p>
      ${children}
      <p class="dialog-note" role="status">${note}</p>
    </div>
  `;
}

function OutsideMember({ row }) {
  const facts = memberFacts(row).filter(Boolean).join(" · ");
  const blocked = row.taken_here ? "Taken here" : row.no_free_place ? "No free place" : null;
  return html`
    <div data-member=${row.crossing_id} role="group" aria-label=${row.name}>
      <p><strong class="account-name"><bdi>${row.name}</bdi></strong> <span class="account-facts"><bdi>${facts}</bdi></span></p>
      ${blocked ? html`<p class="dialog-note">${blocked}</p>` : null}
    </div>
  `;
}

// What the switch means stands once, under the heading of this site's members.
function Asks({ on, partner, onPick }) {
  return html`
    <label class="account-choice">
      <input type="checkbox" role="switch" checked=${on} aria-describedby=${ASKS_NOTE} onChange=${onPick} />
      <span>Everyone of ${partner} may ask</span>
    </label>
  `;
}

function People({ room }) {
  const [status, setStatus] = useState(null);
  const [roster, setRoster] = useState(null);
  const [failed, setFailed] = useState(null); // null, "absent" when no exchange runs for the room, or "failed".
  const [busy, setBusy] = useState(null); // The part whose change is on its way: PAIRING or a crossing ID.
  const [note, setNote] = useState(null); // {id, words}: what the last change came to, and at which part.
  const [asked, setAsked] = useState(null); // {id, on}: a switch that was moved and has no answer yet.
  const [given, setGiven] = useState(null); // The confirmation that this page gave. It stays open until the partner gave its own.
  const [cut, setCut] = useState(null); // The pair that this page cut, also when the new state could not be read.
  const root = useRef(null);
  const turns = useRef(0);
  const sending = useRef(false);
  const goBack = useRef(null);

  // Whether the state came. Only the newest answer is shown. The digits must not wait for a roster that cannot be read.
  // With `keep` a failed read leaves what is shown: the removal and the cut stay within reach, with their note.
  async function load(keep = false) {
    const turn = ++turns.current;
    const ask = name => answered(request(`/api/exchange/${name}?room=${encodeURIComponent(room)}`), WAIT_MS);
    const [state, members] = await Promise.allSettled([ask("status"), ask("members")]);
    // A room whose pairing has not started has no partner to state, and that is not a failure: its state says it and
    // the banner above names the command that starts it (exchange/api.py UNPAIRED, exchange/status.js pairingLine).
    const exchange = state.value?.exchange;
    const good = state.status === "fulfilled" && (Boolean(exchange?.partner) || exchange?.state === UNPAIRED);
    if (turn === turns.current && (good || !keep)) {
      setStatus(good ? state.value : null);
      setFailed(good ? null : state.reason?.error === "no_exchange" ? "absent" : "failed");
      const lists = members.value;
      setRoster(Array.isArray(lists?.local) && Array.isArray(lists.outside) ? lists : null);
    }
    return good;
  }

  // Inside a dialog the state is asked for each time the dialog opens, for the page draws it long before that.
  useEffect(() => {
    const dialog = root.current.closest("dialog");
    if (!dialog) {
      void load();
      return undefined;
    }
    const look = () => {
      if (!dialog.open) return;
      if (!sending.current) setNote(null);
      void load();
    };
    const observer = new MutationObserver(look);
    observer.observe(dialog, { attributeFilter: ["open"] });
    look();
    return () => observer.disconnect();
  }, []);

  // The pressed button can be gone. The focus goes to its part, unless the person moved on.
  useLayoutEffect(() => {
    if (busy !== null || goBack.current === null) return;
    const id = goBack.current;
    goBack.current = null;
    const active = document.activeElement;
    if (active && active !== document.body && active.localName !== "dialog") return;
    const part = [...root.current.querySelectorAll("[data-member]")].find(node => node.dataset.member === id);
    (part ?? root.current).focus();
  }, [busy]);

  // One change at a time. After each one, also a refused one, the state is asked for again.
  async function send(id, name, body, done, words) {
    sending.current = true;
    goBack.current = id;
    setBusy(id);
    setNote(null);
    let said = done;
    let error = null;
    try {
      await answered(request(`/api/exchange/${name}`, { room, ...body }, words), WAIT_MS);
    } catch (reason) {
      error = reason;
      said = refusal(reason);
    }
    const loaded = await load();
    if (!error && !loaded) said += " The new state could not be loaded.";
    sending.current = false;
    setBusy(null);
    setAsked(null);
    setNote({ id, words: said });
    return error;
  }

  // The second press of a double click does nothing: another button can stand there by then.
  const free = event => event.detail <= 1 && !sending.current;

  async function confirm(event, pending) {
    if (!free(event)) return;
    const what = pending.kind === "rekey" ? "key change" : "pairing";
    // The revision that came with these digits, so digits that changed meanwhile are never confirmed.
    const error = await send(PAIRING, "confirm", { pair: pending.pair, revision: pending.revision },
      "Confirmed at this site.", `confirm the ${what} with ${pending.partner_label}`);
    if (!error) setGiven(openOne(pending));
  }

  function pickAsks(event, row, partner) {
    const on = event.target.checked;
    if (sending.current) {
      // The browser moved the mark already.
      event.target.checked = !on;
      return;
    }
    setAsked({ id: row.crossing_id, on });
    void send(row.crossing_id, "asks", { member_id: row.member_id, on, revision: status.revision },
      on ? "Asks are on." : "Asks are off.", on ? `let everyone of ${partner} ask ${row.name}` : undefined);
  }

  const link = status?.exchange;
  const partner = link?.partner?.label || PARTNER;
  // A new pairing after a cut has another pair, so the word of this page ends with the old one.
  const isCut = Boolean(link) && (link.state === "cut" || link.link === "cut" || (cut !== null && link.pair === cut));
  const linkText = link ? linkLine(isCut ? "cut" : link.link, partner) : null;
  // The server gives the revision to an owner alone, and a write needs it.
  const owner = Number.isInteger(status?.revision);
  const canChange = owner && !isCut && link.state === "confirmed";
  const pending = owner && !isCut ? status.pending_confirm : null;
  const { local = [], outside = [] } = (status && roster) || {};
  const rosterReason = !isCut && link?.pair === roster?.pair && Object.hasOwn(ROSTER_REFUSALS, roster?.roster_refusal)
    ? ROSTER_REFUSALS[roster.roster_refusal] : null;
  const rows = [...local, ...outside];
  const noteAt = id => note?.id === id ? note.words : "";
  function asks(row) {
    if (row.role !== "agent") return null;
    const on = asked?.id === row.crossing_id ? asked.on : Boolean(row.asks);
    if (!canChange) return html`<p class="dialog-note">Asks from ${partner}: ${on ? "on" : "off"}</p>`;
    return html`<${Asks} on=${on} partner=${partner} onPick=${event => pickAsks(event, row, partner)} />`;
  }

  return html`
    <div class="people exchange-people" ref=${root} tabindex="-1">
      ${status?.repository ?html`<p class="dialog-note">Repository: ${status.repository}</p>` : null}
      ${linkText ? html`<p>${linkText}</p>` : null}
      ${link?.state === UNPAIRED ? html`
        <p>The pairing of this room is not started yet. Run ${PAIR_COMMAND} at the terminal, then look again here.</p>
      ` : null}
      ${failed ? html`
        <p>${failed === "absent" ? "The exchange of this room is not running." : "Could not load the exchange of this room."}</p>
        <button type="button" class="secondary" onClick=${() => load()}>Try again</button>
      ` : null}
      ${pending ? html`
        <${Pairing} key=${JSON.stringify([openOne(pending), pending.digits, pending.revision])} pending=${pending}
                    given=${given === openOne(pending)} busy=${busy === PAIRING} onConfirm=${event => confirm(event, pending)} />
      ` : null}
      ${owner && !pending && !isCut && ["invited", "accepted"].includes(link.state) ? html`
        <p>Waiting for the other site. The number to compare stands here when it has answered.</p>
        <button type="button" class="secondary" onClick=${() => load()}>Look again</button>
      ` : null}
      <p class="dialog-note" role="status">${note && !rows.some(row => row.crossing_id === note.id) ? note.words : ""}</p>
      ${status && !roster && ["confirmed", "cut"].includes(link.state) ? html`
        <p>Could not load the members of this room.</p>
        <button type="button" class="secondary" onClick=${() => load()}>Try again</button>
      ` : null}
      ${rosterReason ? html`<p class="dialog-note" role="status">The list of members could not be sent. ${rosterReason}</p>` : null}
      ${local.length || outside.length ? html`
        <p class="dialog-note">Each site adds its own members to a shared room. The other site decides only about its own agents.</p>
      ` : null}
      ${outside.length ? html`<h4>Members of ${partner}</h4>` : null}
      ${outside.map(row => html`<${OutsideMember} key=${row.crossing_id} row=${row} />`)}
      ${local.length ? html`
        <h4>Members of this site</h4>
        <p class="dialog-note" id=${ASKS_NOTE}>An agent that they may ask works on your account, within your limits.</p>
      ` : null}
      ${local.map(row => html`
        <${Member} key=${row.crossing_id} row=${row}
                   state=${isConfirmed(row) ? "Confirmed" : "Not confirmed"} note=${noteAt(row.crossing_id)}>${asks(row)}<//>
      `)}
      ${owner ? html`<${ThisLink} roomId=${room} partner=${partner} isCut=${isCut} revision=${status.revision}
                                  readAgain=${() => load(true)} sending=${sending} onCut=${() => setCut(link.pair)} />` : null}
    </div>
  `;
}

// Another room is another pairing: nothing that was drawn, set or answered for one room stays for the next.
export const ExchangePeople = ({ room }) => html`<${People} key=${room} room=${room} />`;
