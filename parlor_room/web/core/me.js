// Who uses this page, and what that person may do. This slice only decides what the page offers, and protects nothing: the
// server does not check a role yet. That comes with the sign-in, and until then every device that got in is an owner.
import { createSlice, getState } from "./store.js";

// Until the page asks the server who is there, every device that got in is one owner.
const slice = createSlice("me", {
  account: null, label: "", role: "owner", capabilities: ["read", "write", "administer"], mail: [], devices: [],
});

export function setMe(value) {
  slice.update(() => value);
}

export const me = state => state.me;

// `word` is "read", "write" or "administer".
export function can(word, state = getState()) {
  return me(state).capabilities.includes(word);
}
