// The page elements and the small helpers every feature module shares. Each element is looked up once here.
import { getState, subscribe } from "./core/store.js";

export const element = id => document.getElementById(id);
export const lists = [element("session-list"), element("mobile-session-list")];
export const drawer = element("session-drawer");
export const rail = element("session-rail");
export const sessionsButton = element("open-sessions");
export const conversationHistory = element("history");
export const events = element("events");
export const approvals = element("approvals");
export const notice = element("notice");
export const composer = element("composer");
export const message = element("message");
export const sendButton = element("send");
export const activityStatus = element("activity-status");
export const stopButton = element("stop-turn");

export function textElement(tag, text, className) {
  const node = document.createElement(tag);
  node.className = className ?? "";
  node.textContent = text;
  return node;
}

export function setNotice(text, error = false) {
  if (notice.textContent !== text) notice.textContent = text;
  notice.hidden = !text;
  notice.classList.toggle("error", error);
}

export async function request(path, body) {
  const options = { cache: "no-store", credentials: "same-origin" };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    const error = new Error("Parlor Room request failed");
    error.status = response.status;
    if (response.status === 422) {
      const errorBody = await response.json();
      error.message = errorBody.error;
    }
    throw error;
  }
  return body === undefined ? response.json() : undefined;
}

// The v0.1 modules name the selected entry `active` and the per-session states `states`. A module that does not
// own them keeps its own two variables current from the store with this call, and imports no feature module for
// them. `set(active, states)` runs now and after every write; `states` answers `get(id)` as the owner's map does.
export function followSessions(set) {
  const read = ({ sessions = [], activeId = null, chats = {} }) =>
    set(sessions.find(session => session.id === activeId) ?? null, new Map(Object.entries(chats)));
  read(getState());
  subscribe(read);
}

// Imports run one way: a module imports only modules below it, and ui-sessions.js is the top. A few calls still go
// up (a refused cookie ends every view; a status change redraws the chat list). They go through this table: the
// module that owns a function answers for it, and a caller below takes a function that passes the call on. The
// table goes away with the last v0.1 module (docs/architecture.md, section 5.6).
const answers = {};

export function answerUpcalls(functions) {
  Object.assign(answers, functions);
}

export function upcalls(...names) {
  return Object.fromEntries(names.map(name => [name, (...args) => answers[name](...args)]));
}
