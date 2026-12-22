// The running time of the member that works. A message has the time of the server, and the clock of a device can be
// minutes away from it, so the page learns the difference from the messages.
import { html, useEffect, useState } from "../vendor/preact-htm.js";

// Seconds that the server is ahead of this device: the largest difference seen, because a message can only be late.
let learned = null;

// `stamp` is the time of the newest message of a snapshot. `live` says that it arrived just now, on a stream that was
// connected before. An old message proves only that the server is not behind its time.
export function learnClock(stamp, live, now = Date.now() / 1000) {
  if (!Number.isFinite(stamp)) return;
  const ahead = stamp - now;
  if (live || ahead > 0) learned = Math.max(learned ?? ahead, ahead);
}

export const secondsSince = (stamp, now = Date.now() / 1000) => Math.max(0, Math.floor(now + (learned ?? 0) - stamp));

export function clockWords(seconds) {
  const parts = [Math.floor(seconds / 60) % 60, seconds % 60].map(part => String(part).padStart(2, "0"));
  return [...seconds >= 3600 ? [Math.floor(seconds / 3600)] : [], ...parts].join(":");
}

// Only this part draws again each second. A screen reader does not read a timer aloud by itself.
export function WorkClock({ since }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => tick(count => count + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  return html`<span class="clock" role="timer" aria-label="Time at work">${clockWords(secondsSince(since))}</span>`;
}
