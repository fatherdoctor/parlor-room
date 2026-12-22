// The image of a message and of a draft (room design, sections 3.4, 6.5 and 9.3).
import { createSlice, getState, useStore } from "../core/store.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

const TYPES = ["image/png", "image/jpeg", "image/webp"];
const MAX_BYTES = 10 * 1024 * 1024;
const IMAGE_ID = /^[0-9a-f]{32}$/;
// The server ends the read of a body after 60 seconds.
const UPLOAD_TIMEOUT_MS = 65000;
// The server deletes an upload that no message took in 60 minutes. A later try of the same draft uploads again.
const KEPT_MS = 30 * 60 * 1000;

const imagePath = query => `/api/room/image?${new URLSearchParams(query)}`;

// --- The image of a draft ---

// For each room ID: { file, note }. `file` is null when only the note about a refused file is shown. In the store and
// not in the view, so the image stays with the draft's text while another chat is open.
const slice = createSlice("ui.room-feed-image", {});
const draftImage = (roomId, state = getState()) => state["ui.room-feed-image"][roomId];

// `undefined` takes the value out.
function setDraftImage(roomId, value) {
  slice.update(images => {
    if (images[roomId] === value) return images;
    const { [roomId]: _, ...rest } = images;
    return value === undefined ? rest : { ...rest, [roomId]: value };
  });
}

// Nothing draws these two: the upload on its way, and the last one that the room answered, each by room ID.
const running = new Map();
const uploaded = new Map();

function forgetUpload(roomId) {
  running.get(roomId)?.abort();
  uploaded.delete(roomId);
}

const SIZE_WORDS = "An image can have at most 10 MiB.";
const TYPE_WORDS = "The room takes PNG, JPEG and WebP images only.";
const UNREADABLE_WORDS = "The room cannot use this image: it is damaged, it is animated or it has too many pixels.";
const FULL_WORDS = "The room has no space for another image.";
const REFUSALS = new Map([
  ["body_too_large", SIZE_WORDS], ["body_type", TYPE_WORDS], ["image_type", TYPE_WORDS],
  ["invalid_image", UNREADABLE_WORDS], ["image_store_full", FULL_WORDS],
  ["rate_limited", "The room takes no more images for now."],
  // A refusal of a proxy has no word, only its status.
  [413, SIZE_WORDS], [415, TYPE_WORDS], [422, UNREADABLE_WORDS],
]);

function chooseImage(context, files) {
  const { roomId } = context;
  const held = draftImage(roomId)?.file ?? null;
  const known = files.filter(file => TYPES.includes(file.type));
  const file = known.find(({ size }) => size <= MAX_BYTES);
  if (!file) {
    const reason = known.length ? SIZE_WORDS : TYPE_WORDS;
    return setDraftImage(roomId, { file: held, note: held ? `The other file was not added. ${reason}` : reason });
  }
  forgetUpload(roomId);
  const note = files.length > 1 ? "A message holds one image. Only this one was added."
    : held ? "This image replaced the one before." : "";
  setDraftImage(roomId, { file, note });
  context.changed();
}

// Kept here: a browser may drop an input that nothing holds while its picker is open.
let picker = null;

function openPicker(context) {
  picker = document.createElement("input");
  picker.type = "file";
  picker.accept = TYPES.join(",");
  picker.addEventListener("change", ({ target }) => {
    if (target.files.length) chooseImage(context, [...target.files]);
    context.focus();
  });
  picker.click();
}

// The entries for the menu button below the text. menu.js says what an entry holds.
export const entries = [{ id: "add-image", label: "Add image", order: 20, run: openPicker }];

const sizeWords = bytes => bytes < 1024 * 1024 ? `${Math.ceil(bytes / 1024)} KiB` : `${(bytes / 1024 / 1024).toFixed(1)} MiB`;

// Twice the size on the page, for a screen with small pixels.
const PREVIEW_SIDE = 160;

// A canvas and not an <img>: the page's security header allows no blob: and no data: address.
function Preview({ file }) {
  const canvas = useRef(null);
  const [size, setSize] = useState(null);
  useEffect(() => {
    let current = true;
    setSize(null);
    createImageBitmap(file).then(bitmap => {
      const { width, height } = bitmap;
      if (current) {
        const scale = Math.min(1, PREVIEW_SIDE / Math.max(width, height));
        const node = canvas.current;
        node.width = Math.max(1, Math.round(width * scale));
        node.height = Math.max(1, Math.round(height * scale));
        const pen = node.getContext("2d");
        pen.imageSmoothingQuality = "high";
        pen.drawImage(bitmap, 0, 0, node.width, node.height);
        setSize({ width, height });
      }
      bitmap.close();
    }).catch(() => {
      // The browser cannot draw it. The words stay, and the room decides about the file.
    });
    return () => { current = false; };
  }, [file]);
  return html`
    <canvas ref=${canvas} role="img" aria-label="Preview of the image" hidden=${!size}></canvas>
    <span class="draft-size">${size && `${size.width} × ${size.height}, `}${sizeWords(file.size)}</span>
  `;
}

// DraftImage({ context }), above the text field: the chosen image with Remove, its size and the reason of a refusal.
// `context` is the one of menu.js. A changed or removed image calls `context.changed()`.
export function DraftImage({ context }) {
  const { roomId } = context;
  const image = useStore(state => draftImage(roomId, state));
  const latest = useRef(context);
  latest.current = context;

  // A picture that is pasted into the box or dropped onto it.
  useEffect(() => {
    const box = latest.current.field()?.closest(".composer");
    if (!box) return undefined;
    const take = (event, files) => {
      event.preventDefault();
      chooseImage(latest.current, files);
      latest.current.focus();
    };
    const paste = event => {
      const files = [...event.clipboardData?.files ?? []];
      // Some programs put a picture of the copied text beside the text. The text is meant then.
      if (files.length && !event.clipboardData.getData("text/plain")) take(event, files);
    };
    const over = event => {
      if (event.dataTransfer?.types.includes("Files")) event.preventDefault();
    };
    const drop = event => {
      const files = [...event.dataTransfer?.files ?? []];
      if (files.length) take(event, files);
    };
    box.addEventListener("paste", paste);
    box.addEventListener("dragover", over);
    box.addEventListener("drop", drop);
    return () => {
      box.removeEventListener("paste", paste);
      box.removeEventListener("dragover", over);
      box.removeEventListener("drop", drop);
    };
  }, []);

  if (!image) return null;
  const { file, note } = image;

  function remove() {
    clearDraftImage(roomId);
    if (file) context.changed();
    context.focus();
  }

  return html`
    <div class="draft-image" role="group" aria-label="Image of the message">
      ${file && html`<${Preview} file=${file} />`}
      <button type="button" class="secondary" aria-label=${file ? "Remove the image" : "Close the note"}
        onClick=${remove}>${file ? "Remove" : "Close"}</button>
      ${note && html`<p class="draft-note" role="alert">${note}</p>`}
      ${file && !context.draft.trim() && html`<p class="draft-note">Write a message to send with the image.</p>`}
    </div>
  `;
}

// The one request of the page beside core/api.js: `request` there sends JSON only and gives no answer of a POST, and
// this one sends a file and needs the record. A refusal throws the same error.
async function postImage(path, file, signal) {
  const response = await fetch(path, {
    method: "POST", cache: "no-store", credentials: "same-origin", headers: { "Content-Type": file.type }, body: file,
    signal,
  });
  if (response.ok) {
    const record = await response.json();
    if (!IMAGE_ID.test(record?.image_id)) throw new Error("The upload has no usable answer");
    return record.image_id;
  }
  const answer = await response.json().catch(() => null);
  const error = new Error("The image was not stored");
  // index.js reads a 5xx as "no answer" and repeats the post. A full store is an answer, so it goes on as a refusal.
  error.status = response.status === 507 ? 409 : response.status;
  error.error = answer?.error ?? (response.status === 507 ? "image_store_full" : undefined);
  error.retry_after = answer?.retry_after;
  throw error;
}

// Called before each try of a send, with { roomId, clientMsgId }. The answer is the `image_id` to send, or null with no
// image. A refused upload throws the error of core/api.js: the draft stays.
export async function uploadDraftImage({ roomId, clientMsgId }) {
  const file = draftImage(roomId)?.file;
  if (!file) return null;
  const known = uploaded.get(roomId);
  if (known?.clientMsgId === clientMsgId && Date.now() - known.at < KEPT_MS) return known.imageId;

  running.get(roomId)?.abort();
  const stop = new AbortController();
  running.set(roomId, stop);
  const timer = setTimeout(() => stop.abort(), UPLOAD_TIMEOUT_MS);
  setDraftImage(roomId, { file, note: "" });
  try {
    const imageId = await postImage(imagePath({ room: roomId, client_msg_id: clientMsgId }), file, stop.signal);
    // The image was removed or changed while the answer was on its way. The draft is another message now, so this one
    // must not go out: the throw ends the send.
    if (stop.signal.aborted) throw new Error("The upload was stopped");
    uploaded.set(roomId, { clientMsgId, imageId, at: Date.now() });
    return imageId;
  } catch (error) {
    const reason = REFUSALS.get(error.error) ?? REFUSALS.get(error.status);
    if (reason && !stop.signal.aborted) setDraftImage(roomId, { file, note: reason });
    throw error;
  } finally {
    clearTimeout(timer);
    if (running.get(roomId) === stop) running.delete(roomId);
  }
}

// Called with the room's ID when the room has the message.
export function clearDraftImage(roomId) {
  forgetUpload(roomId);
  setDraftImage(roomId, undefined);
}

// --- The image of a message ---

function FullImage({ src, alt, image, onClose }) {
  const dialog = useRef(null);
  useLayoutEffect(() => { dialog.current.showModal(); }, []);
  // The part that scrolls can take the focus, so the arrow keys move a large image.
  return html`
    <dialog class="room-dialog image-view" ref=${dialog} aria-label=${alt} onClose=${onClose}>
      <div class="dialog-head">
        <h2>Image</h2>
        <button type="button" class="secondary" onClick=${() => dialog.current.close()}>Close</button>
      </div>
      <div class="image-scroll" role="region" aria-label="Full size" tabindex="0">
        <img src=${src} alt=${alt} width=${image.width} height=${image.height} />
      </div>
    </dialog>
  `;
}

const isSide = value => Number.isSafeInteger(value) && value > 0;

// MessageImage({ item, image, roomId, senderName }), under the text of a message that the `images` key names. `image`
// is its record, or { removed: true }. It draws `figure.image`.
export function MessageImage({ image, roomId, senderName }) {
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const figure = useRef(null);
  if (image.removed === true) return html`<figure class="image" data-removed="true"><p>Image removed</p></figure>`;
  if (!IMAGE_ID.test(image.image_id) || !isSide(image.width) || !isSide(image.height)) return null;

  const src = imagePath({ room: roomId, id: image.image_id });
  const alt = `Image from ${senderName}`;
  function close() {
    setOpen(false);
    figure.current?.closest(".room")?.querySelector(".composer textarea")?.focus();
  }

  // The stored size and the ratio give the image its place before it loads. `loading` stands before `src`: the browser
  // starts to load at the moment it gets the address.
  return html`
    <figure class="image" ref=${figure} data-failed=${failed ? "true" : undefined}
      style=${{ "--image-ratio": String(image.width / image.height) }}>
      <button type="button" class="image-open" aria-haspopup="dialog" title="Open at full size" onClick=${() => setOpen(true)}>
        <img key=${attempt} loading="lazy" decoding="async" width=${image.width} height=${image.height} alt=${alt}
          src=${src} onLoad=${() => setFailed(false)} onError=${() => setFailed(true)} />
      </button>
      ${failed && html`<figcaption>The image did not load.${" "}
        <button type="button" class="quiet" onClick=${() => {
          setFailed(false);
          setAttempt(attempt + 1);
        }}>Load again</button></figcaption>`}
      ${open && html`<${FullImage} src=${src} alt=${alt} image=${image} onClose=${close} />`}
    </figure>
  `;
}
