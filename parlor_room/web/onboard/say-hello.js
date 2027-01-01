// "Say hello" in an empty chat, and the two lines after the first answer (docs/designs/first-install.md, section 5, steps 6 to 9).
// The message goes the way of every other message: the box takes it and sends it, so its mark and a second try are the same.
import { composer, conversationHistory, events, message } from "../core/legacy-dom.js";
import { createSlice, getState, useStore } from "../core/store.js";
import { browserStorage } from "../lib/device-prefs.js";
import { isStep } from "../messages/transcript-view.js";
import { canMakeRooms, change } from "../rooms/new-room.js";
import { html, useEffect, useLayoutEffect, useState } from "../vendor/preact-htm.js";
import { Command, NO_START, startCommand } from "./first-agent.js";
import { agentsState, openAgent } from "./join-card.js";

const HELLO = "Hello from Parlor Room. Answer with one sentence.";

// The chat of the first hello of this browser. Only that chat ever shows the two lines.
const STORED = "parlor-room:first-hello";

function storedChat() {
  try {
    return browserStorage()?.getItem(STORED) ?? null;
  } catch {
    return null; // Storage can be turned off. The chat is then known as long as the page lives.
  }
}

const slice = createSlice("ui.first-hello", storedChat());

function rememberChat(id) {
  if (getState()["ui.first-hello"] !== null) return;
  slice.update(() => id);
  try {
    browserStorage()?.setItem(STORED, id);
  } catch {
    // As above.
  }
}

// The state of a chat is changed in place, so the store tells nobody. Each draw of the footer writes to #events, also when
// nothing else changed.
function useTalk() {
  const [, redraw] = useState(0);
  useEffect(() => {
    const observer = new MutationObserver(() => redraw(count => count + 1));
    observer.observe(events, { childList: true, attributes: true, attributeFilter: ["data-working"] });
    return () => observer.disconnect();
  }, []);
  return useStore(({ chats, activeId }) => chats?.[activeId]) ?? null;
}

const entryOf = ({ sessions = [], activeId }) => sessions.find(({ id }) => id === activeId) ?? null;

function isEmpty(talk) {
  return talk?.connection === "connected" && talk.canSend === true && !talk.earlier
    && ![talk.events, talk.older, talk.outbox, talk.heldMessages?.copies].some(list => list?.length);
}

function canSayHello(talk) {
  return isEmpty(talk) && !talk.draftFile && !talk.draftPictures?.length;
}

function type(words) {
  message.value = words;
  message.dispatchEvent(new Event("input", { bubbles: true }));
}

function sayHello() {
  const { chats, activeId } = getState();
  // A second press or a newly staged attachment can arrive before the button is gone.
  if (!canSayHello(chats[activeId])) return;
  // A text that the person began stays in the box.
  const draft = message.value;
  type("");
  type(HELLO);
  composer.requestSubmit();
  // The box keeps a text that it did not send.
  if (message.value !== HELLO) rememberChat(activeId);
  if (message.value !== draft) type(draft);
  // The box takes the focus after a send. On a phone the keyboard would cover the answer.
  if (matchMedia("(pointer: coarse)").matches) message.blur();
}

export function SayHello() {
  const talk = useTalk();
  const agent = useStore(openAgent);
  const sends = useStore(state => entryOf(state)?.send === true);
  if (!agent?.write || !sends || !canSayHello(talk)) return null;
  return html`<button type="button" class="primary say-hello" onClick=${sayHello}>Say hello</button>`;
}

// One message of the person, and an answer that is complete.
function isAnswered(talk) {
  const bubbles = (talk?.events ?? []).filter(item => !isStep(item));
  return bubbles.filter(item => item.role === "user").length <= 1 && bubbles.some(item => item.role === "assistant")
    && !talk.controls?.active && talk.status !== "Working";
}

export function AfterHello() {
  const talk = useTalk();
  const chat = useStore(state => state["ui.first-hello"]);
  const agent = useStore(openAgent);
  const writers = useStore(state => agentsState(state).agents.filter(({ write }) => write === true).length);
  const makes = useStore(canMakeRooms);
  const hasRoom = useStore(({ sessions = [] }) => sessions.some(({ kind, form }) => kind === "room" && form !== "direct"));
  const shown = agent !== null && agent.id === chat && isAnswered(talk);
  useLayoutEffect(() => {
    if (shown) conversationHistory.scrollTop = conversationHistory.scrollHeight;
  }, [shown]);
  if (!shown) return null;
  // A program that `start-agent` does not take gets the words of `NO_START` instead of a command.
  const command = startCommand(agent.program);
  return html`
    <p>This is the same session as in your terminal.</p>
    ${!hasRoom && writers < 2 && html`<p>For a team chat you need two agents that the page can write to. ${command
      ? html`Start one more: ${" "}<${Command} words=${command} />`
      : NO_START}</p>`}
    ${!hasRoom && writers >= 2 && makes && html`<button type="button" class="primary" aria-haspopup="dialog" onClick=${event => {
      // The dialog gives the focus back to it.
      event.currentTarget.focus();
      change({ open: true });
    }}>New room</button>`}
  `;
}
