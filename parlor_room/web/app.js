// The entry module: it starts each page module, mounts the shell's view, then loads the sessions. Each feature lives in
// its own folder and modules.js lists them, so a change to one feature edits one folder. Imports run one way:
// sessions/ui-sessions.js imports the other v0.1 features, and shared state is read from core/store.js.
import { request } from "./core/api.js";
import { setNotice } from "./core/legacy-dom.js";
import { initConnection } from "./core/stream.js";
import { startLooks } from "./looks.js";
import { setSessionStatus } from "./messages/ui-messages.js";
import { modules } from "./modules.js";
import { accessRequired, loadSessions } from "./sessions/ui-sessions.js";
import { mountView } from "./shell/index.js";

async function start() {
  const key = new URLSearchParams(location.hash.slice(1)).get("key");
  if (key !== null) {
    window.history.replaceState(null, "", location.pathname);
    try {
      await request("/api/enroll", { key });
    } catch {
      return accessRequired("This access link could not be redeemed. Request a fresh link.");
    }
  }
  try {
    loadSessions(await request("/api/sessions"));
  } catch (error) {
    if (error.status === 401) return accessRequired();
    setSessionStatus("offline", "Parlor Room unavailable");
    setNotice("Could not load sessions. Refresh to try again.", true);
  }
}

for (const module of modules) module.init();
void startLooks();
initConnection();
mountView();
void start();
