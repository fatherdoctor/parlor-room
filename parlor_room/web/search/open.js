// Opening a chat at the message of a search result: wait for the chat, look in the messages that the page holds, else
// load the page around the message and show it as a window of older messages. A session keeps its window as
// `found` on its state and messages/ui-messages.js draws it; a room keeps it in the part `found` of room-feed/state.js.
// An answer that comes too late is dropped: `finding` marks the load that is still wanted, and whatever ends a window
// takes the mark away with it.
import { renderFooter } from "../composer/ui-composer.js";
import { getState, subscribe } from "../core/store.js";
import { renderEvents } from "../messages/ui-messages.js";
import { roomUi, setRoomUi, windowFeed, windowOf } from "../room-feed/feed.js";
import { around } from "./find.js";

const STEP_MS = 50;         // between two looks at a chat that is not there yet
const GIVE_UP_MS = 20000;   // the longest wait for the first snapshot of a chat
const SLOW_MS = 300;        // a load that takes longer says so
const DRAWS = 20;           // the most frames to wait for the row of a message
const LOADING = "Loading message…";
const GONE = "This message is not in the chat any more.";
const FAILED = "Could not load the message. Try again.";

let current = null;  // the result that is being opened

const pause = ms => new Promise(done => setTimeout(done, ms));
const frame = () => new Promise(done => requestAnimationFrame(done));
const session = chat => getState().chats?.[chat];

// The line of a session without the word on a result: what that word took the place of comes back. A line that
// something else put there since stays.
const unsaid = feedback => feedback?.found ? feedback.before : feedback;

// The line about the result, where the chat shows its notices; no text takes it away.
function say(chat, room, text, error = false) {
  if (room) {
    const { note, ...rest } = roomUi().found[chat] ?? {};
    const next = text ? { ...rest, note: text } : rest;
    if (text !== note) setRoomUi("found", chat, Object.keys(next).length ? next : undefined);
    return;
  }
  const state = session(chat);
  if (!state || (!text && !state.feedback?.found)) return;
  const before = unsaid(state.feedback) ?? null;
  state.feedback = text ? { text, error, found: true, before } : before;
  if (getState().activeId === chat) renderFooter();
}

function closeWindow(chat, room) {
  if (room) return setRoomUi("found", chat, undefined);
  const state = session(chat);
  if (!state?.found) return;
  state.found = undefined;
  renderEvents(state);
  renderFooter();
}

// What the page holds of a chat: the live list, never a window.
function live(chat, room) {
  if (room) return roomUi().feeds[chat]?.messages ?? [];
  const state = session(chat);
  return [...(state?.older ?? []), ...(state?.events ?? [])];
}

// True when the chat is open and has its first snapshot. A message that is held does not wait for a lost connection.
function isReady(chat, room, id) {
  if (getState().activeId !== chat) return false;
  const connection = room ? getState().rooms?.[chat]?.connection : session(chat)?.connection;
  if (room && !roomUi().feeds[chat]) return false;
  return connection === "connected" || (connection !== "connecting" && live(chat, room).some(item => item.id === id));
}

const rowOf = (room, id) => {
  const list = document.querySelector(room ? ".room > .feed" : "#events");
  const rows = [...list?.querySelectorAll("[data-message-id], [data-activity-id]") ?? []];
  return rows.find(node => (node.dataset.messageId ?? node.dataset.activityId) === id);
};

// Scrolls the message to the middle, marks it and gives it the focus. The frames also let the drawer of a phone close
// first, which takes the focus, and a new feed go to its end.
async function show(wanted, room, id) {
  let row = null;
  for (let drawn = 0; !row && drawn < DRAWS; drawn += 1) {
    await frame();
    await frame();
    if (!wanted()) return;
    row = rowOf(room, id);
  }
  if (!row) return;
  for (const old of document.querySelectorAll("[data-found]")) old.removeAttribute("data-found");
  const steps = row.closest("details");
  if (steps) steps.open = true;
  row.setAttribute("data-found", "");
  row.tabIndex = -1;
  const scroller = room ? row.closest(".feed") : document.getElementById("history");
  const box = scroller.getBoundingClientRect();
  const own = row.getBoundingClientRect();
  // At once, without a smooth scroll: a new snapshot would stop one half way, and some people ask for none.
  scroller.scrollTop += own.top - box.top - Math.max(0, (box.height - own.height) / 2);
  row.focus({ preventScroll: true });
}

async function reach(job, entry, hit) {
  const { chat, id } = hit;
  const room = entry.kind === "room";
  // The last word of this load. The timer of the loading line dies first: it must not speak after it.
  const last = text => {
    clearTimeout(job.slow);
    say(chat, room, text);
  };
  for (let waited = 0; current === job && !isReady(chat, room, id); waited += STEP_MS) {
    if (waited >= GIVE_UP_MS) return fail(job, room, FAILED);
    await pause(STEP_MS);
  }
  if (current !== job) return;
  if (live(chat, room).some(item => item.id === id)) {
    closeWindow(chat, room);
    last("");
    return show(() => current === job, room, id);
  }
  // The mark of this load. A send, a new generation and "Newest messages" take it away.
  const state = room ? null : session(chat);
  const { generation, earlier } = room ? roomUi().feeds[chat] : state;
  if (room) setRoomUi("found", chat, { ...roomUi().found[chat], generation, finding: job });
  else state.finding = job;
  job.wanted = () => current === job && (room
    ? roomUi().found[chat]?.finding === job && roomUi().feeds[chat]?.generation === generation
    : state.finding === job && state.generation === generation);
  let page = null;
  try {
    page = await around(entry, hit, { generation, earlier });
  } catch {
    if (job.wanted()) await fail(job, room, FAILED);
    return;
  }
  // A new generation ends the load, and the line about it goes too.
  if (!job.wanted()) return current === job ? last("") : undefined;
  if (!page) return fail(job, room, GONE);
  last("");
  if (room) {
    setRoomUi("found", chat, windowFeed(generation, page, job));
  } else {
    state.found = { events: page.events, earlier: page.earlier, week: page.week === true };
    renderEvents(state);
    renderFooter();
  }
  // Still the window that this load made.
  return show(() => current === job && (room ? windowOf(chat)?.key === job : Boolean(state.found)), room, id);
}

// The chat stays at its live end and says why.
async function fail(job, room, text) {
  const { chat } = job;
  clearTimeout(job.slow);
  closeWindow(chat, room);
  say(chat, room, text, true);
  await frame();
  await frame();
  if (current !== job) return;
  const scroller = room ? document.querySelector(".room > .feed") : document.getElementById("history");
  if (scroller) scroller.scrollTop = scroller.scrollHeight;
}

export async function openFound(result) {
  const { chat } = result;
  const entry = getState().sessions?.find(item => item.id === chat);
  if (!entry) return;
  const room = entry.kind === "room";
  const job = { chat };
  job.wanted = () => current === job;
  current = job;
  say(chat, room, "");
  job.slow = setTimeout(() => { if (job.wanted()) say(chat, room, LOADING); }, SLOW_MS);
  try {
    // The hash route selects the chat and opens its stream first.
    await pause(0);
    await reach(job, entry, result);
  } finally {
    clearTimeout(job.slow);
  }
}

// Ends what belongs to a chat that is left, and the window of a room when the person sends a message there. A session
// does the latter in composer/ui-composer.js.
export function followChats() {
  let open = null;
  let posts;
  subscribe(state => {
    const active = state.activeId ?? null;
    const now = state["ui.room-feed"]?.posts[active];
    if (active !== open) {
      const left = open;
      open = active;
      posts = now;
      if (current && current.chat !== active) current = null;
      if (left === null) return;
      const old = session(left);
      if (old) {
        old.found = old.finding = undefined;
        old.feedback = unsaid(old.feedback);
      }
      setRoomUi("found", left, undefined);
    } else if (now !== posts) {
      const known = new Set(posts?.map(post => post.id));
      posts = now;
      // A message that was just sent waits. One that the tab kept over a reload does not.
      if (now?.some(post => post.state === "waiting" && !known.has(post.id))) setRoomUi("found", active, undefined);
    }
  });
}
