// Named places in the page that a module fills from its own index.js (docs/architecture.md, section 5.4). The module
// that shows a slot never imports the modules that fill it. Every slot is filled before the page is mounted.
import { can } from "./me.js";

const NAMES = new Set([
  "view:session", "view:room", "view:mail", "list-row:session", "list-row:room", "menu:session", "menu:room", "menu:all",
  "settings", "banner", "composer-extra:room", "title:room",
]);
const CAPABILITIES = ["read", "write", "administer"];
// The settings that belong to the person or to this device. Every other one is for the whole site.
const OWN_SETTINGS = new Set(["devices", "look"]);
const EMPTY = Object.freeze([]);
const slots = new Map();

// A misspelled name would leave a part of the page out with no sign, so it throws.
function known(slot) {
  if (!NAMES.has(slot)) throw new Error(`There is no slot "${slot}".`);
  return slot;
}

// Called once for each component. A lower `order` is shown first; equal orders are shown by `id`. `needs` is the
// capability without which the person does not see the entry. A setting that names none needs "administer", so that a
// forgotten word hides it and does not show it to everybody.
export function provide(slot, { id, order = 0, component, needs }) {
  const entries = slots.get(known(slot))?.entries ?? [];
  if (typeof id !== "string" || !id) throw new TypeError("A slot component needs an id.");
  if (typeof component !== "function") throw new TypeError(`"${id}" in the slot "${slot}" is not a component.`);
  if (needs !== undefined && !CAPABILITIES.includes(needs)) {
    throw new Error(`"${id}" in the slot "${slot}" needs "${needs}", which is no capability.`);
  }
  if (entries.some(entry => entry.id === id)) throw new Error(`The slot "${slot}" already holds "${id}".`);
  const needed = needs ?? (slot === "settings" && !OWN_SETTINGS.has(id) ? "administer" : undefined);
  const next = [...entries, { id, order, component, needs: needed }]
    .sort((a, b) => a.order - b.order || (a.id < b.id ? -1 : 1));
  slots.set(slot, { entries: next, components: null, held: null });
}

// The components of a slot that the person may use, by order. The same array comes back until the slot or the
// capabilities change. This is no hook: a component that must follow a change of the capabilities reads them itself.
export function useSlot(slot) {
  const filled = slots.get(known(slot));
  if (!filled) return EMPTY;
  const held = CAPABILITIES.filter(word => can(word)).join(" ");
  if (filled.held !== held) {
    filled.held = held;
    filled.components = Object.freeze(filled.entries
      .filter(({ needs }) => needs === undefined || can(needs)).map(({ component }) => component));
  }
  return filled.components;
}
