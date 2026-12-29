// The exchange room of the page: the link status above a shared room, the state of an own message, the held
// banner, the habit stop and the cut (docs/designs/v05-exchange-room.md, section 7, task 26). The words below are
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
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.js";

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

const PARTNER = "the partner";

// The line of the link above the room (F6, F15): every word of LINK_WORDS, and `cut` said as the task words.
// A word the contract does not have draws no line.
export function linkLine(link) {
  if (link === "cut") return "Cut off";
  return typeof link === "string" && LINK_WORDS.includes(link) ? `Link: ${link}` : null;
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
// them, so the words of design 3.10, F15 and F23 stand in one place and the names of this folder stay as they are.
export { crossedLine, outboundLine } from "../room-feed/message.js";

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

// The panel above the open shared room. `exchange` is the snapshot's `exchange` key — absent in a local room, so
// the banner part draws nothing there — and `owner` is can("administer"). The owner's writes carry the key-file
// revision (design 3.12), read from GET /api/exchange/status, owner only; a write button stays disabled until it
// arrives, because the server refuses a write without it as stale.
export function ExchangeStatus({ roomId, exchange, owner = false }) {
  const [revision, setRevision] = useState(null);
  const [asking, setAsking] = useState(false);
  const [cut, setCut] = useState(false);
  const [note, setNote] = useState(null);
  // `round` counts the ended writes, and `read` is the round of the last answered status: the buttons wait between.
  const [round, setRound] = useState(0);
  const [read, setRead] = useState(0);
  const flow = useRef({ pending: false, token: 0 });
  const link = exchange?.link ?? null;
  const reason = exchange?.link_reason ?? null;
  const held = exchange?.held ?? null;
  const partner = exchange?.partner?.label ?? PARTNER;
  const isCut = cut || link === "cut";
  const ready = Number.isSafeInteger(revision) && read === round;

  // The revision is read again after each write, because a cut raises it and the removal after the cut needs the new
  // one, and when the snapshot shows another pairing or link. A failed read keeps the old number: the server refuses
  // a stale write, and a cut must stay within reach.
  useEffect(() => {
    if (!owner) return undefined;
    let live = true;
    request(`/api/exchange/status?${new URLSearchParams({ room: roomId })}`).then(answer => {
      if (live) setRevision(Number.isSafeInteger(answer?.revision) ? answer.revision : null);
    }, () => {}).finally(() => { if (live) setRead(round); });
    return () => { live = false; };
  }, [roomId, owner, exchange?.pair, exchange?.state, link, round]);

  // Another room takes the local words away: a note of one room is no word of another, and the revision of one
  // room is no revision of another until its own GET answers. The token goes with them, so a write still out
  // for the old room lands in no room (the pattern of hosts/host-list.js).
  useEffect(() => {
    flow.current.token += 1;
    flow.current.pending = false;   // a write still out for the old room holds back no write of this one
    setRevision(null);
    setAsking(false);
    setCut(false);
    setNote(null);
  }, [roomId]);
  // The local "Cut off" word ends when the snapshot says another link: a new pairing after a cut is a new
  // pairing (3.11). The answer of the cut shows the word until the next snapshot arrives.
  const seenLink = useRef(link);
  useEffect(() => {
    if (seenLink.current === link) return;
    seenLink.current = link;
    setAsking(false);
    if (link !== "cut") setCut(false);
  }, [link]);

  // One write at a time, so a double press sends one request (the pattern of hosts/host-list.js). A write that
  // is still out when the room changes carries its token no more, so its answer and its error are dropped.
  const write = (path, body, done) => {
    if (flow.current.pending || !ready) return;
    flow.current.pending = true;
    const token = flow.current.token;
    setNote(null);
    request(path, body).then(answer => {
      if (token === flow.current.token) done(answer);
    }, error => {
      if (token === flow.current.token) setNote(errorText(error));
    }).finally(() => {
      if (token !== flow.current.token) return;
      flow.current.pending = false;
      setRound(count => count + 1);
    });
  };
  const streamBody = action => ({
    room: roomId, pair: exchange?.pair ?? null, origin: held.origin, epoch: held.epoch,
    held_n: held.n, action, revision,
  });
  const again = () => write("/api/exchange/hold", streamBody("again"), () => {});
  const skip = () => write("/api/exchange/hold", streamBody("skip"), () => {});
  const clearStop = () => write("/api/exchange/hold", {
    room: roomId, pair: exchange?.pair ?? null, held_n: null, action: "resume_habit", revision,
  }, () => {});
  const cutOff = () => {
    if (flow.current.pending) return;   // the question stays until its write can go
    setAsking(false);
    write("/api/exchange/cut", { room: roomId, revision }, answer => {
      if (answer?.state === "cut") setCut(true);
    });
  };
  const purge = () => write("/api/exchange/purge-external", { room: roomId, revision },
    answer => setNote(purgeLine(answer?.removed, partner)));

  if (!exchange) return null;
  const linkText = linkLine(isCut ? "cut" : link);
  const notice = isCut ? null : reasonNotice(reason, partner);
  const heldText = isCut ? null : heldNotice(held, partner);
  const stopped = reason === "habit_broken" && !isCut;
  return html`<section class="exchange-status" aria-label="Exchange">
    ${linkText ? html`<p class="exchange-note">${linkText}</p>` : null}
    ${notice ? html`<p class="exchange-note">${notice}</p>` : null}
    ${heldText ? html`<p class="exchange-note">${heldText}${owner && held ? html`
      <button type="button" class="secondary" disabled=${!ready} onClick=${again}>Fetch again</button>
      ${heldSkippable(held.why) ? html`<button type="button" class="secondary" disabled=${!ready} onClick=${skip}>Skip</button>` : null}` : null}</p>` : null}
    ${owner && stopped ? html`<p class="exchange-note"><button type="button" class="secondary" disabled=${!ready} onClick=${clearStop}>Clear the stop</button></p>` : null}
    ${owner && !isCut ? (asking ? html`<p class="exchange-note">${cutQuestion(partner)}
      <button type="button" class="secondary" disabled=${!ready} onClick=${cutOff}>Cut off</button>
      <button type="button" class="secondary" onClick=${() => setAsking(false)}>Cancel</button></p>`
      : html`<p class="exchange-note"><button type="button" class="secondary" disabled=${!ready} onClick=${() => setAsking(true)}>Cut off</button></p>`) : null}
    ${owner ? html`<p class="exchange-note"><button type="button" class="secondary" disabled=${!ready} onClick=${purge}>Remove external messages</button></p>` : null}
    ${note ? html`<p class="exchange-note" role="status">${note}</p>` : null}
  </section>`;
}

// The open shared room, read the way index.js reads it: the kind of the open room comes from its snapshot first
// and from the list after it. A local room, a session and no open chat draw nothing.
function openSharedId({ sessions = [], activeId = null, rooms = {} }) {
  const entry = sessions.find(row => row.id === activeId);
  if (entry?.kind !== "room") return null;
  const kind = rooms[activeId]?.room?.kind ?? entry.room_kind;
  return kind === "shared" ? entry.id : null;
}

// The part of the banner slot (task 25's slot "banner"): the status panel of the open shared room. It shows what
// the person may read and offers what they may write. index.js draws it in the part of that slot, in place of the one
// line of the room until the room's first snapshot carries its `exchange` key.
export function ExchangeStatusBanner() {
  const roomId = useStore(openSharedId);
  const exchange = useStore(state => (roomId ? state.rooms?.[roomId]?.exchange ?? null : null));
  const owner = useStore(state => can("administer", state));
  if (!roomId || !exchange) return null;
  return html`<${ExchangeStatus} roomId=${roomId} exchange=${exchange} owner=${owner} />`;
}
