// The image of a message and of a draft (room design, sections 3.4, 6.5 and 9.3). Nothing is drawn or sent yet.

// The entries for the menu button below the text. menu.js says what an entry holds.
export const entries = [];

// MessageImage({ item, image, roomId, senderName }), under the text of a message that the `images` key names. `image`
// is its record, or { removed: true }. It draws `figure.image`.
export function MessageImage() {
  return null;
}

// DraftImage({ context }), above the text field: the chosen image with Remove, its size and the reason of a refusal.
// `context` is the one of menu.js. A changed or removed image calls `context.changed()`.
export function DraftImage() {
  return null;
}

// Called before each try of a send, with { roomId, clientMsgId }. The answer is the `image_id` to send, or null with no
// image. A refused upload throws the error of core/api.js: the draft stays.
export async function uploadDraftImage() {
  return null;
}

// Called with the room's ID when the room has the message.
export function clearDraftImage() {}
