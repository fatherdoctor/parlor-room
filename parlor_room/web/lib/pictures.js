// What a room and a chat with one agent both need for a picture: the choice of files, paste and drop, the drawing on a
// canvas, the large view and the upload. Which files they take, how many, and their words are their own.
import { getState, subscribe } from "../core/store.js";
import { html, render, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

// --- The choice of files ---

// Kept here: a browser may drop an input that nothing holds while its picker is open.
let picker = null;

// `take(files)` gets what the person chose, and `done()` runs after it.
export function pickPictures({ accept, multiple = false, take, done }) {
  picker = document.createElement("input");
  picker.type = "file";
  picker.accept = accept;
  picker.multiple = multiple;
  picker.addEventListener("change", ({ target }) => {
    if (target.files.length) take([...target.files]);
    done?.();
  });
  picker.click();
}

// A picture that is pasted into `box` or dropped onto it. While `wants()` is false the box leaves both alone. The answer
// ends it.
export function followPictures(box, { take, wants = () => true }) {
  const took = (event, files) => {
    event.preventDefault();
    take(files);
  };
  const paste = event => {
    const files = [...event.clipboardData?.files ?? []];
    // Some programs put a picture of the copied text beside the text. The text is meant then.
    if (files.length && wants() && !event.clipboardData.getData("text/plain")) took(event, files);
  };
  const over = event => {
    if (wants() && event.dataTransfer?.types.includes("Files")) event.preventDefault();
  };
  const drop = event => {
    const files = [...event.dataTransfer?.files ?? []];
    if (files.length && wants()) took(event, files);
  };
  box.addEventListener("paste", paste);
  box.addEventListener("dragover", over);
  box.addEventListener("drop", drop);
  return () => {
    box.removeEventListener("paste", paste);
    box.removeEventListener("dragover", over);
    box.removeEventListener("drop", drop);
  };
}

export const newPictureId = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");

// --- Drawing ---

// Turned as the photo says. An older browser does not know the option and throws a TypeError for it.
const openPicture = file => createImageBitmap(file, { imageOrientation: "from-image" }).catch(() => createImageBitmap(file));

function fitted({ width, height }, side) {
  const scale = Math.min(1, side / Math.max(width, height));
  return [Math.max(1, Math.round(width * scale)), Math.max(1, Math.round(height * scale))];
}

function paint(node, source, width, height) {
  node.width = width;
  node.height = height;
  const pen = node.getContext("2d");
  pen.imageSmoothingQuality = "high";
  pen.drawImage(source, 0, 0, width, height);
  return pen;
}

// The last drawing of a file, so that a row that is built again has its picture at once. It goes with the file.
const drawings = new WeakMap();
const KEPT_SIDE = 1000;

// A canvas and not an <img>: the page's security header allows no blob: and no data: address. `onSize` gets the size of the
// file, or null before it is known. The canvas is hidden until it is drawn, unless it has a `place` of its own.
export function PictureCanvas({ file, side, label, place = false, onSize }) {
  const canvas = useRef(null);
  const [drawn, setDrawn] = useState(false);
  useLayoutEffect(() => {
    let current = true;
    const show = (source, size) => {
      paint(canvas.current, source, ...fitted(size, side));
      setDrawn(true);
      onSize?.(size);
    };
    const kept = drawings.get(file);
    if (kept?.side === side) {
      show(kept.node, kept.size);
      return undefined;
    }
    setDrawn(false);
    onSize?.(null);
    openPicture(file).then(bitmap => {
      const size = { width: bitmap.width, height: bitmap.height };
      if (current) {
        show(bitmap, size);
        if (side <= KEPT_SIDE) {
          const node = document.createElement("canvas");
          paint(node, canvas.current, canvas.current.width, canvas.current.height);
          drawings.set(file, { side, size, node });
        }
      }
      bitmap.close();
    }).catch(() => {
      // The browser cannot draw it. The words beside it stay, and the server decides about the file.
    });
    return () => { current = false; };
  }, [file, side]);
  return html`<canvas ref=${canvas} role="img" aria-label=${label} hidden=${!drawn && !place}></canvas>`;
}

const written = (canvas, type, quality) => new Promise((resolve, reject) => {
  canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error("The picture cannot be written")), type, quality);
});

// A new file of the picture, at most `side` pixels a side and `limit` bytes: { file, width, height }. The canvas keeps only the
// pixels, so the place, the camera and the other pictures of a GIF are gone. It fails for a file that the browser cannot open.
export async function madeSmall(file, side = 2000, limit = 1024 * 1024) {
  const bitmap = await openPicture(file);
  try {
    for (let largest = Math.min(side, Math.max(bitmap.width, bitmap.height)), first = true; ; largest *= 0.75, first = false) {
      const [width, height] = fitted(bitmap, largest);
      const canvas = document.createElement("canvas");
      const pen = paint(canvas, bitmap, width, height);
      if (first) {
        const png = await written(canvas, "image/png");
        if (png.size <= limit) return { file: png, width, height };
      }
      // A JPEG has no clear parts: without a ground they would turn black.
      pen.globalCompositeOperation = "destination-over";
      pen.fillStyle = "white";
      pen.fillRect(0, 0, width, height);
      for (const quality of [0.85, 0.7]) {
        const jpeg = await written(canvas, "image/jpeg", quality);
        if (jpeg.size <= limit) return { file: jpeg, width, height };
      }
    }
  } finally {
    bitmap.close();
  }
}

// --- The large view ---

// The sums of the zoom, without the page. A place is { scale, x, y }: how many times the whole picture, and how far its middle
// is from the middle of the window. Every point here counts from the middle of the window too.
export const WHOLE = { scale: 1, x: 0, y: 0 };

// The size of the whole picture in a window, never over its natural size, and `most`: the largest scale.
export function wholeSize(picture, space) {
  const part = Math.min(1, space.width / picture.width, space.height / picture.height);
  return { width: picture.width * part, height: picture.height * part, most: Math.max(4, 1 / part) };
}

const between = (least, value, most) => Math.min(most, Math.max(least, value));

// The nearest place that is allowed. A side that is smaller than the window stays in the middle.
export function allowedPlace({ scale, x, y }, whole, space) {
  const size = between(1, scale, whole.most);
  const reach = side => Math.max(0, (whole[side] * size - space[side]) / 2);
  return { scale: size, x: between(-reach("width"), x, reach("width")), y: between(-reach("height"), y, reach("height")) };
}

// One or two fingers as one grip: the point between them, and how far they are from each other.
export const gripOf = ([one, two = one]) =>
  ({ x: (one.x + two.x) / 2, y: (one.y + two.y) / 2, spread: Math.max(1, Math.hypot(one.x - two.x, one.y - two.y)) });

// The place after a grip went from `start` to `now`: what was under it at the start is under it still.
export function movedPlace(from, start, now, whole, space) {
  const scale = between(1, from.scale * now.spread / start.spread, whole.most);
  const grown = scale / from.scale;
  return allowedPlace({ scale, x: now.x - (start.x - from.x) * grown, y: now.y - (start.y - from.y) * grown }, whole, space);
}

export const isOnPicture = (point, { scale, x, y }, whole) =>
  Math.abs(point.x - x) <= whole.width * scale / 2 && Math.abs(point.y - y) <= whole.height * scale / 2;

const DOUBLE_TAP = { scale: 2.5, ms: 350, distance: 30 };
// A finger that goes further than this is no tap.
const TAP_DISTANCE = 10;
const KEY_ZOOM = 1.25;
// A zoom by 0 ends at the smallest size.
const ZOOM_KEYS = { "+": KEY_ZOOM, "=": KEY_ZOOM, "-": 1 / KEY_ZOOM, 0: 0 };
const KEY_STEP = 60;
const MOVE_KEYS = { ArrowLeft: [KEY_STEP, 0], ArrowRight: [-KEY_STEP, 0], ArrowUp: [0, KEY_STEP], ArrowDown: [0, -KEY_STEP] };

const apart = (one, two) => Math.hypot(one.x - two.x, one.y - two.y);

// The picture comes from `src`, or from `file` while only this page has it. `missing` is what the view says when it does not load.
export function LargePicture({ src, file, alt, width, height, missing, onClose }) {
  const dialog = useRef(null);
  const ground = useRef(null);
  const place = useRef(WHOLE);
  // The fingers on the glass; the place and the grip at the last change of their number; the tap that this can still be; the
  // tap before it; and whether the last tap was beside the picture.
  const hand = useRef({ points: new Map(), from: WHOLE, start: null, tap: null, before: null, beside: false }).current;
  const [failed, setFailed] = useState(false);
  const [, redraw] = useState(null);
  const [space, setSpace] = useState({ width: 0, height: 0 });
  // The stored size until the picture is there. That of a turned photo can be the size before the turn.
  const [natural, setNatural] = useState({ width: width || 1, height: height || 1 });
  useLayoutEffect(() => {
    dialog.current.showModal();
    const measure = () => setSpace({ width: ground.current.clientWidth, height: ground.current.clientHeight });
    measure();
    const observer = new ResizeObserver(() => ground.current && measure());
    observer.observe(ground.current);
    return () => observer.disconnect();
  }, []);

  const whole = wholeSize(natural, space);
  // Another window or another size of the picture can have other limits.
  place.current = allowedPlace(place.current, whole, space);
  const { scale, x, y } = place.current;

  const pointOf = event => ({ x: event.clientX - space.width / 2, y: event.clientY - space.height / 2 });
  const hold = () => {
    hand.from = place.current;
    hand.start = hand.points.size ? gripOf([...hand.points.values()]) : null;
  };
  const show = next => {
    place.current = next;
    redraw({});
  };
  const zoom = (point, times) => {
    show(movedPlace(place.current, { ...point, spread: 1 }, { ...point, spread: times }, whole, space));
    hold();
  };

  function down(event) {
    if (event.button !== 0) return;
    // A mouse keeps its hold outside the window too.
    ground.current.setPointerCapture(event.pointerId);
    const point = pointOf(event);
    hand.tap = hand.points.size ? null : point;
    hand.beside = false;
    hand.points.set(event.pointerId, point);
    hold();
  }
  function move(event) {
    if (!hand.points.has(event.pointerId)) return;
    // The end of a press can be missing, for example after the menu of the browser.
    if (!event.buttons) {
      up(event);
      return;
    }
    const point = pointOf(event);
    hand.points.set(event.pointerId, point);
    if (hand.tap && apart(hand.tap, point) > TAP_DISTANCE) hand.tap = null;
    show(movedPlace(hand.from, hand.start, gripOf([...hand.points.values()]), whole, space));
  }
  function up(event) {
    if (!hand.points.delete(event.pointerId)) return;
    hold();
    if (hand.points.size) return;
    const { tap, before } = hand;
    hand.tap = hand.before = null;
    if (!tap || event.type !== "pointerup") return;
    hand.beside = failed || !isOnPicture(tap, place.current, whole);
    if (hand.beside) return;
    if (before && event.timeStamp - before.at < DOUBLE_TAP.ms && apart(before, tap) < DOUBLE_TAP.distance) {
      zoom(tap, place.current.scale > 1.01 ? 0 : DOUBLE_TAP.scale);
    } else {
      hand.before = { ...tap, at: event.timeStamp };
    }
  }
  // Closed at the click and not before it: the click would else reach the page under the view.
  function click() {
    if (hand.beside) dialog.current.close();
    hand.beside = false;
  }
  function wheel(event) {
    event.preventDefault();
    const pixels = event.deltaY * [1, 16, space.height][event.deltaMode];
    // Two fingers on a touchpad come as a wheel with Ctrl, in small steps.
    zoom(pointOf(event), Math.exp(-pixels * (event.ctrlKey ? .01 : .002)));
  }
  function press(event) {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const times = ZOOM_KEYS[event.key];
    const step = MOVE_KEYS[event.key];
    if (times === undefined && !step) return;
    event.preventDefault();
    if (step) {
      const { x: left, y: top } = place.current;
      show(allowedPlace({ ...place.current, x: left + step[0], y: top + step[1] }, whole, space));
      hold();
    } else {
      zoom({ x: 0, y: 0 }, times);
    }
  }

  // The button is first, so it has the focus at the start. The ground can take it too: a press there must not take the keys away.
  return html`
    <dialog class="image-view" ref=${dialog} aria-label=${alt} onClose=${onClose} onKeyDown=${press}>
      <button type="button" class="icon-button image-close" title="Close" aria-label="Close"
        onClick=${() => dialog.current.close()}><span class="close-cross" aria-hidden="true"></span></button>
      <div class="image-scroll" ref=${ground} role="region" aria-label="Zoom and move" tabindex="0" onPointerDown=${down}
        onPointerMove=${move} onPointerUp=${up} onPointerCancel=${up} onClick=${click} onWheel=${wheel}
        onDragStart=${event => event.preventDefault()}>
        ${failed && missing ? html`<p>${missing}</p>` : html`
          <div class="image-whole" style=${{ width: `${whole.width}px`, height: `${whole.height}px`,
            transform: `translate(${x}px, ${y}px) scale(${scale})` }}>
            ${file ? html`<${PictureCanvas} file=${file} side=${Infinity} label=${alt} place onSize=${size => size && setNatural(size)} />`
              : html`<img src=${src} alt=${alt} onError=${() => setFailed(true)} onLoad=${({ currentTarget: image }) =>
                setNatural({ width: image.naturalWidth || natural.width, height: image.naturalHeight || natural.height })} />`}
          </div>`}
      </div>
    </dialog>
  `;
}

let endShown = null;

// Opens the large view outside the conversation, whose rows can be built again at any time. The close button, Escape, the
// back key and a tap beside the picture close it, and `opener` gets the focus. It goes with the chat it belongs to, so also when
// the sign-in ends.
export function showLarge({ opener, ...picture }) {
  endShown?.();
  const host = document.createElement("div");
  document.body.append(host);
  const chat = getState().activeId;
  const step = newPictureId();
  let stop = null;
  const end = () => {
    if (endShown !== end) return;
    endShown = null;
    stop?.();
    window.removeEventListener("popstate", close);
    render(null, host);
    host.remove();
  };
  const close = () => {
    if (endShown !== end) return;
    end();
    // The back key has left this step already.
    if (window.history.state?.largePicture === step) window.history.back();
    if (opener.isConnected) opener.focus({ preventScroll: true });
  };
  endShown = end;
  // The same address: going back changes no chat.
  window.history.pushState({ largePicture: step }, "");
  window.addEventListener("popstate", close);
  stop = subscribe(state => { if (state.activeId !== chat) end(); });
  render(html`<${LargePicture} ...${picture} onClose=${close} />`, host);
}

// --- The words for a file of a chat ---
// Here because the box and the bubble both say them, and both need this module already.

// The kinds whose content the page shows as text (parlor_room/files.py).
export const isTextKind = kind => ["txt", "md", "csv"].includes(kind);

function fileSize(bytes) {
  if (bytes < 1024) return `${bytes} ${bytes === 1 ? "byte" : "bytes"}`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${Math.round(bytes / 1024 / 102.4) / 10} MB`;
}

// "14 KB, 120 lines" for a text, "PDF, 2 MB" for another kind. The lines are there only when the whole text was read.
export function fileFacts({ kind, size, lines }) {
  if (!isTextKind(kind)) return `${String(kind).toUpperCase()}, ${fileSize(size)}`;
  return Number.isSafeInteger(lines) ? `${fileSize(size)}, ${lines} ${lines === 1 ? "line" : "lines"}` : fileSize(size);
}

// --- The upload ---

// The server ends the read of a body after 60 seconds.
const UPLOAD_TIMEOUT_MS = 65000;

// The one request of the page beside core/api.js: `request` there sends JSON only, and this one sends a file. The answer is the
// record of the server. A refusal throws the same error as there, with `upload` set. `type` is the one the route takes.
export async function postPicture(path, file, type = file.type) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), UPLOAD_TIMEOUT_MS);
  try {
    const response = await fetch(path, {
      method: "POST", cache: "no-store", credentials: "same-origin", headers: { "Content-Type": type }, body: file,
      signal: abort.signal,
    });
    if (response.ok) return await response.json();
    const answer = await response.json().catch(() => null);
    throw Object.assign(new Error("The upload was not stored"),
      { status: response.status, error: answer?.error, retry_after: answer?.retry_after, upload: true });
  } finally {
    clearTimeout(timer);
  }
}
