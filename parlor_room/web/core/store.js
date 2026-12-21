// The page's one store (docs/architecture.md, section 5.3). State is a set of named slices. The module that owns a
// slice creates it once and keeps the only writer; every module may read every slice. So a feature module learns
// what another one knows from here and never imports that module.
import { useEffect, useRef, useState } from "../vendor/preact-htm.js";

let state = Object.freeze({});
const listeners = new Set();

// The whole state. It is never changed in place: a write makes a new object, so a reader may keep and compare one.
export function getState() {
  return state;
}

// For code that is not a Preact component. `fn(state)` runs after every write; the answer stops it.
export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function write(name, value) {
  state = Object.freeze({ ...state, [name]: value });
  // A listener may subscribe or stop during the round; the round still reaches the listeners it started with.
  for (const fn of [...listeners]) fn(state);
}

// Called once, by the module that owns the slice. A second slice of one name throws, so no other module can get
// the writer of a slice that exists.
export function createSlice(name, initial) {
  if (typeof name !== "string" || !name) throw new TypeError("A slice needs a name.");
  if (Object.hasOwn(state, name)) throw new Error(`The slice "${name}" exists. Only its owner module creates it.`);
  write(name, initial);
  return {
    // `fn(current)` returns the next value of the slice. The same value writes nothing and wakes nobody.
    update(fn) {
      const next = fn(state[name]);
      if (!Object.is(next, state[name])) write(name, next);
    },
  };
}

// The hook of a Preact component: it draws again when the value `selector(state)` picks changes.
export function useStore(selector) {
  const selected = selector(state);
  const latest = useRef();
  latest.current = { selector, selected };
  const [, redraw] = useState(0);
  useEffect(() => {
    const check = next => {
      if (!Object.is(latest.current.selector(next), latest.current.selected)) redraw(count => count + 1);
    };
    // A write can land between the draw and this effect.
    check(state);
    return subscribe(check);
  }, []);
  return selected;
}
