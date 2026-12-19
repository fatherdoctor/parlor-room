// The page elements and the small helpers every feature module shares. Each element is looked up once here.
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
export const sendNowButton = element("send-now");
export const turnControls = element("turn-controls");
export const activityStatus = element("activity-status");
export const queue = element("queue");
export const queueCount = element("queue-count");
export const queueItems = element("queue-items");
export const stopButton = element("stop-turn");
export const runButton = element("run-queue");
export const queueEditor = element("queue-editor");
export const queueEditText = element("queue-edit-text");
export const queueEditNotice = element("queue-edit-notice");
export const queueEditSave = element("queue-edit-save");

export function textElement(tag, text, className) {
  const node = document.createElement(tag);
  node.className = className ?? "";
  node.textContent = text;
  return node;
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
