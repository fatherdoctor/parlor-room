// Named places in the page that a module fills from its own index.js (docs/architecture.md, section 5.4). The module
// that shows a slot never imports the modules that fill it. Every slot is filled before the page is mounted.
const NAMES = new Set([
  "view:session", "view:room", "list-row:session", "list-row:room", "menu:session", "menu:room", "menu:all",
  "settings", "banner", "composer-extra:room",
]);
const EMPTY = Object.freeze([]);
const slots = new Map();

// A misspelled name would leave a part of the page out with no sign, so it throws.
function known(slot) {
  if (!NAMES.has(slot)) throw new Error(`There is no slot "${slot}".`);
  return slot;
}

// Called once for each component. A lower `order` is shown first; equal orders are shown by `id`.
export function provide(slot, { id, order = 0, component }) {
  const entries = slots.get(known(slot))?.entries ?? [];
  if (typeof id !== "string" || !id) throw new TypeError("A slot component needs an id.");
  if (typeof component !== "function") throw new TypeError(`"${id}" in the slot "${slot}" is not a component.`);
  if (entries.some(entry => entry.id === id)) throw new Error(`The slot "${slot}" already holds "${id}".`);
  const next = [...entries, { id, order, component }]
    .sort((a, b) => a.order - b.order || (a.id < b.id ? -1 : 1));
  slots.set(slot, { entries: next, components: Object.freeze(next.map(entry => entry.component)) });
}

// The components of a slot, by order. The same array comes back until the slot changes.
export function useSlot(slot) {
  return slots.get(known(slot))?.components ?? EMPTY;
}
