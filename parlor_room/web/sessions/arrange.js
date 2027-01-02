// One gesture at a time across the two copies of the chat list.
import { createSlice } from "../core/store.js";
import { useLayoutEffect, useRef } from "../vendor/preact-htm.js";

export const orderNotice = createSlice("ui.orderNotice", { text: "", failed: false });

export const roomGroup = entry => entry.kind === "room" && entry.form !== "direct";

export function orderRows(rows, order) {
  const places = new Map(order.map((id, index) => [id, index]));
  const place = row => places.get(row.id) ?? order.length;
  return [...rows].sort((a, b) => Number(roomGroup(a)) - Number(roomGroup(b)) || place(a) - place(b));
}

export function adjacentMove(entries, id, step) {
  const entry = entries.find(row => row.id === id);
  if (!entry) return undefined;
  const group = entries.filter(row => roomGroup(row) === roomGroup(entry));
  const next = group.indexOf(entry) + step;
  if (next < 0 || next >= group.length) return undefined;
  return group[next + (step > 0 ? 1 : 0)]?.id ?? null;
}

let gesture;
let waitForDrop;
export async function afterDrag() {
  while (waitForDrop) await waitForDrop;
}

function scrollBox(row) {
  for (let element = row.parentElement; element; element = element.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(element).overflowY)) return element;
  }
  return document.scrollingElement;
}

function lift(press) {
  const { row } = press;
  const list = row.parentElement;
  press.list = list;
  press.rows = [...list.children].filter(node => node.dataset.orderGroup === row.dataset.orderGroup);
  press.boxes = press.rows.map(node => node.getBoundingClientRect());
  press.from = press.rows.indexOf(row);
  press.to = press.from;
  press.scroller = scrollBox(row);
  press.scrollTop = press.scroller.scrollTop;
  waitForDrop = new Promise(resolve => { press.release = resolve; });
  list.dataset.arranging = "";
  row.dataset.lifted = "";
}

// The trophies of a row stand on a line of their own after it (trophies/shelf.js), and move with it.
function moveRow(row, transform) {
  row.style.transform = transform;
  const next = row.nextElementSibling;
  if (next?.classList.contains("shelf-line")) next.style.transform = transform;
}

function preview(press) {
  const { rows, boxes, from, row, scroller, y, startY } = press;
  const scroll = scroller.scrollTop - press.scrollTop;
  const shift = y - startY + scroll;
  const center = (boxes[from].top + boxes[from].bottom) / 2 + shift;
  const to = boxes.filter((box, index) => index !== from && center > (box.top + box.bottom) / 2).length;
  press.to = to;
  const positions = rows.map((_, index) => index);
  positions.splice(from, 1);
  positions.splice(to, 0, from);
  // Keep each row in the layout and move only its drawing. This leaves the rooms heading in place.
  const gap = boxes.length > 1 ? boxes[1].top - boxes[0].bottom : 0;
  let top = boxes[0].top;
  for (const index of positions) {
    if (index === from) {
      const offset = Math.max(boxes[0].top - boxes[from].top,
        Math.min(shift, boxes.at(-1).bottom - boxes[from].bottom));
      moveRow(row, `translateY(${offset}px)`);
    } else {
      moveRow(rows[index], `translateY(${top - boxes[index].top}px)`);
    }
    top += boxes[index].height + gap;
  }
  if (press.marker) delete press.marker.dataset.dropAt;
  press.marker = rows[to];
  if (to !== from) press.marker.dataset.dropAt = to < from ? "before" : "after";
}

function scrollAlong(press) {
  const box = press.scroller.getBoundingClientRect();
  const top = Math.max(0, box.top);
  const bottom = Math.min(innerHeight, box.bottom);
  const edge = Math.min(36, (bottom - top) / 4);
  const speed = press.y < top + edge ? -1 : press.y > bottom - edge ? 1 : 0;
  if (speed) press.scroller.scrollTop += speed * 6;
  preview(press);
  press.frame = requestAnimationFrame(() => scrollAlong(press));
}

// A drop can move the original button before the browser sends its click.
function suppressClick() {
  const listeners = new AbortController();
  const stop = () => listeners.abort();
  const options = { capture: true, signal: listeners.signal };
  // A canceled press can stay down until the user releases it or starts another press.
  window.addEventListener("pointerdown", stop, options);
  window.addEventListener("click", event => {
    if (!event.detail) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    stop();
  }, options);
}

function finish(press, accept) {
  if (gesture !== press) return;
  gesture = undefined;
  press.clear();
  clearTimeout(press.timer);
  cancelAnimationFrame(press.frame);
  press.listeners.abort();
  if (press.rows || press.cancelClick) suppressClick();
  if (!press.rows) return;
  delete press.list.dataset.arranging;
  delete press.row.dataset.lifted;
  for (const row of press.rows) {
    moveRow(row, "");
    delete row.dataset.dropAt;
  }
  waitForDrop = undefined;
  press.release();
  if (!accept) return;
  if (!press.moved && press.open) {
    press.row.focus({ preventScroll: true });
    press.open();
  } else if (press.to !== press.from) {
    const before = press.rows[press.to + (press.to > press.from ? 1 : 0)]?.dataset.session ?? null;
    press.move(before);
  }
}

export function useRowGesture(open, move) {
  const owned = useRef(null);
  useLayoutEffect(() => () => finish(owned.current, false), []);
  return {
    onPointerDown: event => {
      if (!move || !event.isPrimary || event.button !== 0 || gesture) return;
      const row = event.currentTarget;
      const pointer = event.pointerId;
      const touch = event.pointerType !== "mouse";
      const listeners = new AbortController();
      const press = { row, open, move, listeners, startX: event.clientX, startY: event.clientY,
        x: event.clientX, y: event.clientY, clear: () => { owned.current = null; } };
      gesture = owned.current = press;
      const listen = (type, handler, options) =>
        window.addEventListener(type, handler, { ...options, signal: listeners.signal });
      const start = () => {
        if (touch) {
          press.startX = press.x;
          press.startY = press.y;
        }
        lift(press);
        if (touch) listen("touchmove", next => {
          if (next.cancelable) next.preventDefault();
        }, { passive: false, capture: true });
      };
      if (touch) {
        press.timer = setTimeout(start, 500);
        listen("scroll", () => {
          if (!press.rows) finish(press, false);
        }, { capture: true, passive: true });
      }
      listen("pointermove", next => {
        if (next.pointerId !== pointer) return;
        press.x = next.clientX;
        press.y = next.clientY;
        const distance = Math.hypot(press.x - press.startX, press.y - press.startY);
        if (touch && !press.rows && distance > 10) {
          press.cancelClick = true;
          finish(press, false);
          return;
        }
        if (press.moved || (touch ? distance <= 10 || !press.rows : distance < 6)) return;
        if (!press.rows) start();
        press.moved = true;
        if (!touch) row.setPointerCapture(pointer);
        scrollAlong(press);
      });
      listen("pointerup", next => {
        if (next.pointerId !== pointer) return;
        if (press.moved) {
          press.y = next.clientY;
          preview(press);
        }
        finish(press, true);
      });
      for (const type of ["pointercancel", "lostpointercapture"]) {
        listen(type, next => {
          if (next.pointerId === pointer) finish(press, false);
        }, { capture: true });
      }
      listen("pointerdown", next => {
        if (next.pointerId !== pointer && next.pointerType !== "mouse") {
          press.cancelClick = true;
          finish(press, false);
        }
      }, { capture: true });
      listen("blur", () => finish(press, false));
      listen("keydown", next => {
        if (next.key !== "Escape") return;
        next.preventDefault();
        next.stopPropagation();
        press.cancelClick = true;
        finish(press, false);
      }, { capture: true });
    },
    onContextMenu: event => {
      if (!move && !open) return;
      event.preventDefault();
      if (event.pointerType !== "touch" && event.pointerType !== "pen" && !event.sourceCapabilities?.firesTouchEvents
          && !gesture) open?.();
    },
    onDragStart: event => event.preventDefault(),
  };
}
