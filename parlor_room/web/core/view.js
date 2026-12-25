// The view that is open in place of the selected chat, or null while the chat is shown. The shell draws the slot
// `view:NAME` for it, and closes it when another chat is selected.
import { createSlice } from "./store.js";

const NAMES = new Set(["mail"]);
const slice = createSlice("ui.view", null);

export const currentView = state => state["ui.view"];

// A misspelled name would open an empty page with no sign, so it throws.
export function openView(name) {
  if (!NAMES.has(name)) throw new Error(`There is no view "${name}".`);
  slice.update(() => name);
}

export function closeView() {
  slice.update(() => null);
}
