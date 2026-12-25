// A sign-in link that is made on a press and stands once on the screen: "Add a device" of Devices and the link for a
// person in People.
//
// The link is a way in, so only the state of this component holds it. Its owner draws a new one, with a new `key`, when
// what the link was made for is over: Settings closed, the identity ended, or the account changed.
import { answered, request } from "../core/api.js";
import { identityEnded } from "../core/me.js";
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.js";

export const ANSWER_MS = 20000;
const NO_LINK = "Could not make a link. Try again.";

// `path`, `body` and `words` are the request. `ready` and `over` say what came of it, `hint` stands under the link, and
// `refused(error)` gives the words of a refusal.
export function LinkOnce({ className, label, path, body, words, ready, hint, over, refused }) {
  const [made, setMade] = useState(null); // {link, seconds}
  const [showWindow, setShowWindow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const sent = useRef(false);
  const here = useRef(true);
  const opener = useRef(null);
  const windowOpener = useRef(null);
  const restoreFocus = useRef(false);
  const showLink = useRef(null);
  const box = useRef(null);
  const code = useRef(null);
  const windowBox = useRef(null);
  const device = className === "device-add";

  useLayoutEffect(() => {
    if (showWindow) windowBox.current?.showModal();
    else if (restoreFocus.current) {
      restoreFocus.current = false;
      if (opener.current?.closest("dialog")?.open) {
        (windowOpener.current === "show" && showLink.current ? showLink.current : opener.current)?.focus();
      }
    }
  }, [showWindow]);
  useEffect(() => {
    if (!device) return undefined;
    const settings = opener.current?.closest("dialog");
    const close = () => { setShowWindow(false); setMade(null); setNote(""); };
    settings?.addEventListener("close", close);
    return () => settings?.removeEventListener("close", close);
  }, [device]);

  useEffect(() => {
    here.current = true;
    return () => { here.current = false; };
  }, []);
  useEffect(() => {
    if (!made) return undefined;
    const timer = setTimeout(() => {
      // The button "Copy" goes away with the link.
      if (windowBox.current?.open) {
        windowOpener.current = "add";
        windowBox.current.close();
        if (opener.current?.closest("dialog")?.open) opener.current.focus();
      } else if (showLink.current === document.activeElement || box.current?.contains(document.activeElement)) {
        opener.current?.focus();
      }
      setShowWindow(false);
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
      if (typeof answer?.link !== "string" || !answer.link || !(answer.seconds > 0)) {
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
      setMade({ link: answer.link, seconds: answer.seconds });
      if (device && window.matchMedia("(min-width: 44.0625rem)").matches) {
        windowOpener.current = "add";
        setShowWindow(true);
      }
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
      ${device && made && !showWindow && window.matchMedia("(min-width: 44.0625rem)").matches ? html`
        <button type="button" class="secondary show-current-link" ref=${showLink} onClick=${() => {
          windowOpener.current = "show";
          setShowWindow(true);
        }}>Show current link</button>
      ` : null}
      ${made && !showWindow && !(device && window.matchMedia("(min-width: 44.0625rem)").matches) ? html`
        <div ref=${box}>
          <code ref=${code}>${made.link}</code>
          <button type="button" class="secondary" onClick=${copy}>Copy</button>
          <p class="dialog-note">${hint}</p>
        </div>
      ` : null}
      ${showWindow && made ? html`
        <dialog class="desktop-window desktop-compact device-link-window" ref=${windowBox}
                aria-label="Add a device" onClose=${() => { restoreFocus.current = true; setShowWindow(false); }}>
          <h3>Add a device</h3>
          <div ref=${box}><code ref=${code}>${made.link}</code></div>
          <p class="dialog-note">${hint}</p>
          <p class="dialog-note" role="status">${note}</p>
          <div class="desktop-actions">
            <button type="button" class="secondary" onClick=${() => windowBox.current.close()}>Close</button>
            <button type="button" class="primary" autofocus onClick=${copy}>Copy</button>
          </div>
        </dialog>
      ` : html`<p class="dialog-note" role="status">${note}</p>`}
    </div>
  `;
}
