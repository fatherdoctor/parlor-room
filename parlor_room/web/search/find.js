// The search of the page: one search at a time over the texts a person types, and the pages of history around one
// hit. This file is the requests and the data of the search; the line, the results and the view are other files of
// this folder. `readWithin` of core/api.js is the only way out (docs/architecture.md, section 5.5).
import { readWithin } from "../core/api.js";

const SHORTEST = 2;    // the fewest characters of a text that can be searched, as parlor_room/search/match.py
export const LONGEST = 100;   // the most characters of the same, counted as Python counts a str
const RETRIES = 5;     // the times the same text goes out again after a 429, before the search fails
const WAIT = 1;        // the seconds of one wait when the server gave no positive number
const PAGES = 4;       // the most pages `around` reads for one hit
// The longest wait for one whole answer, a search or one page of history. The server ends a search after 5 seconds
// (parlor_room/search/chats.py), so a longer wait is a connection that stalled. A wait after a 429 does not count.
export const DEADLINE_MS = 15000;
const FAILED = "Search failed. Try again.";

// The text as the server tidies it: a run of whitespace becomes one space and the ends go. The count is of code
// points and not of UTF-16 units, so one emoji is one character, as `len` of a str says.
function tidy(text) {
  return String(text ?? "").replaceAll(/\s+/gu, " ").trim();
}

// False when the text cannot be searched: no character of its own, too few characters, or too many.
function searchable(text) {
  const count = [...tidy(text)].length;
  return count >= SHORTEST && count <= LONGEST;
}

// The address of one ask. A chat of null is every chat of the list, so no `chat` word goes then; URLSearchParams
// encodes the text and the ID, so an ID that holds `&` or `#` stays one value.
function address({ text, chat }) {
  const params = new URLSearchParams({ q: text });
  if (chat !== null) params.set("chat", chat);
  return `/api/search?${params}`;
}

// The seconds of one wait: what the server said when it is a positive number, and WAIT else.
const waitOf = value => (typeof value === "number" && value > 0 ? value : WAIT);

// The milliseconds of one wait. The timer is the page's `setTimeout`, so a test can run the clock by hand.
const pause = ms => new Promise(done => setTimeout(done, ms));

// One search at a time: a text that is typed while a search runs waits, and only the newest one is asked. `show` gets
// the state of the search as the page draws it. The promise of `ask` ends when the ask has ended: its answer shown,
// dropped, or left to a newer one. A text that waits, and one that cannot be searched, end at once.
export function searcher(show) {
  let current = null;   // the newest ask; only the answer of this one may be shown
  let waiting = null;   // the newest ask that waits while another runs; null when none waits
  let running = null;   // the ask whose request is on its way; null when none runs

  // One ask from the moment its request goes out until its answer is shown, dropped, or left to a newer one.
  async function run(now) {
    running = now;
    // The state stays "busy" while a 429 waits, so this one sign covers the whole ask.
    show({ text: now.text, chat: now.chat, state: "busy" });
    let tries = 0;
    for (;;) {
      let answer = null;
      let trouble = null;
      try {
        answer = await readWithin(address(now), DEADLINE_MS);
      } catch (error) {
        // The deadline ends here too, as an error with no status: the slot is free and a late answer has no reader.
        trouble = error;
      }
      // A 429 is no failure: the server runs two searches at once and this one was the third, so the same text goes
      // out again after the wait. After RETRIES of them the server is still busy, and the search fails as any other.
      if (trouble?.status === 429 && tries < RETRIES) {
        tries += 1;
        await pause(waitOf(trouble.retry_after) * 1000);
        // A newer text came during the wait: this ask ends here, and the newer one goes out from `ended`.
        if (current !== now) return ended(now);
        continue;
      }
      return ended(now, { answer, trouble });
    }
  }

  // The request of `now` ended. The newest waiting text goes out now; else the answer of `now` is shown when it is
  // still the newest ask, and a text that came after it leaves it unshown.
  async function ended(now, outcome) {
    running = null;
    if (waiting) {
      const next = waiting;
      waiting = null;
      return run(next);
    }
    // A newer text came while the request ran, so its answer is not shown and nothing else is asked.
    if (current !== now) return;
    if (outcome?.trouble) {
      // Only a 422 names what is wrong with the text; every other refusal gets the same words.
      show({ text: now.text, chat: now.chat, state: "failed",
        words: outcome.trouble.status === 422 ? outcome.trouble.message : FAILED });
      return;
    }
    // An answer that holds none of the four words shows no hit, no more, no chat left unread and no seven-day end.
    const found = outcome?.answer ?? {};
    show({ text: now.text, chat: now.chat, state: "done", results: found.results ?? [],
      more: found.more ?? false, unread: found.unread ?? [], week: Array.isArray(found.week) ? found.week : [] });
  }

  function ask(text, chat = null) {
    const now = { text, chat };
    current = now;
    // Only the newest text waits: a text that comes after this one takes its place. A text that cannot be searched is
    // not asked and waits for nothing, so an answer on its way for an older text stays unshown.
    waiting = null;
    if (!searchable(text)) {
      show({ text, chat, state: "idle" });
      return Promise.resolve();
    }
    if (running) {
      waiting = now;
      return Promise.resolve();
    }
    return run(now);
  }

  return { ask };
}

// One page of the history of one chat: a session page by its generation and its cursor, a room page by its cursor.
function page(entry, before, generation) {
  const room = entry?.kind === "room";
  const params = new URLSearchParams(room ? { room: entry.id, before } : { session: entry.id, generation, before });
  return readWithin(`/api/${room ? "room/history" : "history"}?${params}`, DEADLINE_MS);
}

// The messages around one hit, or null when no page holds it any more. `entry` is an entry of the chat list and `hit`
// one of the results of a search. `at` is the `before` the walk begins with: the page that holds the hit for a room,
// and the page above it for a session, which names none for its first older page. `earlier` is where the messages that
// the page holds begin, for a hit that has no `at` of its own. An error of a request goes to the caller,
// and so does a page that is not here at its deadline.
export async function around(entry, hit, { generation, earlier } = {}) {
  const start = hit?.at ?? earlier;
  // Without a place to begin the walk there is nothing to ask for, so no request goes out.
  if (start === null || start === undefined) return null;
  const room = entry?.kind === "room";
  const list = room ? "messages" : "events";
  const loaded = [];
  let before = start;
  let found = false;
  for (let read = 0; read < PAGES; read += 1) {
    const one = (await page(entry, before, generation)) ?? {};
    const items = one[list] ?? [];
    loaded.push(one);
    found = items.some(item => item?.id === hit?.id);
    if (found) break;
    // An `earlier` that is the same again is no page below this one, so the walk ends here rather than read one page
    // twice. No `earlier` at all says that this page holds the oldest item of the chat.
    const next = one.earlier ?? null;
    if (next === null || String(next) === String(before)) break;
    before = next;
  }
  if (!found) return null;  // the chat no longer holds the message: no page of the walk has it
  // The pages are joined oldest first and every ID comes once, so the reader reads the talk from where it begins.
  const seen = new Set();
  const keep = items => (items ?? []).filter(item => {
    if (seen.has(item?.id)) return false;
    seen.add(item?.id);
    return true;
  });
  const oldest = [...loaded].reverse();
  // `earlier` is the one of the oldest page that was loaded, and null when that page holds the beginning.
  const more = oldest.at(0).earlier ?? null;
  if (room) {
    return {
      messages: oldest.flatMap(item => keep(item.messages)),
      earlier: more,
      // Every page names the pictures and the people of its own messages; one record of all of them is the answer.
      images: Object.assign({}, ...oldest.map(item => item.images)),
      people: Object.assign({}, ...oldest.map(item => item.people)),
    };
  }
  return { events: oldest.flatMap(item => keep(item.events)), earlier: more, week: oldest.at(0).week === true };
}
