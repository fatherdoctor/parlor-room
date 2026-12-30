// The exchange room of the page: the bar above a shared room, the state of an own message, the held banner, the habit
// stop, and the cut and the removal at the end of the Exchange window (docs/designs/v05-exchange-room.md, section 7,
// task 26). The words below are
// the shared words of parlor_room/exchange/records.py; tests/test_exchange_status.js reads the real tuples from
// that file, the removal words from parlor_room/exchange/api.py and the contract fixture from
// tests/exchange_fakes.py, and compares them with the mirrors here, so a word added on one side alone turns
// the test red.
//
// The design names OpenClaw · chat-outbox-retry.ts (MIT) as a source. Nothing of it is adapted here: that file is a
// retry timer, and this page retries nothing (notices/exchange-status.txt). This module sets no timer, and every
// write it can make is the owner's own press.
import { request } from "../core/api.js";
import { can } from "../core/me.js";
import { useStore } from "../core/store.js";
import { crossedLine, outboundLine as rowLine } from "../room-feed/message.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

// The mirrors of the tuples of records.py that this module draws.
export const LINK_WORDS = ["current", "slow", "away", "held", "stopped", "cut", "pending"];
export const LINK_REASONS = ["too_large", "force_refused", "habit_broken", "secret_blocked"];
export const OUTBOX_STATES = ["queued", "published", "taken", "not_taken", "unconfirmed"];
export const NOT_SENT = "not_sent";   // the `outbound` of a message that stayed local, with its `why`
export const UNSENT_REASONS = ["secret", "unsupported"];
export const NOT_TAKEN_REASONS = ["shape", "unknown_type", "unknown_kind", "unknown_member", "rate", "paused",
  "muted", "window", "late", "skipped"];
export const HELD_REASONS = ["too_large", "bad_mac", "fork", "newer_format"];
export const HOLD_ACTIONS = ["again", "skip", "resume_habit"];
export const UNSKIPPABLE = ["newer_format"];
// The fetch pack limit of records.py (FETCH_PACK_BYTES), in MiB, for the `too_large` notice (F38).
export const FETCH_PACK_MIB = 32;
// The words of a removal (design 5.4, as api.py REMOVED_WORDS): "removed from the room" and never "erased".
export const REMOVED_WORDS = "Removed from the room";

// The other site while it has no label yet.
export const PARTNER = "the other site";

// The sentence of the link above the room and in the Exchange window (F6, F15): every word of LINK_WORDS but `current`,
// because a link that works is not worth a line. A word the contract does not have draws no line either.
const LINK_LINES = {
  slow: partner => `The link to ${partner} is slow.`,
  away: partner => `No answer from ${partner} now.`,
  held: partner => `A message from ${partner} is held.`,
  stopped: partner => `The link to ${partner} is stopped.`,
  pending: partner => `The link to ${partner} is not confirmed yet.`,
  cut: partner => `The link to ${partner} is cut off.`,
};

export function linkLine(link, partner = PARTNER) {
  return typeof link === "string" && Object.hasOwn(LINK_LINES, link) ? LINK_LINES[link](partner) : null;
}

// The notice of one `link_reason` (F33, F37, F38, F39): the page shows the exact cause. `habit_broken` and
// `secret_blocked` stop the carrier; the page says so until the owner inspects and clears or cuts (3.10).
export function reasonNotice(reason, partner = PARTNER) {
  switch (reason) {
    case "too_large":
      return `Link paused: repository fetch exceeded the ${FETCH_PACK_MIB} MiB size limit.`;
    case "force_refused":
      return "Clean-up rewrite refused by repository rules: chat goes on, and old messages stay longer on your branch.";
    case "habit_broken":
      return `Stopped: an unexpected commit appeared on your branch, or ${partner}'s message numbers jumped back. `
        + "The carrier stops until the owner inspects and clears the stop or cuts the pairing.";
    case "secret_blocked":
      return "Stopped: the carrier blocked a push that looked like a secret. Nothing was sent.";
    default:
      return null;
  }
}

// The two lines of a message row stand in room-feed/message.js, which draws the row: the feed draws its rows without
// asking this folder for a module, as tests/test_exchange_page_skeleton.js holds the page to. This folder re-exports
// the line of the crossing. The other stands in both files until the wiring of the page asks this folder for it: the
// states of the row in room-feed/message.js, and the two states of this exchange below. That wiring is its own
// change, and tests/test_exchange_state_words.js holds the words of this folder to; the names of this folder stay as
// they are.
export { crossedLine };

// The two words of a removal that stay under the message (design 5.4): the words of the room when the other site can
// no more be told, and the words of the room with the fact that the line never had a number. A word this release does
// not name draws no line, and the body of the message already says the words of the room.
const REMOVED_WAYS = {
  here_only: "Removed here only",
  not_sent: `${REMOVED_WORDS}. It was not sent.`,
};
// A place of the settings, from 1 up to the last one, and a name that is not empty: what a sentence below needs.
const placed = (file, of) => Number.isSafeInteger(file) && Number.isSafeInteger(of) && file > 0 && file <= of;
const named = name => typeof name === "string" && name.trim() !== "";

// The reason of a waiting line while the secret check cannot run (records.WAITS_FOR_FILE, records.WAITS_FOR_ACCESS),
// beside records.NOT_CONFIRMED, and the sentence of each. A secret file is named by its place in the settings and
// never by its path, and the name of a writer is the chat name of this site's own list of people, as plain text. A
// reason this release does not name, or a number or a name that is not there, leaves a waiting line at "Waits here".
const WAITS = {
  access: () => "Waits here: the sign-in list cannot be read, so the secret check cannot run",
  secret_files: ({ file, of }) => placed(file, of)
    ? `Waits here: secret file ${file} of ${of} cannot be read, so the secret check cannot run`
    : "Waits here",
  not_confirmed: ({ name }) => named(name) ? `Waits until the other house confirms ${name}` : "Waits here",
};

// The line under one own message. `waiting` is a line that has no number yet (design 3.10, the first confirmations)
// and `removed` a line this site took out of the room (design 5.4). The two stand beside the five states of
// `OUTBOX_STATES`, as records.py stands WAITING and NOT_SENT beside its own list and outbox.py names the removed
// line; tests/test_exchange_status.js reads that list from records.py word for word, so the two are not added to it.
// `partner` names the other site in the words of the row alone, and the words below name no site of their own.
export function outboundLine(entry, partner) {
  const { state, why } = entry ?? {};
  if (state === "removed") return Object.hasOwn(REMOVED_WAYS, why) ? REMOVED_WAYS[why] : null;
  if (state === "waiting") return Object.hasOwn(WAITS, why) ? WAITS[why](entry) : "Waits here";
  if (state === NOT_SENT && why === "not_confirmed" && named(entry.name)) {
    return `Not sent: the other house has not confirmed ${entry.name} yet`;
  }
  return rowLine(entry, partner);
}

// The held banner (F17, F19, F31): `held` is the snapshot's `held` value {origin, epoch, n, why}, the reasons of
// HELD_REASONS. A reason this release does not name is still held, and the banner says so in plain words.
const HELD_WORDS = {
  too_large: partner => `Held: a message from ${partner} exceeded the size limit`,
  bad_mac: partner => `Held: a message from ${partner} failed its check`,
  fork: partner => `Held: ${partner} sent two different messages with one number`,
  newer_format: partner => `Held: ${partner} uses a newer format; update this site`,
};

export function heldNotice(held, partner = PARTNER) {
  if (!held || typeof held.why !== "string") return null;
  const word = Object.hasOwn(HELD_WORDS, held.why) ? HELD_WORDS[held.why] : null;
  return word ? word(partner) : `Held: a message from ${partner} could not be taken`;
}

// Skip settles only the current need, and is unavailable for a newer format (records.UNSKIPPABLE, api.py hold).
export function heldSkippable(why) {
  return typeof why === "string" && !UNSKIPPABLE.includes(why);
}

// The cut (3.11, F28): one question before the one write. The partner is sent nothing about it, and its later
// messages stay "Not confirmed".
export function cutQuestion(partner = PARTNER) {
  return `Cut off ${partner}? Nothing is sent about it, their later messages stay "Not confirmed", and the room stays here.`;
}

// The result of the removal of this site's local copies of external messages (5.4, C4.4): the words of a removal,
// the count, and that nothing was sent. It is allowed after a cut and sends nothing either way.
export function purgeLine(count, partner = PARTNER) {
  const howMany = Number.isSafeInteger(count) && count > 0 ? count : 0;
  return `${REMOVED_WORDS} here: ${howMany} ${howMany === 1 ? "message" : "messages"}. `
    + `Nothing was sent to ${partner}.`;
}

// The words of a refusal of the exchange API, one sentence for each code (parlor_room/exchange/api.py answers a
// refusal with its code and no text of its own). core/api.js copies the text of the answer only on a 422, so a
// refusal of another code would else show one text for every one of them. The sentences are the ones
// exchange/people.js gives the same codes; `exchange_not_owner` is the 403 that people.js says by its number.
const REFUSED = {
  exchange_state: "Nothing was changed: this is not open any more. It was changed, or it was confirmed here already.",
  exchange_cut: "Nothing was changed: the pairing is cut off.",
  handle_taken: "Taken here: another member of that site has this handle or this name, or the word is reserved.",
  no_free_place: "No free place: this room takes no more outside members now.",
  invalid_setting: "Nothing was changed: this switch is only for an agent of this site.",
  stale_revision: "Changed meanwhile. Look at it again before you decide.",
  no_exchange: "Nothing was changed: the exchange of this room is not running.",
  exchange_not_owner: "Only an owner may do this. Nothing was changed.",
  not_own_message: "Nothing was changed: this is not your message.",
  exchange_unavailable: "Nothing was changed: the exchange is unavailable. Try again later.",
};

// The words of a failed write: the sentence of its code when there is one, else the line of the request, which is
// the code itself on a 422 and the one line of core/api.js on every other answer.
const errorText = error => {
  const word = typeof error?.error === "string" ? error.error : "";
  if (Object.hasOwn(REFUSED, word)) return REFUSED[word];
  return typeof error?.message === "string" && error.message ? error.message : "The request did not go through.";
};

// The owner's writes for the exchange of one room, for the bar and for the window. Each write carries the key-file
// revision (design 3.12), and `readAgain` reads it again after each one, because a cut raises it and the removal after
// the cut needs the new one. A write button stays disabled until the revision is there, because the server refuses a
// write without it as stale. `sending` is a ref that is true while a write is out; the window shares it with its own
// changes. `note` has the words that the last write came to, and its path.
function useWrites({ roomId, revision, readAgain, sending }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);
  const token = useRef(0);
  const ready = Number.isSafeInteger(revision) && !busy;

  // Another room takes the note away: a note of one room is no word of another. The token goes with it, so a write
  // still out for the old room lands in no room and holds back no write of the new one (the pattern of
  // hosts/host-list.js).
  useEffect(() => () => {
    token.current += 1;
    sending.current = false;
    setBusy(false);
    setNote(null);
  }, [roomId]);

  // One write at a time, so a double press sends one request. The answer is whether the write went out. `done` may
  // give the words of the note.
  const write = (path, body, done) => {
    if (sending.current || !ready) return false;
    const mine = token.current;
    const say = words => { if (mine === token.current) setNote(words ? { path, words } : null); };
    sending.current = true;
    setBusy(true);
    setNote(null);
    request(path, { room: roomId, ...body, revision })
      .then(answer => { if (mine === token.current) say(done?.(answer)); }, error => say(errorText(error)))
      .then(() => mine === token.current ? readAgain() : undefined)
      .finally(() => {
        if (mine !== token.current) return;
        sending.current = false;
        setBusy(false);
      });
    return true;
  };
  return { ready, note, setNote, write };
}

const HOLD = "/api/exchange/hold";
const CUT = "/api/exchange/cut";
const PURGE = "/api/exchange/purge-external";

// The bar above the open shared room: what is wrong with the link, and for an owner the buttons that repair it. While
// the link works it draws nothing. `exchange` is the snapshot's `exchange` key, absent in a local room, and `owner` is
// can("administer").
export function ExchangeStatus({ roomId, exchange, owner = false }) {
  const [revision, setRevision] = useState(null);
  const turns = useRef(0);
  const sending = useRef(false);
  const link = exchange?.link ?? null;
  const held = exchange?.held ?? null;
  const partner = exchange?.partner?.label || PARTNER;
  const isCut = link === "cut";
  const linkText = linkLine(link, partner);
  const notice = isCut ? null : reasonNotice(exchange?.link_reason, partner);
  const heldText = isCut ? null : heldNotice(held, partner);
  const stopped = exchange?.link_reason === "habit_broken" && !isCut;
  const repairs = owner && (Boolean(heldText) || stopped);

  // A failed read keeps the old number: the server refuses a stale write.
  const read = () => {
    const turn = ++turns.current;
    return request(`/api/exchange/status?${new URLSearchParams({ room: roomId })}`).then(answer => {
      if (turn === turns.current) setRevision(Number.isSafeInteger(answer?.revision) ? answer.revision : null);
    }, () => {});
  };
  const { ready, note, setNote, write } = useWrites({ roomId, revision, readAgain: read, sending });

  // The revision and the note belong to the repair of one room. They go with it.
  useEffect(() => () => {
    setRevision(null);
    setNote(null);
  }, [roomId, repairs]);
  // Only a button needs the revision, so it is read while one is there, and again for another pairing or link.
  useEffect(() => {
    if (!repairs) return undefined;
    void read();
    return () => { turns.current += 1; };
  }, [roomId, repairs, exchange?.pair, exchange?.state, link]);

  if (!linkText && !notice && !heldText) return null;
  const pair = exchange.pair ?? null;
  const release = action => write(HOLD, { pair, origin: held.origin, epoch: held.epoch, held_n: held.n, action });
  const clearStop = () => write(HOLD, { pair, held_n: null, action: "resume_habit" });
  const button = (words, act) => html`
    <button type="button" class="secondary" disabled=${!ready} onClick=${act}>${words}</button>`;
  return html`<section class="exchange-status" aria-label="Exchange">
    ${linkText ? html`<p class="exchange-note">${linkText}</p>` : null}
    ${notice ? html`<p class="exchange-note">${notice}</p>` : null}
    ${heldText ? html`<p class="exchange-note">${heldText}${owner ? html`
      ${button("Fetch again", () => release("again"))}
      ${heldSkippable(held.why) ? button("Skip", () => release("skip")) : null}` : null}</p>` : null}
    ${owner && stopped ? html`<p class="exchange-note">${button("Clear the stop", clearStop)}</p>` : null}
    ${note ? html`<p class="exchange-note" role="status">${note.words}</p>` : null}
  </section>`;
}

// The end of the Exchange window, for an owner: the removal of the other site's messages and the cut, each with its note
// beside it. After a cut only the removal stays. The window (exchange/people.js) has the revision and reads it again.
export function ThisLink({ roomId, partner = PARTNER, isCut, revision, readAgain, sending, onCut }) {
  const [asking, setAsking] = useState(false);
  const part = useRef(null);
  const asked = useRef(false);
  const { ready, note, write } = useWrites({ roomId, revision, readAgain, sending });

  // The pressed button goes when the question comes or goes, so the focus goes to the part.
  useLayoutEffect(() => {
    if (asked.current === asking) return;
    asked.current = asking;
    part.current.focus();
  }, [asking]);

  // The second press of a double click does nothing: another button can stand there by then.
  const once = act => event => { if (!(event.detail > 1)) act(); };
  const purge = () => write(PURGE, {}, answer => purgeLine(answer?.removed, partner));
  const cutOff = () => {
    const sent = write(CUT, {}, answer => {
      if (answer?.state !== "cut") return null;
      onCut();
      return linkLine("cut", partner);
    });
    if (sent) setAsking(false);   // the question stays until its write can go
  };
  const noteOf = path => html`<p class="dialog-note" role="status">${note?.path === path ? note.words : ""}</p>`;
  return html`<div class="exchange-link" ref=${part} role="group" aria-labelledby="exchange-link-title" tabindex="-1">
    <h4 id="exchange-link-title">This link</h4>
    <button type="button" class="secondary" disabled=${!ready} onClick=${once(purge)}>Remove their messages from this room</button>
    ${noteOf(PURGE)}
    ${isCut ? null : asking ? html`<div class="account-question">
      <p>${cutQuestion(partner)}</p>
      <button type="button" class="secondary" disabled=${!ready} onClick=${once(cutOff)}>Cut off</button>
      <button type="button" class="secondary" onClick=${once(() => setAsking(false))}>Cancel</button>
    </div>` : html`<button type="button" class="secondary" disabled=${!ready}
      onClick=${once(() => setAsking(true))}>Cut off ${partner}</button>`}
    ${noteOf(CUT)}
  </div>`;
}

// The open shared room, read the way index.js reads it: the kind of the open room comes from its snapshot first
// and from the list after it. A local room, a session and no open chat draw nothing.
function openSharedId({ sessions = [], activeId = null, rooms = {} }) {
  const entry = sessions.find(row => row.id === activeId);
  if (entry?.kind !== "room") return null;
  const kind = rooms[activeId]?.room?.kind ?? entry.room_kind;
  return kind === "shared" ? entry.id : null;
}

// The part of the banner slot (task 25's slot "banner"): the bar of the open shared room. It shows what the person may
// read and offers what they may write. index.js draws it in the part of that slot once the room's snapshot carries its
// `exchange` key.
export function ExchangeStatusBanner() {
  const roomId = useStore(openSharedId);
  const exchange = useStore(state => (roomId ? state.rooms?.[roomId]?.exchange ?? null : null));
  const owner = useStore(state => can("administer", state));
  if (!roomId || !exchange) return null;
  return html`<${ExchangeStatus} roomId=${roomId} exchange=${exchange} owner=${owner} />`;
}
