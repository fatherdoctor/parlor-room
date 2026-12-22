// Requests to the server (docs/architecture.md, section 5.5). No other page module calls `fetch`.

// A GET answers with its JSON, and a POST with its JSON or null when it has none. A refusal throws an error that carries `status`, and the
// `error` word and `retry_after` seconds when the server gave them.
export async function request(path, body) {
  const options = { cache: "no-store", credentials: "same-origin" };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    const error = new Error("Parlor Room request failed");
    error.status = response.status;
    let answer = null;
    try {
      answer = await response.json();
    } catch {
      // A refusal can come from a proxy, with a body that is not JSON. The status still tells the caller enough.
    }
    error.error = answer?.error;
    error.retry_after = answer?.retry_after;
    // Only a 422 names what is wrong with the text in words meant for the person.
    if (response.status === 422 && typeof answer?.error === "string") error.message = answer.error;
    throw error;
  }
  if (body === undefined) return response.json();
  try {
    return await response.json();
  } catch {
    return null;
  }
}

// Fails when the answer takes longer. A connection that broke without a word would else keep a message waiting for ever.
export function answered(promise, ms) {
  let timer;
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("No answer in time")), ms); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}
