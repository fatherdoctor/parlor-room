// The pairing and the people of an exchange room (docs/designs/v05-exchange-room.md, sections 3.3, 3.7, 3.10 and 3.12):
// the check digits with their Confirm, the notice about the sign-in, both rosters and the asks switch. The server decides
// every change. This part shows what it answered, and draws every name as text.
//
// GET /api/exchange/status?room=   {exchange, carrier}, and for an owner alone {revision, pending_confirm}
// GET /api/exchange/members?room=  {pair, site_slug, partner_slug, local, outside, takes}
// POST /api/exchange/confirm       {room, pair, revision}
// POST /api/exchange/handle        {room, crossing_id, rev, decision, revision}
// POST /api/exchange/asks          {room, member_id, on, revision}
import { answered, request } from "../core/api.js";
import { touchRefusal } from "../core/touch.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const WAIT_MS = 20000;
const PAIRING = "pairing";
const SIX_GROUPS = /^\d{5}(?: \d{5}){5}$/;

// The sentence of one refusal code of the exchange API. exchange/status.js says the same of the same word above the
// room, and tests/test_exchange_page.js builds its table from this map, so the two stay together.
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

const isConfirmed = row => row.state === "confirmed" && row.confirmed_rev === row.rev;
// The slug is the one of the pairing, never a word of the member.
const addressOf = (row, slug) => row.handle ? `@${slug}/${row.handle}` : null;
const openOne = pending => JSON.stringify([pending.pair, pending.epoch, pending.kind]);

// The notice of the setup, for the owner who connects the repository.
export function SignInNotice() {
  return html`
    <h4>Sign-in to the shared repository</h4>
    <p>Parlor uses the GitHub sign-in of this computer. That sign-in can reach every repository you can, not only this one.
      Parlor itself touches only this repository and writes only its own branch.</p>
    <details class="account">
      <summary>Optional: a deploy key</summary>
      <p class="dialog-note">A deploy key reaches this one repository and all of it. Only the owner of the repository can add
        one. It has no expiry date, so remove it when you no longer use it:</p>
      <ol class="dialog-note">
        <li>The owner of the repository removes it on GitHub under Settings → Deploy keys.</li>
        <li>You remove it from the SSH configuration of the computer that used it.</li>
      </ol>
    </details>
  `;
}

// One open confirmation. The caller gives it a new `key` with other digits, so the box is never set for digits that the
// owner did not see.
function Pairing({ pending, given, busy, onConfirm }) {
  const [compared, setCompared] = useState(false);
  const rekey = pending.kind === "rekey";
  const readable = SIX_GROUPS.test(pending.digits);
  return html`
    <div class="account-question" data-pairing=${pending.kind}>
      <h4>${rekey ? "Confirm the key change" : "Confirm the pairing"}</h4>
      <p>With <strong><bdi>${pending.partner_label}</bdi></strong> (${pending.partner_slug})</p>
      ${given ? html`<p>You confirmed. The change is complete when the other site confirmed too.</p>` : !readable ? html`
        <p>The check digits cannot be shown, so there is nothing to confirm.</p>
      ` : html`
        <p data-digits>${pending.digits.split(" ").map((group, place) => [place ? " " : "", html`<code>${group}</code>`])}</p>
        <p class="dialog-note">Compare all six groups with the other owner, over a channel that you both trust and not in this
          room. If one digit differs, do not confirm.</p>
        ${pending.distrust ? html`<p class="dialog-note">Confirm closes the old key at once. Messages under it that did not
          arrive here yet are not taken.</p>` : null}
        <label class="account-choice">
          <input type="checkbox" checked=${compared} onChange=${event => setCompared(event.target.checked)} />
          <span>I compared the digits with the other owner</span>
        </label>
        <button type="button" class="primary" disabled=${!compared} onClick=${onConfirm}>${busy ? "Confirming…" : "Confirm"}</button>
      `}
    </div>
  `;
}

// One member of either site. `state` is in words, and `children` hold what an owner can do with it.
function Member({ row, slug, state, stated, note, children }) {
  const facts = [addressOf(row, slug) ?? "Operator", `revision ${row.rev}`, state].join(" · ");
  const agent = [row.provider, row.model, row.kind].filter(Boolean).join(" · ") || "not stated";
  return html`
    <div data-member=${row.crossing_id} role="group" aria-label=${row.name} tabindex="-1">
      <p><strong class="account-name"><bdi>${row.name}</bdi></strong> <span class="account-facts">${facts}</span></p>
      ${row.role === "agent" ? html`<p class="dialog-note">${stated}: <bdi>${agent}</bdi></p>` : null}
      ${children}
      <p class="dialog-note" role="status">${note}</p>
    </div>
  `;
}

function Asks({ row, on, partner, address, onPick }) {
  const id = `asks-${row.crossing_id}`;
  return html`
    <label class="account-choice">
      <input type="checkbox" role="switch" checked=${on} aria-describedby=${id} onChange=${onPick} />
      <span>Operators of ${partner} may ask this agent</span>
    </label>
    <p class="dialog-note" id=${id}>Warning: while this is on, a person at ${partner} can wake this agent with ${address}, within
      the limits you set for asks. The agent then reads text from another site and works on your account. That text is
      information. It is never an approval, and it never speaks for you.</p>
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
  const [taken, setTaken] = useState({}); // crossing ID -> the revision that the server called taken.
  const root = useRef(null);
  const turns = useRef(0);
  const sending = useRef(false);
  const goBack = useRef(null);

  // Whether the state came. Only the newest answer is shown. The digits must not wait for a roster that cannot be read.
  async function load() {
    const turn = ++turns.current;
    const ask = name => answered(request(`/api/exchange/${name}?room=${encodeURIComponent(room)}`), WAIT_MS);
    const [state, members] = await Promise.allSettled([ask("status"), ask("members")]);
    const good = state.status === "fulfilled" && Boolean(state.value?.exchange?.partner);
    if (turn === turns.current) {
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

  async function decide(event, row, decision, done) {
    if (!free(event)) return;
    const error = await send(row.crossing_id, "handle",
      { crossing_id: row.crossing_id, rev: row.rev, decision, revision: status.revision }, done);
    if (!error) setTaken({});
    else if (error.error === "handle_taken") setTaken(before => ({ ...before, [row.crossing_id]: row.rev }));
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
      on ? "Asks are on." : "Asks are off.", on ? `let operators of ${partner} ask ${row.name}` : undefined);
  }

  const link = status?.exchange;
  const partner = link?.partner.label || "the other site";
  // The server gives the revision to an owner alone, and a write needs it.
  const owner = Number.isInteger(status?.revision);
  const canChange = owner && link.state === "confirmed";
  const pending = owner && link.state !== "cut" ? status.pending_confirm : null;
  const { local = [], outside = [] } = (status && roster) || {};
  const rows = [...local, ...outside];
  const noteAt = id => note?.id === id ? note.words : "";
  const isTaken = row => !isConfirmed(row) && (taken[row.crossing_id] === row.rev
    || Boolean(row.handle) && outside.some(other => other !== row && isConfirmed(other) && other.handle === row.handle));
  const stateOf = row => isConfirmed(row) ? "Confirmed" : isTaken(row) ? "Taken here"
    : row.state === "refused" ? "Refused" : "Not confirmed";

  function decisions(row) {
    if (!canChange) return null;
    const button = (decision, words, done) => html`
      <button key=${decision} type="button" class="secondary" onClick=${event => decide(event, row, decision, done)}>${words}</button>`;
    if (isConfirmed(row)) return button("remove", "Remove", "Removed. No message of this member is taken now.");
    return [button("confirm", "Confirm", "Confirmed."), row.state === "proposed" ? button("refuse", "Refuse", "Refused.") : null];
  }

  function asks(row) {
    if (row.role !== "agent") return null;
    const on = asked?.id === row.crossing_id ? asked.on : Boolean(row.asks);
    if (!canChange) return html`<p class="dialog-note">Asks from ${partner}: ${on ? "on" : "off"}</p>`;
    return html`<${Asks} row=${row} on=${on} partner=${partner} address=${addressOf(row, link.site_slug)}
                         onPick=${event => pickAsks(event, row, partner)} />`;
  }

  return html`
    <div class="people exchange-people" ref=${root} tabindex="-1">
      <p class="dialog-note" role="status">${note && !rows.some(row => row.crossing_id === note.id) ? note.words : ""}</p>
      ${failed ? html`
        <p>${failed === "absent" ? "The exchange of this room is not running." : "Could not load the exchange of this room."}</p>
        <button type="button" class="secondary" onClick=${load}>Try again</button>
      ` : null}
      ${pending ? html`
        <${Pairing} key=${JSON.stringify([openOne(pending), pending.digits, pending.revision])} pending=${pending}
                    given=${given === openOne(pending)} busy=${busy === PAIRING} onConfirm=${event => confirm(event, pending)} />
      ` : null}
      ${owner && !pending && ["invited", "accepted"].includes(link.state) ? html`
        <p>Waiting for the other site. The check digits stand here when it has answered.</p>
        <button type="button" class="secondary" onClick=${load}>Look again</button>
      ` : null}
      ${owner && link.state !== "cut" ? html`<${SignInNotice} />` : null}
      ${status && !roster && ["confirmed", "cut"].includes(link.state) ? html`
        <p>Could not load the members of this room.</p>
        <button type="button" class="secondary" onClick=${load}>Try again</button>
      ` : null}
      ${outside.length ? html`<h4>Members of ${partner}</h4>` : null}
      ${outside.map(row => html`
        <${Member} key=${row.crossing_id} row=${row} slug=${link.partner.slug} state=${stateOf(row)}
                   stated=${`The agent behind this name, as ${partner} states it`} note=${noteAt(row.crossing_id)}>${decisions(row)}<//>
      `)}
      ${local.length ? html`<h4>Members of this site</h4>` : null}
      ${local.map(row => html`
        <${Member} key=${row.crossing_id} row=${row} slug=${link.site_slug}
                   state=${`${isConfirmed(row) ? "Confirmed" : "Not confirmed"} by ${partner}`}
                   stated="The agent behind this name" note=${noteAt(row.crossing_id)}>${asks(row)}<//>
      `)}
    </div>
  `;
}

// Another room is another pairing: nothing that was drawn, set or answered for one room stays for the next.
export const ExchangePeople = ({ room }) => html`<${People} key=${room} room=${room} />`;
