// The entry module: it starts each page module, mounts the shell's view, asks who is there, then loads the sessions. Each feature lives in
// its own folder and modules.js lists them, so a change to one feature edits one folder. Imports run one way:
// sessions/ui-sessions.js imports the other v0.1 features, and shared state is read from core/store.js.
import { firstPasskey, offerSignIn, showPasskeyNote, signInAgain } from "./access/sign-in.js";
import { request } from "./core/api.js";
import { answerUpcalls, events, setNotice, textElement } from "./core/legacy-dom.js";
import { identityEnded, loadMe, signedIn, signedOut, watchMe } from "./core/me.js";
import { initConnection } from "./core/stream.js";
import { startLooks } from "./looks.js";
import { setSessionStatus } from "./messages/ui-messages.js";
import { modules } from "./modules.js";
import { accessRequired, endSession, loadSessions, refreshSessionSummaries } from "./sessions/ui-sessions.js";
import { mountView } from "./shell/index.js";

// True once `loadMe` let the page start.
let personAnswered = false;
let sessionsLoaded = false;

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
  const fragment = location.hash;
  const link = new URLSearchParams(fragment.slice(1));
  const key = link.get("key");
  if (link.has("passkey")) {
    window.history.replaceState(null, "", location.pathname);
    await firstPasskey(link.get("passkey"), fragment);
    signedIn();
  } else if (key !== null) {
    window.history.replaceState(null, "", location.pathname);
    await pressSignIn();
    try {
      await request("/api/enroll", { key });
      signedIn();
    } catch (error) {
      // The server gives one answer for a used, an expired and a replaced link, so the words name all three.
      return accessRequired({
        401: "This sign-in link does not work any more. Each link works once, on one device, for 10 minutes, and a newer link replaces it. For a new one, run parlor-room key in a terminal on the computer of Parlor Room.",
        403: "Parlor Room does not accept this address. Open the link exactly as it was printed.",
      }[error.status] ?? "Parlor Room did not answer. Open the link again.");
    }
  }
  return enter();
}

function retryStart() {
  setTimeout(() => {
    if (identityEnded()) return;
    if (document.hidden) retryStart();
    else void enter();
  }, 3000);
}

async function enter() {
  try {
    // Who is there comes first. Nothing of a conversation is asked for before the answer.
    if (!personAnswered) {
      await loadMe();
      watchMe(endSession);
      personAnswered = true;
      showPasskeyNote();
    }
    const answer = await request("/api/sessions");
    if (!identityEnded()) {
      setNotice("");
      loadSessions(answer);
      sessionsLoaded = true;
    }
  } catch (error) {
    if (identityEnded()) return undefined;
    if (error.status === 401) {
      // Nobody is signed in. A site without passkeys keeps the words that ask for a link.
      if (personAnswered || !await offerSignIn()) return accessRequired();
      signedIn();
      return enter();
    }
    setSessionStatus("offline", "Parlor Room unavailable");
    setNotice("Could not load sessions. Trying again shortly.", true);
    retryStart();
  }
  return undefined;
}

// A module whose request was refused calls `accessRequired`, which sessions/ui-sessions.js answers: the sign-in screen offers
// the unsent texts, and the storage and the other tabs stay.
answerUpcalls({
  // sessions/ui-sessions.js calls this after its words. Before the start the page has its own way to the sign-in.
  signInAgain() {
    if (personAnswered) signInAgain();
  },
  // The sign-out of settings/dialogs.js. The storage of this tab is cleared, and the other tabs end too.
  endSession() {
    signedOut();
    endSession();
  },
  // Until the first list loads, startup owns the request even when the page comes into view.
  async refreshSessionSummaries() {
    if (sessionsLoaded && !identityEnded()) await refreshSessionSummaries();
  },
});

for (const module of modules) module.init();
void startLooks();
initConnection();
mountView();
void start();
