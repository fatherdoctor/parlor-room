import { answered, request } from "../core/api.js";
import { textElement } from "../core/legacy-dom.js";
import { html, render } from "../vendor/preact-htm.js";
import { ANSWER_MS } from "./link-once.js";

const POLL_FIELD = "secret";
const LINK_FIELD = "key";
const POLL_MS = 2000;
// One check that stalls counts as lost after this time. An approval stays 60 seconds on the server, so there is time to ask again.
const CHECK_MS = 10000;
// A poll that lost its way says nothing, so a couple of them are tried again before the screen ends.
const LOST_POLLS = 2;
const AGAIN = "Press Connect again.";
const EXPIRED = `This request expired or is no longer available. ${AGAIN}`;
const DENIED = `The request was not approved on the other device. ${AGAIN}`;
const LINK_MODE = "This site uses one-time links. Ask the owner for a sign-in link.";
const LIMITED = "Too many tries. A one-time sign-in link still works.";
const FAILED = `Parlor Room could not connect this device. ${AGAIN}`;
export const APPROVAL_OVER = `This approval no longer works. ${AGAIN}`;

function failure(error) {
  if (error.status === 401) return EXPIRED;
  if (error.status === 409 && error.error === "link_mode") return LINK_MODE;
  if (error.status === 429) return LIMITED;
  return FAILED;
}

async function cancel(body) {
  try {
    await answered(request("/api/connect/cancel", body), ANSWER_MS);
  } catch (error) {
    if (error.status !== 401) throw error;
  }
}

function showNumber(parent, number, seconds, body, signal) {
  const box = textElement("div", "", "sign-in passkey connect-number");
  parent.replaceChildren(box);
  return new Promise(resolve => {
    const deadline = Date.now() + seconds * 1000;
    let check = null; // Cuts off the poll that is on its way.
    let over = false; // The countdown reached zero.
    let pollTimer;
    let clock;
    let shown;
    let missed = 0; // Consecutive polls that brought no answer.
    const finish = result => {
      clearTimeout(pollTimer);
      clearInterval(clock);
      signal.removeEventListener("abort", leave);
      check?.abort();
      if (body) delete body[POLL_FIELD];
      body = null;
      resolve(result);
    };
    const leave = () => finish({});
    const stop = event => {
      if (!body) return;
      event.currentTarget.disabled = true;
      const ending = cancel({ ...body });
      finish({ ending });
    };
    const tick = () => {
      const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      if (left === shown) return;
      shown = left;
      // The live text changes at minute boundaries, while the timer updates visually.
      const minutes = Math.ceil(left / 60);
      const status = left ? `Waiting for approval. ${minutes} ${minutes === 1 ? "minute" : "minutes"} or less left.`
        : "Time is up. Checking once more for an approval.";
      render(html`
        <h2>Connect this computer</h2>
        <p>Open Parlor Room on a device that is signed in and tap this number there.</p>
        <div class="connect-card">
          <div class="connect-digits" aria-label=${`Verification number ${number}`}>${number}</div>
          <div class="connect-time">
            <span role="timer" aria-live="off">${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left</span>
          </div>
          <span class="visually-hidden" role="status">${status}</span>
        </div>
        <button class="secondary" type="button" onClick=${stop}>Cancel</button>
      `, box);
      if (left) return;
      // The owner can have approved after the last answer, so the server is asked once more. A poll that is on its way
      // can have been answered before the approval: it ends first, and then asks that last time itself.
      over = true;
      clearInterval(clock);
      if (check) return;
      clearTimeout(pollTimer);
      poll();
    };
    // The request is over on the server only when it says so, so the screen cancels it when it ends without that answer.
    // The cancel is not awaited: a hanging one must not keep the frozen number on the screen.
    const giveUp = words => {
      cancel({ ...body }).catch(() => {});
      return finish({ words });
    };
    const ask = async () => {
      const cut = check = new AbortController();
      try {
        return await answered(request("/api/connect/poll", body, undefined, cut.signal), CHECK_MS);
      } finally {
        // Lets go of the connection of a stalled poll. After an answer this does nothing.
        cut.abort();
        check = null;
      }
    };
    const poll = async () => {
      const last = over;
      let delay = POLL_MS;
      try {
        const answer = await ask();
        if (!body) return;
        // A successful POST with an unreadable body can be an interrupted response.
        if (answer === null) throw new Error("Missing poll response");
        missed = 0;
        if (answer?.status === "approved") return finish({ [LINK_FIELD]: answer[LINK_FIELD] });
        if (answer?.status === "denied") return finish({ words: DENIED });
        if (answer?.status !== "waiting") return finish({ words: FAILED });
      } catch (error) {
        if (!body) return;
        if (error.status === 429) {
          // The server answered, so the connection is good and the count of lost polls starts anew.
          missed = 0;
          if (Number.isFinite(error.retry_after) && error.retry_after > 0) delay = error.retry_after * 1000;
        } else if (error.status === undefined || error.status >= 500) {
          // A drop or a stall carries no status, and a server fault is often only for a moment: ask again a couple of times.
          // After the countdown the last poll decides.
          if (++missed > LOST_POLLS && !over) return giveUp(failure(error));
        } else {
          return finish({ words: failure(error) });
        }
      }
      if (last) return giveUp(EXPIRED);
      pollTimer = setTimeout(poll, over ? 0 : delay);
    };
    signal.addEventListener("abort", leave, { once: true });
    clock = setInterval(tick, 250);
    pollTimer = setTimeout(poll, POLL_MS);
    tick();
    box.querySelector("button")?.focus();
  });
}

// The caller owns the sign-in view and puts it back after each completed request.
export async function connectStart(parent, ready, make) {
  const cut = new AbortController();
  const leave = () => cut.abort();
  window.addEventListener("pagehide", leave, { once: true });
  try {
    const answer = await request("/api/connect/start", {});
    const body = { id: answer.id, [POLL_FIELD]: answer[POLL_FIELD] };
    delete answer[POLL_FIELD];
    if (cut.signal.aborted || new URL(answer.canonical_origin).origin !== location.origin) {
      const ending = cancel({ ...body });
      delete body[POLL_FIELD];
      await ending;
      if (cut.signal.aborted) return {};
      ready(answer);
      return { moved: true };
    }
    const result = await showNumber(parent, answer.number, answer.seconds, body, cut.signal);
    if (result.ending) await result.ending;
    if (!cut.signal.aborted && result[LINK_FIELD]) {
      const ceremony = make(result[LINK_FIELD], "", cut.signal);
      delete result[LINK_FIELD];
      return await ceremony ? { signedIn: true } : { words: cut.signal.aborted ? "" : APPROVAL_OVER };
    }
    return result;
  } catch (error) {
    return { words: cut.signal.aborted ? "" : failure(error) };
  } finally {
    window.removeEventListener("pagehide", leave);
  }
}
