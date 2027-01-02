// The exchange room of the page: the bar above a shared room, the held banner, the habit stop, and the cut and the
// removal at the end of the Exchange window (docs/designs/v05-exchange-room.md). The mark of a
// message is drawn with its row (room-feed/message.js). The words below are the shared words of parlor_room/exchange/records.py; tests/test_exchange_status.js reads the real tuples from
// that file, the removal words from parlor_room/exchange/api.py and the contract fixture from
// tests/exchange_fakes.py, and compares them with the mirrors here, so a word added on one side alone turns
// the test red.
//
// The design names OpenClaw · chat-outbox-retry.ts (MIT) as a source. Nothing of it is adapted here: that file is a
// retry timer, and this page retries nothing by itself (notices/exchange-status.txt). This module sets no timer, and
// every write it can make, and every second try of a failed read, is the owner's own press.
import { request } from "../core/api.js";
import { can } from "../core/me.js";
import { useStore } from "../core/store.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

// The mirrors of the tuples of records.py that this module draws.
export const LINK_WORDS = ["current", "slow", "away", "held", "stopped", "cut", "pending"];
export const LINK_REASONS = ["too_large", "force_refused", "habit_broken", "secret_blocked"];
export const OUTBOX_STATES = ["queued", "published", "taken", "not_taken", "unconfirmed"];
export const NOT_SENT = "not_sent";   // the `outbound` of a message that stayed local, with its `why`
export const UNSENT_REASONS = ["secret", "unsupported", "not_confirmed"];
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

// The state of a room whose pairing has not started: `parlor-room exchange invite` at the terminal has written no key
// file yet. parlor_room/exchange/api.py owns the word (UNPAIRED), and it is no word of records.LINK_WORDS: the link
// of such a room is not slow, held or cut, it has not begun.
export const UNPAIRED = "unpaired";

// The command that starts the pairing, as docs/configuration.md and docs/using-the-page.md name it.
export const PAIR_COMMAND = "parlor-room exchange invite";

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

// The line of a room whose pairing has not started: the room opens, and the pairing begins at the terminal, where the
// invitation is made and printed once (design 3.3, docs/configuration.md). It says nothing of the other site, because
// there is none yet.
export function pairingLine() {
  return `This room is not paired yet. Run ${PAIR_COMMAND} at the terminal, then come back here.`;
}

// What frees a link that a blocked push stopped (F39): the carrier tries that push again on every pass and blocks it
// again while those bytes stay on the branch, so the message that holds the value has to leave the room. It names no
// value and no button: the removal of one's own message stands at its row (room-feed/message.js).
export function blockedPushLine() {
  return "The carrier tries that push again and blocks it again while those bytes stay on the branch. "
    + "Remove that message from the room to free the link.";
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

// The cut (3.11, F28): one question before the one write. The partner is sent nothing about it.
export function cutQuestion(partner = PARTNER) {
  return `Cut off ${partner}? Nothing is sent about it, and the room stays here.`;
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
// the code itself on a 422 and the one line of core/api.js on every other answer. room-feed/message.js asks for it when a
// removal was refused.
export const errorText = error => {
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
// the link works it draws nothing. A room whose pairing has not started draws the line that names the command that
// starts it, and a push that the carrier blocked draws what frees the link beside its notice. `exchange` is the
// snapshot's `exchange` key, absent in a local room, and `owner` is can("administer").
export function ExchangeStatus({ roomId, exchange, owner = false }) {
  const [revision, setRevision] = useState(null);
  const [failed, setFailed] = useState(false);   // the newest read ended and brought no revision
  const turns = useRef(0);
  const sending = useRef(false);
  const link = exchange?.link ?? null;
  const held = exchange?.held ?? null;
  const partner = exchange?.partner?.label || PARTNER;
  const isCut = link === "cut";
  // A room whose pairing has not started (api.py UNPAIRED) has no link to say anything of, and a blocked push says
  // what frees it beside its notice.
  const unpaired = exchange?.state === UNPAIRED;
  const blocked = !isCut && exchange?.link_reason === "secret_blocked";
  const linkText = linkLine(link, partner);
  const notice = isCut ? null : reasonNotice(exchange?.link_reason, partner);
  const heldText = isCut ? null : heldNotice(held, partner);
  const stopped = exchange?.link_reason === "habit_broken" && !isCut;
  const repairs = owner && (Boolean(heldText) || stopped);

  // A failed read keeps the old number: the server refuses a stale write. Without an old number the buttons stay shut,
  // so the bar says that the read failed and offers it again.
  const read = () => {
    const turn = ++turns.current;
    return request(`/api/exchange/status?${new URLSearchParams({ room: roomId })}`).then(answer => {
      if (turn !== turns.current) return;
      const known = Number.isSafeInteger(answer?.revision);
      setRevision(known ? answer.revision : null);
      setFailed(!known);
    }, () => { if (turn === turns.current) setFailed(true); });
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
    return () => {
      turns.current += 1;
      setFailed(false);
    };
  }, [roomId, repairs, exchange?.pair, exchange?.state, link]);

  if (!linkText && !notice && !heldText && !unpaired && !blocked) return null;
  const pair = exchange.pair ?? null;
  const release = action => write(HOLD, { pair, origin: held.origin, epoch: held.epoch, held_n: held.n, action });
  const clearStop = () => write(HOLD, { pair, held_n: null, action: "resume_habit" });
  const button = (words, act) => html`
    <button type="button" class="secondary" disabled=${!ready} onClick=${act}>${words}</button>`;
  return html`<section class="exchange-status" aria-label="Exchange">
    ${unpaired ? html`<p class="exchange-note">${pairingLine()}</p>` : null}
    ${linkText ? html`<p class="exchange-note">${linkText}</p>` : null}
    ${notice ? html`<p class="exchange-note">${notice}</p>` : null}
    ${blocked ? html`<p class="exchange-note">${blockedPushLine()}</p>` : null}
    ${heldText ? html`<p class="exchange-note">${heldText}${owner ? html`
      ${button("Fetch again", () => release("again"))}
      ${heldSkippable(held.why) ? button("Skip", () => release("skip")) : null}` : null}</p>` : null}
    ${owner && stopped ? html`<p class="exchange-note">${button("Clear the stop", clearStop)}</p>` : null}
    ${repairs && failed && revision === null ? html`<p class="exchange-note">
      <span role="status">Could not load what this repair needs.</span>${" "}
      <button type="button" class="secondary" onClick=${() => read()}>Try again</button></p>` : null}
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

// The part of the slot "banner": the bar of the open shared room. It shows what the person may
// read and offers what they may write. index.js draws it in the part of that slot once the room's snapshot carries its
// `exchange` key.
export function ExchangeStatusBanner() {
  const roomId = useStore(openSharedId);
  const exchange = useStore(state => (roomId ? state.rooms?.[roomId]?.exchange ?? null : null));
  const owner = useStore(state => can("administer", state));
  if (!roomId || !exchange) return null;
  return html`<${ExchangeStatus} roomId=${roomId} exchange=${exchange} owner=${owner} />`;
}
