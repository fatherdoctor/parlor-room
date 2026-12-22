// The entry module: it starts each page module, mounts the shell's view, then loads the sessions. Each feature lives in
// its own folder and modules.js lists them, so a change to one feature edits one folder. Imports run one way:
// sessions/ui-sessions.js imports the other v0.1 features, and shared state is read from core/store.js.
import { request } from "./core/api.js";
import { events, setNotice, textElement } from "./core/legacy-dom.js";
import { initConnection } from "./core/stream.js";
import { startLooks } from "./looks.js";
import { setSessionStatus } from "./messages/ui-messages.js";
import { modules } from "./modules.js";
import { accessRequired, loadSessions } from "./sessions/ui-sessions.js";
import { mountView } from "./shell/index.js";

// A link works once, and a program that looks at links for a person must not use it up. So only the press goes on. The server
// tells nobody the name of its site before the sign-in, so the question has the name of the page.
function pressSignIn() {
  return new Promise(resolve => {
    const box = textElement("div", "", "sign-in");
    const button = textElement("button", "Sign in", "primary");
    button.type = "button";
    button.addEventListener("click", () => {
      button.disabled = true;
      resolve();
    }, { once: true });
    box.append(textElement("p", `Sign in this browser to ${document.title}?`), button);
    events.replaceChildren(box);
    setSessionStatus("plain", "Not signed in yet");
    button.focus();
  });
}

async function start() {
  const key = new URLSearchParams(location.hash.slice(1)).get("key");
  if (key !== null) {
    window.history.replaceState(null, "", location.pathname);
    await pressSignIn();
    try {
      await request("/api/enroll", { key });
    } catch (error) {
      // The server gives one answer for a used, an expired and a replaced link, so the words name all three.
      return accessRequired({
        401: "This sign-in link does not work any more. Each link works once, on one device, for 10 minutes, and a newer link replaces it. For a new one, run parlor-room key in a terminal on the computer of Parlor Room.",
        403: "Parlor Room does not accept this address. Open the link exactly as it was printed.",
      }[error.status] ?? "Parlor Room did not answer. Open the link again.");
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
