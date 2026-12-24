// Requests to the server (docs/architecture.md, section 5.5). No other page module calls `fetch`.
import { canNeedTouch, withTouch } from "./touch.js";

// Sends one request, and asks for a touch when the server wants one (core/touch.js). `finish` gets { response, answer }: the
// answer is null when it is no JSON, and `unread` says why. `line` is there when core/touch.js has words for the person.
export function exchange(path, body, words, finish) {
  const options = { cache: "no-store", credentials: "same-origin" };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json" };
    try {
      options.body = JSON.stringify(body);
    } catch (error) {
      return Promise.reject(error);
    }
  }
  const queued = body !== undefined && canNeedTouch(path, options.body, words);
  return withTouch(words, queued, async proof => {
    const response = await fetch(path, proof ? { ...options, headers: { ...options.headers, "Parlor-Touch": proof } } : options);
    try {
      return { response, answer: await response.json() };
    } catch (unread) {
      // A 204 has no body, and a refusal can come from a proxy. The status still tells the caller enough.
      return { response, answer: null, unread };
    }
  }, finish);
}

// A GET answers with its JSON, and a POST with its JSON or null when it has none. A refusal throws an error that carries `status`, and the
// `error` word and `retry_after` seconds when the server gave them. An act that can need a touch gives `words` that name it,
// such as "add a device". A touch that was cancelled throws an error with the word "touch_cancelled" and no status.
export function request(path, body, words) {
  return exchange(path, body, words, ({ response, answer, unread, line }) => {
    if (response.ok) {
      if (unread && body === undefined) throw unread;
      return answer;
    }
    const error = new Error(line ?? "Parlor Room request failed");
    error.status = response.status;
    error.error = answer?.error;
    error.retry_after = answer?.retry_after;
    // Only a 422 names what is wrong with the text in words meant for the person.
    if (response.status === 422 && typeof answer?.error === "string") error.message = answer.error;
    throw error;
  });
}

// Fails when the answer takes longer. A connection that broke without a word would else keep a message waiting for ever.
// Give it the promise of `request` itself: that one has a `limit` that leaves out the time of the person.
export function answered(promise, ms) {
  let stop;
  const late = new Promise((_, reject) => {
    const end = () => reject(new Error("No answer in time"));
    if (promise?.limit) stop = promise.limit(ms, end);
    else {
      const timer = setTimeout(end, ms);
      stop = () => clearTimeout(timer);
    }
  });
  return Promise.race([promise, late]).finally(() => stop());
}
