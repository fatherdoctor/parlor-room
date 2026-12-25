// A sign-in link that is made on a press and stands once on the screen: "Add a device" of Devices and the link for a
// person in People.
//
// The link is a way in, so only the state of this component holds it. Its owner draws a new one, with a new `key`, when
// what the link was made for is over: Settings closed, the identity ended, or the account changed.
import { answered, request } from "../core/api.js";
import { identityEnded } from "../core/me.js";
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.js";

export const ANSWER_MS = 20000;
const LINK_SECONDS = 600;
const NO_LINK = "Could not make a link. Try again.";

// `path`, `body` and `words` are the request. `ready` and `over` say what came of it, `hint` stands under the link, and
// `refused(error)` gives the words of a refusal.
export function LinkOnce({ className, label, path, body, words, ready, hint, over, refused }) {
  const [made, setMade] = useState(null); // {link, seconds}
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const sent = useRef(false);
  const here = useRef(true);
  const opener = useRef(null);
  const box = useRef(null);
  const code = useRef(null);

  useEffect(() => {
    here.current = true;
    return () => { here.current = false; };
  }, []);
  useEffect(() => {
    if (!made) return undefined;
    const timer = setTimeout(() => {
      // The button "Copy" goes away with the link.
      if (box.current?.contains(document.activeElement)) opener.current?.focus();
      setMade(null);
      setNote(over);
    }, made.seconds * 1000);
    return () => clearTimeout(timer);
  }, [made]);

  async function make() {
    if (sent.current) return;
    sent.current = true;
    setBusy(true);
    setNote("");
    let said = "";
    let answer = null;
    try {
      answer = await answered(request(path, body, words), ANSWER_MS);
      if (typeof answer?.link !== "string" || !answer.link) {
        answer = null;
        said = NO_LINK;
      }
    } catch (error) {
      said = refused(error);
    }
    sent.current = false;
    // Settings closed, or the identity ended, while the answer was on its way.
    if (!here.current || identityEnded()) return;
    setBusy(false);
    if (answer) {
      setMade({ link: answer.link, seconds: answer.seconds > 0 ? answer.seconds : LINK_SECONDS });
      said = ready;
    }
    setNote(said);
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(made.link);
      setNote("Copied.");
    } catch {
      // A page on plain HTTP has no clipboard, and a browser can refuse it. The link can be gone by now.
      if (!code.current) return;
      window.getSelection().selectAllChildren(code.current);
      setNote("The link is selected. Copy it from here.");
    }
  }

  return html`
    <div class=${className}>
      <button type="button" class="secondary" ref=${opener} aria-disabled=${busy ? "true" : undefined}
              onClick=${make}>${label}</button>
      ${made ? html`
        <div ref=${box}>
          <code ref=${code}>${made.link}</code>
          <button type="button" class="secondary" onClick=${copy}>Copy</button>
          <p class="dialog-note">${hint}</p>
        </div>
      ` : null}
      <p class="dialog-note" role="status">${note}</p>
    </div>
  `;
}
