// Who uses this page, and what that person may do. This slice only decides what the page offers, and protects nothing: the
// server checks each request by itself. When the person changes or signs out, this file empties the page: it loads again.
import { browserSession, browserStorage, clearDrafts, moveChatDrafts } from "../lib/device-prefs.js";
import { request } from "./api.js";
import { createSlice, getState } from "./store.js";
import { currentView } from "./view.js";

// Where this browser keeps the order of the mailbox pairs (IDs only). It belongs to one person.
export const PAIR_ORDER = "parlor-room-mail-order";
// Where a tab keeps whose room posts are in its storage. A browser can drop a tab in the background and start it again
// after another person has signed in.
const WHOSE = "parlor-room-whose";
const MAIL_CHECK_MS = 60000;
// What one tab says to the others: nothing but one of these words.
const CHANNEL = "parlor-room";
const SIGNED_OUT = "ended";
const LOOK = "changed";

// Until the server says who is there, every device that got in is one owner.
const slice = createSlice("me", {
  account: null, label: "", role: "owner", capabilities: ["read", "write", "administer"], mail: [], devices: [],
});

// Questions to the server and edits of this page take their numbers from one row. `shown` is the number of what the page
// shows: an answer to a question from before it is old, however late it comes, and would undo the edit.
let turns = 0;
let shown = 0;

// An edit of this page. It is newer than each question that is still on its way.
export function setMe(value) {
  turns += 1;
  shown = turns;
  slice.update(() => value);
}

export const me = state => state.me;

// `word` is "read", "write" or "administer".
export function can(word, state = getState()) {
  return me(state).capabilities.includes(word);
}

// --- The answer of the server ---

// The person of the last answer, or null while the server gave none.
let known = null;
let ended = false;

// True from the end of the identity until the page has loaded again. Nothing may be drawn or connected in between.
export const identityEnded = () => ended;

const identityOf = ({ account, role, revision }) => JSON.stringify([account, role, revision ?? null]);

// The answer, or null when the server has no such route yet.
async function askMe() {
  let answer;
  try {
    answer = await request("/api/me");
  } catch (error) {
    // UNTIL THE SERVER HAS ITS PART: these two answers keep the one owner above. A later change removes this line.
    if (error.status === 404 || (error.status === 503 && error.error === "not_built")) return null;
    throw error;
  }
  if (typeof answer?.account !== "string" || !Array.isArray(answer.capabilities)) throw new TypeError("The answer names nobody.");
  return answer;
}

// The first question of the page. It throws when the server refuses or does not answer.
export async function loadMe() {
  let answer;
  try {
    answer = await askMe();
  } catch (error) {
    if (error.status === 401) forget();
    throw error;
  }
  if (!answer) return;
  known = identityOf(answer);
  keepOwnPosts();
  setMe(filled(answer));
}

const filled = answer => ({ ...answer, label: answer.label ?? "", mail: answer.mail ?? [], devices: answer.devices ?? [] });

// Shows the answer to the question with the number `turn`, unless the page shows something newer already.
function show(answer, turn) {
  if (turn < shown) return;
  shown = turn;
  slice.update(() => filled(answer));
}

// Runs before any room is drawn. Posts and saved drafts of another person go, and so do any that nobody is named for:
// a request that ended while the page was closing can have written one after `forget`.
function keepOwnPosts() {
  let ownTab;
  try {
    const session = browserSession();
    if (session?.getItem(WHOSE) === known) {
      ownTab = session;
    } else if (session) {
      session.clear();
      session.setItem(WHOSE, known);
    }
  } catch {
    // Storage can be turned off. It then holds nothing.
  }
  try {
    const storage = browserStorage();
    if (storage && storage.getItem(WHOSE) !== known) {
      clearDrafts(storage);
      storage.setItem(WHOSE, known);
    }
    if (ownTab && storage) moveChatDrafts(ownTab, storage);
  } catch {
    // As above.
  }
}

// --- The end of an identity ---

function forgetPairOrder() {
  try {
    browserStorage()?.removeItem(PAIR_ORDER);
  } catch {
    // As above.
  }
}

function forget() {
  forgetPairOrder();
  const storage = browserStorage();
  clearDrafts(storage);
  try {
    storage?.removeItem(WHOSE);
  } catch {
    // As above.
  }
  try {
    browserSession()?.clear();
  } catch {
    // As above.
  }
}

let channel;

// The channel to the other tabs, or null in a browser without one: its tabs find out on focus.
function tabs() {
  if (channel === undefined) {
    try {
      channel = new BroadcastChannel(CHANNEL);
    } catch {
      channel = null;
    }
  }
  return channel;
}

// This tab signed out. Whoever calls this empties the page itself.
export function signedOut() {
  forget();
  tabs()?.postMessage(SIGNED_OUT);
}

// Signs out this browser: asks the server to end its cookie, clears all local drafts and reloads to the sign-in screen.
export async function signOut() {
  try {
    await request("/api/logout", {});
  } catch (error) {
    // Without a cookie this device is signed out already.
    if (error.status !== 401) throw error;
  }
  // No draft is offered for recovery, because the next person at this computer would read it.
  const { element, upcalls } = await import("./legacy-dom.js");
  upcalls("endSession").endSession();
  element("settings-dialog")?.close();
  clearDrafts(browserStorage());
  try {
    // A room message that was not confirmed waits here, with its text, for a reload of the tab.
    sessionStorage.clear();
  } catch {
    // Storage can be turned off. It then holds nothing.
  }
  // Room drafts, images and requests on their way live in other modules. A reload drops them all, and the page then
  // starts at its sign-in screen. The address loses the name of the open chat first.
  window.history.replaceState(null, "", window.location.pathname);
  window.location.reload();
}

// A link was used, so another person can be here now. The other tabs ask the server, and stay as they are for the same one.
export function signedIn() {
  forgetPairOrder();
  tabs()?.postMessage(LOOK);
}

// Set by `watchMe`: closes the stream and takes the conversation off the page.
let clearPage = () => {};

function end() {
  if (ended) return;
  ended = true;
  // Ends the open requests. It stands before the reload, because it would stop that too.
  window.stop();
  try {
    clearPage();
  } finally {
    forget();
    // The address has the name of the open chat.
    window.history.replaceState(null, "", window.location.pathname);
    // Room drafts, pictures and mail live in many modules. Only loading again is sure to drop them all.
    window.location.reload();
  }
}

// After an act of this page that changes what `me` lists: ask again and show the answer. For another person, or a session
// that ended, the page empties as for every other question.
export const refreshMe = () => check(true);

async function check(fresh = false) {
  if (ended) return;
  // The sign-in screen can show drafts for recovery after a refused request. A second refusal says nothing new and must
  // not take them, nor end a sign-in with the passkey that is under way there. This is read before the question: a refusal
  // that another request gets meanwhile does not count.
  // An empty list alone does not say so: a person who is signed in can have no chat.
  const keepsDrafts = getState().sessions?.length === 0
    && (document.getElementById("draft-recovery")?.hidden === false || document.querySelector(".sign-in.passkey") !== null);
  let gone = false;
  turns += 1;
  const turn = turns;
  try {
    const answer = await askMe();
    // An old answer still says who is there: only its lists are left out.
    gone = answer !== null && identityOf(answer) !== known;
    if (fresh && answer && !gone && !ended) show(answer, turn);
  } catch (error) {
    // Any other failure says nothing about the person.
    gone = error.status === 401 && !keepsDrafts;
  }
  if (!gone || ended) return;
  tabs()?.postMessage(LOOK);
  end();
}

// Called once, after `loadMe` let the page start.
export function watchMe(clear) {
  clearPage = clear;
  window.addEventListener("focus", () => void check());
  setInterval(() => { if (currentView(getState()) === "mail") void check(); }, MAIL_CHECK_MS);
  tabs()?.addEventListener("message", ({ data }) => {
    // A sign-out needs no question, and is not passed on: each tab hears it from the first one.
    if (data === SIGNED_OUT) end();
    else if (data === LOOK) void check();
  });
}
