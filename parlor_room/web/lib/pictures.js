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
export function PictureCanvas({ file, side, label, place = false, onSize, onError }) {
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
      if (current) onError?.();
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

const center = { x: 0, y: 0 };
const centered = { ...center, scale: 1 };
const clamp = (value, low, high) => Math.max(low, Math.min(high, value));

function placePicture({ scale, x, y }, { width, height, viewWidth, viewHeight }) {
  const limitX = Math.max(0, (width * scale - viewWidth) / 2);
  const limitY = Math.max(0, (height * scale - viewHeight) / 2);
  return { scale, x: clamp(x, -limitX, limitX), y: clamp(y, -limitY, limitY) };
}

// The point under the old midpoint stays under the new midpoint, unless an edge stops it.
function zoomPicture(pose, geometry, requested, from, to = from) {
  const scale = clamp(requested, 1, geometry.maxScale);
  const ratio = scale / pose.scale;
  return placePicture({
    scale,
    x: to.x + (pose.x - from.x) * ratio,
    y: to.y + (pose.y - from.y) * ratio,
  }, geometry);
}

function pair(points) {
  const [a, b] = points.values();
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, distance: Math.hypot(a.x - b.x, a.y - b.y) };
}

function pictureControls(view, stage) {
  const points = new Map();
  let pose = centered;
  let tap = null;
  let press = null;
  const picture = () => stage.querySelector("img, canvas:not([hidden])");
  const point = event => ({ x: event.clientX - stage.clientWidth / 2, y: event.clientY - stage.clientHeight / 2 });

  function update(node, change) {
    if (!node) return;
    const box = node.getBoundingClientRect();
    const width = box.width / pose.scale;
    const height = box.height / pose.scale;
    if (!width || !height) return;
    const geometry = { width, height, viewWidth: stage.clientWidth, viewHeight: stage.clientHeight,
      maxScale: Math.max(4, (node.naturalWidth || node.width) / width, (node.naturalHeight || node.height) / height) };
    pose = change(geometry);
    node.style.transform = `translate(${pose.x}px, ${pose.y}px) scale(${pose.scale})`;
  }

  const zoom = (scale, from, to) => update(picture(), geometry => zoomPicture(pose, geometry, scale, from, to));
  const move = (x, y) => update(picture(), geometry => placePicture({ scale: pose.scale, x: pose.x + x, y: pose.y + y }, geometry));
  const toggle = at => zoom(pose.scale === 1 ? 2.5 : 1, at);

  const controls = {
    pointerdown(event) {
      if (event.button !== 0 || points.size === 2) return;
      const at = point(event);
      if (!points.size) {
        press = { at, ground: event.target === stage, moved: false, type: event.pointerType };
      } else {
        press.moved = true;
        tap = null;
      }
      points.set(event.pointerId, at);
      // Synthetic pointers have no active browser pointer to capture.
      try { stage.setPointerCapture(event.pointerId); } catch (error) {
        if (error.name !== "NotFoundError") throw error;
      }
    },
    pointermove(event) {
      if (!points.has(event.pointerId)) return;
      const previous = points.get(event.pointerId);
      const before = points.size === 2 ? pair(points) : null;
      const at = point(event);
      points.set(event.pointerId, at);
      if (Math.hypot(at.x - press.at.x, at.y - press.at.y) > 8) {
        press.moved = true;
        tap = null;
      }
      if (before) {
        const after = pair(points);
        zoom(pose.scale * (before.distance ? after.distance / before.distance : 1), before, after);
      } else if (!press.ground || press.moved) {
        move(at.x - previous.x, at.y - previous.y);
      }
    },
    pointerup(event) {
      if (!points.delete(event.pointerId) || points.size) return;
      const at = point(event);
      const hit = document.elementFromPoint(event.clientX, event.clientY);
      if (Math.hypot(at.x - press.at.x, at.y - press.at.y) > 8) press.moved = true;
      if (press.moved || press.ground || hit !== picture() || event.pointerType === "mouse") return;
      if (tap && event.timeStamp - tap.time < 320 && Math.hypot(at.x - tap.x, at.y - tap.y) < 24) {
        toggle(at);
        tap = null;
      } else {
        tap = { ...at, time: event.timeStamp };
      }
    },
    pointercancel(event) {
      if (points.delete(event.pointerId)) press.moved = true;
      tap = null;
    },
    // Not at pointerup: the click of a touch comes later, and would reach the page under a view that is gone.
    click(event) {
      if (press?.ground && !press.moved && document.elementFromPoint(event.clientX, event.clientY) === stage) view.close();
    },
    dblclick(event) {
      if (press?.type === "mouse" && document.elementFromPoint(event.clientX, event.clientY) === picture()) toggle(point(event));
    },
    wheel(event) {
      event.preventDefault();
      const units = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? stage.clientHeight : 1;
      zoom(pose.scale * Math.exp(-event.deltaY * units / 400), point(event));
    },
    // The focus stays on the close button. Outside the dialog, the keys below would not reach it.
    mousedown(event) {
      event.preventDefault();
    },
    keydown(event) {
      // These belong to the browser: the zoom of the page, and Alt with an arrow to go back.
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      switch (event.key) {
        case "+": zoom(pose.scale * 1.25, center); break;
        case "-": zoom(pose.scale / 1.25, center); break;
        case "0": zoom(1, center); break;
        case "ArrowLeft": move(48, 0); break;
        case "ArrowRight": move(-48, 0); break;
        case "ArrowUp": move(0, 48); break;
        case "ArrowDown": move(0, -48); break;
        default: return;
      }
      event.preventDefault();
    },
  };

  for (const [type, handler] of Object.entries(controls)) {
    (type === "keydown" ? view : stage).addEventListener(type, handler, { passive: false });
  }
  const resize = new ResizeObserver(() => update(picture(), geometry => zoomPicture(pose, geometry, pose.scale, center)));
  resize.observe(stage);
  return () => {
    resize.disconnect();
    for (const [type, handler] of Object.entries(controls)) {
      (type === "keydown" ? view : stage).removeEventListener(type, handler);
    }
  };
}

// The picture comes from `src`, or from `file` while only this page has it.
function LargePicture({ src, file, alt, missing, onClose }) {
  const dialog = useRef(null);
  const stage = useRef(null);
  const [failed, setFailed] = useState(false);
  const fail = () => setFailed(true);
  useLayoutEffect(() => {
    dialog.current.showModal();
    return pictureControls(dialog.current, stage.current);
  }, []);
  return html`
    <dialog class="image-view" ref=${dialog} aria-label=${alt} onClose=${onClose}>
      <div class="image-stage" ref=${stage}>
        ${failed ? html`<p>${missing}</p>`
          : file ? html`<${PictureCanvas} file=${file} side=${Infinity} label=${alt} onError=${fail} />`
          : html`<img src=${src} alt=${alt} draggable="false" onError=${fail} />`}
      </div>
      <button type="button" class="image-close" title="Close" aria-label="Close"
        onClick=${() => dialog.current.close()}><span class="close-cross" aria-hidden="true"></span></button>
    </dialog>
  `;
}

let endShown = null;

// Opens the large view outside the conversation, whose rows can be built again at any time. The close button, Escape and the
// back key close it, and `opener` gets the focus. It goes with the chat it belongs to, so also when the sign-in ends.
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
