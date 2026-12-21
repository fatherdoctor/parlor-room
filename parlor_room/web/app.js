// The entry module: it wires each feature module to the page, then loads the sessions. Each feature lives in its
// own ui-*.js module, so a change to one feature edits one file. Imports run one way: this file imports the feature
// modules, ui-sessions.js imports the other features, and shared state is read from core/store.js.
import { initComposer } from "./ui-composer.js";
import { initConnection } from "./ui-connection.js";
import { request, setNotice } from "./ui-dom.js";
import { initReplyActions, setSessionStatus } from "./ui-messages.js";
import { accessRequired, initMenu, initSessionDrawer, loadSessions } from "./ui-sessions.js";
import { fitVisibleViewport, initDisplay } from "./ui-settings.js";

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

initDisplay();
initMenu();
initReplyActions();
fitVisibleViewport();
initConnection();
initSessionDrawer();
initComposer();
void start();
