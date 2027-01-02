// The messages of the person on their way to a room (room design, section 6.5): each stands in the feed at once, and leaves
// this list when the stream shows it. `state` is
//   waiting      it goes out after the ones before it
//   sending      its request runs
//   stored       the room has it
//   unconfirmed  no answer after all tries
//   refused      the room did not take it
//   limited      this device sent too many; a press works again after `until`
// A message keeps its `client_msg_id` for ever, so no repeat, by the page or by hand, can store it twice.
import { forgetDraft, restoreDraft, writeDraft } from "../composer/box.js";
import { answered, request } from "../core/api.js";
import { getState } from "../core/store.js";
import { browserSession } from "../lib/device-prefs.js";
import { openNotSentMenu } from "../messages/not-sent.js";
import { imageRefusal, putBackImage, takeDraftImage, uploadImage } from "./image.js";
import { roomUi, setRoomUi } from "./state.js";

const SEND_TIMEOUT_MS = 10000;
// The waits before the second, third and fourth try of a message that got no answer.
const REPEAT_WAITS_MS = [1000, 2000, 4000];
const REFUSED = "The room did not take the message.";
const UNCONFIRMED = "Look before you send it again.";
const IMAGE_LOST = "The picture is lost.";
const IMAGE_LOST_UNCONFIRMED = "The picture is no longer on this page. Look at the room before you post it again.";
const failedTitle = post => post.state === "unconfirmed" ? "Not sure it arrived" : "Not sent";
// Whether the box of this room holds a photo of its own; a note alone is no photo.
const hasDraftImage = roomId => Boolean(getState()["ui.room-feed-image"]?.[roomId]?.file);

// The table of `clean_body` in room/cli.py: a space-like character becomes a space, and the other characters that the
// room refuses go. People paste both kinds without seeing them.
export function cleanText(text) {
  return text.replace(/[\p{Zs}\p{Zl}\p{Zp}]/gu, " ").replace(/[^\P{C}\n\t]/gu, "");
}

const newMessageId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
const wait = ms => new Promise(resolve => { setTimeout(resolve, ms); });

// --- The list ---

export const postsOf = (roomId, state = getState()) => roomUi(state).posts[roomId] ?? NONE;
const NONE = Object.freeze([]);
// The messages that this page sent and the stream shows. Their mark is filled.
const own = new Set();
export const isOwn = item => own.has(item.client_msg_id);

const postKey = roomId => `parlor-room:room-post:${roomId}`;

// The list outlives a reload of its tab: else a text could be lost, or go out again under another ID.
function setPosts(roomId, posts) {
  setRoomUi("posts", roomId, posts.length ? posts : undefined);
  try {
    if (!posts.length) browserSession()?.removeItem(postKey(roomId));
    else {
      // A message that waits for another try after one with no answer may be in the room already.
      browserSession()?.setItem(postKey(roomId), JSON.stringify(posts.map(({ id, text, at, state, image, imageLost, unsure }) =>
        ({ id, text, at, state: state === "waiting" && unsure ? "unconfirmed" : state, image: Boolean(image || imageLost) }))));
    }
  } catch {
    // Storage can be turned off. The messages then live as long as the page.
  }
}

const change = (roomId, id, values) => setPosts(roomId, postsOf(roomId).map(post => post.id === id ? { ...post, ...values } : post));

export function restorePosts(roomId) {
  if (postsOf(roomId).length) return;
  let saved = null;
  try {
    saved = JSON.parse(browserSession()?.getItem(postKey(roomId)) ?? "null");
  } catch {
    // As above.
  }
  // An older page kept one message, with its text in `draft`.
  if (saved && !Array.isArray(saved)) saved = [{ ...saved, text: saved.draft }];
  const posts = (saved ?? []).filter(item => typeof item?.text === "string" && /^[0-9a-f]{32}$/.test(item.id)).map(item => {
    // A message that waited behind another one never left.
    const state = item.state === "stored" ? "stored" : ["waiting", "refused", "limited"].includes(item.state) ? "refused" : "unconfirmed";
    const imageLost = Boolean(item.image);
    const line = state === "stored" ? "" : state === "refused" ? (imageLost ? IMAGE_LOST : REFUSED)
      : imageLost ? IMAGE_LOST_UNCONFIRMED : UNCONFIRMED;
    return { id: item.id, text: item.text, at: Number.isSafeInteger(item.at) ? item.at : 0, image: null, imageLost, state,
      until: null, line };
  });
  if (posts.length) setPosts(roomId, posts);
}

// A room that was deleted: its text that was not sent goes with it. The answer is true when there was some.
export function forgetPosts(roomId) {
  restoreDraft(roomId);
  const unsent = Boolean((getState().drafts[roomId] ?? "").trim()) || postsOf(roomId).some(post => post.state !== "stored");
  const image = takeDraftImage(roomId);
  setPosts(roomId, []);
  forgetDraft(roomId);
  return unsent || image !== null;
}

// --- On the way ---

// What a failed try means: { state, line, until }. Only `unconfirmed` is tried again by itself.
function outcomeOf(error) {
  if (error.status === 429) {
    const seconds = Math.ceil(Number.isFinite(error.retry_after) && error.retry_after > 0 ? error.retry_after : 10);
    return { state: "limited", until: Date.now() + seconds * 1000,
      line: `Too many messages. Try again after ${seconds} ${seconds === 1 ? "second" : "seconds"}.` };
  }
  if (error.status === undefined || (error.status >= 500 && error.error !== "policy_unavailable")) {
    return { state: "unconfirmed", line: UNCONFIRMED };
  }
  const reason = {
    outside_active_window: "The room is outside its active hours.",
    policy_unavailable: "The room cannot check its rules now.",
    invalid_message: "The room cannot store this text.",
    unknown_room: "This room is not open any more.",
    room_deleted: "This room was deleted.",
  }[error.error] ?? (error.status === 401 ? "This device has no access now." : REFUSED);
  return { state: "refused", line: reason };
}

export function sendPost(roomId, text) {
  setPosts(roomId, [...postsOf(roomId), { id: newMessageId(), text, at: Math.floor(Date.now() / 1000), image: takeDraftImage(roomId),
    state: "waiting", line: "", until: null }]);
  writeDraft(roomId, "");
  void run(roomId);
}

// The feed's receipt supplies the room and message IDs when its button is pressed.
export function sendPostAgain(roomId, id) {
  const field = document.getElementById(`message-${encodeURIComponent(roomId)}`);
  const opener = field?.closest(".room")?.querySelector(`[data-message-id="${CSS.escape(String(id))}"] .receipt .again`);
  const current = () => postsOf(roomId).find(item => item.id === id && item.line);
  const post = current();
  if (!opener || !post) return;
  const remove = () => setPosts(roomId, postsOf(roomId).filter(item => item.id !== id));
  openNotSentMenu(opener, post.line, [
    ...(post.imageLost ? [] : [{ words: "Send again", act() {
      const fresh = current();
      if (!fresh) return;
      if ((fresh.until ?? 0) > Date.now()) return fresh.line;
      change(roomId, id, { state: "waiting", line: "", until: null, unsure: fresh.state === "unconfirmed" });
      void run(roomId);
    } }]),
    { words: "Edit", act() {
      const fresh = current();
      if (!fresh) return;
      restoreDraft(roomId);
      // A text or a photo in the box is a draft of its own: it stays, and so does the message.
      if (getState().drafts[roomId] || hasDraftImage(roomId)) return "Send or clear your draft first.";
      // An empty box takes the caption and the photo of the message back together, before the row goes.
      writeDraft(roomId, fresh.text);
      if (fresh.image) putBackImage(roomId, fresh.image, "");
      remove();
    }, then: () => field.focus({ preventScroll: true }) },
    { words: "Remove", act: remove },
  ], failedTitle(post));
}

const running = new Set();

// One after the other, so that the messages keep their order.
async function run(roomId) {
  if (running.has(roomId)) return;
  running.add(roomId);
  try {
    for (let post; (post = postsOf(roomId).find(item => item.state === "waiting"));) await deliver(roomId, post);
  } finally {
    running.delete(roomId);
  }
}

async function deliver(roomId, { id, text, image: file }) {
  change(roomId, id, { state: "sending" });
  // The stream can be faster than the answer: then the message is not in the list any more.
  const waiting = () => postsOf(roomId).some(post => post.id === id);
  for (let attempt = 0; ; attempt++) {
    let failure = null;
    try {
      const image = file ? await uploadImage({ roomId, clientMsgId: id, file }) : null;
      const body = { room: roomId, text: cleanText(text).trimEnd(), client_msg_id: id };
      await answered(request("/api/room/send", image ? { ...body, image } : body), SEND_TIMEOUT_MS);
    } catch (error) {
      failure = error;
    }
    if (!waiting()) return;
    if (!failure) return change(roomId, id, { state: "stored" });
    const outcome = outcomeOf(failure);
    if (outcome.state !== "unconfirmed" || attempt === REPEAT_WAITS_MS.length) {
      // A picture that the room refuses goes back into the box with its text, so that the person can take another one.
      const reason = file && imageRefusal(failure);
      if (reason && !(getState().drafts[roomId] ?? "").trim() && putBackImage(roomId, file, reason)) {
        writeDraft(roomId, text);
        return setPosts(roomId, postsOf(roomId).filter(post => post.id !== id));
      }
      return change(roomId, id, { ...outcome, ...(reason ? { line: reason } : {}) });
    }
    await wait(REPEAT_WAITS_MS[attempt]);
    if (!waiting()) return;
  }
}

// Runs after every write of the store: a message on the stream takes the place of the one here with its `client_msg_id`.
export function followPosts(state) {
  for (const [roomId, posts] of Object.entries(roomUi(state).posts)) {
    const messages = state.rooms?.[roomId]?.messages;
    if (!Array.isArray(messages)) continue;
    const there = new Set(messages.map(item => item?.client_msg_id));
    const left = posts.filter(post => !there.has(post.id));
    if (left.length === posts.length) continue;
    for (const { id } of posts) if (there.has(id)) own.add(id);
    setPosts(roomId, left);
  }
}

// The mark and the line of a message in the feed, for messages/row.js.
export function markOf(item, post) {
  if (!post) return isOwn(item) ? { delivery: "delivered" } : null;
  const delivery = { stored: "delivered", unconfirmed: "unsure", refused: "unsent", limited: "unsent" }[post.state] ?? "sent";
  const line = post.line ? `${failedTitle(post)}.` : "";
  return { delivery, line, more: line ? "Check options" : undefined };
}
