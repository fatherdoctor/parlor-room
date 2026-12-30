// The sign-in with a passkey, and the page behind a link that makes the first one (docs/designs/sign-in.md, sections 2
// and 11). Nothing here asks the authenticator before a press, or at another address than the site's own.
//
//   POST /api/passkey/options   {key} or {}          -> {purpose, canonical_origin, publicKey}
//   POST /api/passkey/register  {key, credential}    -> the same, with the publicKey of the proof
//   POST /api/passkey/sign-in   {key?, credential}   -> the cookie
//
// The options and the credentials are the JSON forms of the W3C's Web Authentication: each buffer is base64url.
import { answered, request } from "../core/api.js";
import { events, textElement } from "../core/legacy-dom.js";
import { me, signedIn } from "../core/me.js";
import { getState } from "../core/store.js";
import { setSessionStatus } from "../messages/ui-messages.js";
import { connectStart } from "./connect-start.js";
import { ANSWER_MS } from "./link-once.js";

const CHALLENGE_MS = 120000;
const MAKE = "Make a passkey";
const SIGN_IN = "Sign in with a passkey";
const UNKNOWN = "That passkey is not known here.";
// The page of the guide that holds the command of the terminal for a new sign-in link.
const GUIDE = "https://github.com/fatherdoctor/parlor-room/blob/main/docs/sign-in.md";
const KIND_COLOR = { computer: "blue", phone: "violet", tablet: "teal" };
const SUGGESTIONS = {
  computer: ["Office PC", "Home PC", "Laptop"],
  phone: ["My phone", "Work phone"],
  tablet: ["My tablet"],
  unknown: ["Laptop", "My phone", "My tablet"],
};
const SVG_NS = "http://www.w3.org/2000/svg";

// --- The JSON forms and the buffers. A browser may lack parseCreationOptionsFromJSON. ---

function toBytes(text) {
  return Uint8Array.from(atob(text.replaceAll("-", "+").replaceAll("_", "/")), letter => letter.charCodeAt(0));
}

function toText(buffer) {
  const letters = Array.from(new Uint8Array(buffer), byte => String.fromCharCode(byte)).join("");
  return btoa(letters).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

// The options of both ceremonies: whichever of these fields is there holds bytes.
function publicKeyOf(options) {
  const publicKey = { ...options, challenge: toBytes(options.challenge) };
  if (options.user) publicKey.user = { ...options.user, id: toBytes(options.user.id) };
  for (const field of ["excludeCredentials", "allowCredentials"]) {
    if (options[field]) publicKey[field] = options[field].map(row => ({ ...row, id: toBytes(row.id) }));
  }
  return publicKey;
}

function credentialJson({ id, rawId, type, response }) {
  const fields = ["clientDataJSON", "attestationObject", "authenticatorData", "signature", "userHandle"];
  const answer = Object.fromEntries(fields.filter(name => response[name]).map(name => [name, toText(response[name])]));
  if (response.getTransports) answer.transports = response.getTransports();
  return { id, rawId: toText(rawId), type, clientExtensionResults: {}, response: answer };
}

// --- The server ---

// `asked` is taken before the request, so the page never thinks a challenge younger than it is.
async function askOptions(body, signal) {
  const asked = Date.now();
  const answer = await request("/api/passkey/options", body, undefined, signal) ?? {};
  return { ...answer, asked };
}

const isOld = ({ asked }) => Date.now() - asked >= CHALLENGE_MS;

// Only link mode and a route that is not built fall back to the link-only page.
const isPassing = error => !(error.status === 404 || (error.status === 409 && error.error === "link_mode")
  || (error.status === 503 && error.error === "not_built"));

// --- The page ---

function makeView(label, ...words) {
  const box = textElement("div", "", "sign-in passkey");
  const picture = textElement("span", "🔑", "passkey-picture");
  picture.setAttribute("aria-hidden", "true");
  // The server tells nobody the name of its site before the press, so this is the name of the page.
  const name = textElement("h2", document.title);
  const button = textElement("button", label, "primary");
  button.type = "button";
  const line = textElement("p", "", "passkey-line");
  line.setAttribute("role", "status");
  box.append(picture, name, ...words, button, line);
  return { box, name, button, line, unauthorized: UNKNOWN };
}

function show(view) {
  events.replaceChildren(view.box);
  setSessionStatus("plain", "Not signed in yet");
  view.button.focus();
}

function say({ line }, text, error = false) {
  // No words clear the line with no child at all, so that `.passkey-line:empty` hides it again.
  line.replaceChildren(...(text ? [text] : []));
  line.toggleAttribute("data-error", error);
}

// The words of a link that is over: a sign-in link is the one way in, so the command leaves the page and one plain
// sentence stays, with a link to the page of the guide that has the command.
function linkOver() {
  const words = textElement("span", "This link no longer works.\nAsk the owner for a new one.", "ask-owner");
  const link = textElement("a", "How to make a sign-in link");
  link.href = GUIDE;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  words.append(link);
  return words;
}

function sayFailure(view, error) {
  // The person closed the sheet of the system, or it ran out of time. Nothing was used up.
  if (error.name === "NotAllowedError" || error.name === "AbortError") return;
  const words = { 401: view.unauthorized, 429: "Too many tries." }[error.status];
  if (words) say(view, words, true);
  else if (error.name === "InvalidStateError") say(view, "This device already has a passkey for this site.", true);
  else say(view, "That did not work. Try again.", true);
}

const isLoopback = host => host === "localhost" || host.endsWith(".localhost") || host === "[::1]"
  || /^127\.\d+\.\d+\.\d+$/.test(host);

const hasPasskeys = () => typeof window.PublicKeyCredential === "function" && Boolean(navigator.credentials);

function showNoPasskeys({ button }) {
  button.replaceWith(textElement("p", "This browser cannot make a passkey. Use a current browser, or sign in on your phone."));
}

// True when the authenticator may be asked here. Else the page moves to the site's own address with the `fragment` that
// it was opened with, or the view says what to do. The page at the other address asks for options of its own.
function isReady(view, answer, fragment) {
  const home = new URL(answer.canonical_origin);
  if (home.origin !== location.origin) {
    if (isLoopback(location.hostname) && isLoopback(home.hostname)) location.replace(`${home.origin}/${fragment}`);
    else view.button.replaceWith(textElement("p", `Passkeys need a name. Open this site as ${home.origin}`));
    return false;
  }
  if (!hasPasskeys()) showNoPasskeys(view);
  return hasPasskeys();
}

// Runs `work` at each press, until it gives an answer. After undefined the view stays as `work` left it, and after an
// error the button works again.
function pressed(view, work, ended = () => false) {
  return new Promise(resolve => {
    view.button.addEventListener("click", async () => {
      view.button.disabled = true;
      say(view, "");
      try {
        const answer = await work();
        if (answer !== undefined) resolve(answer);
      } catch (error) {
        if (ended(error)) return resolve(false);
        sayFailure(view, error);
        view.button.disabled = false;
        view.button.focus();
      }
    });
  });
}

function deviceTile(kind) {
  const tile = textElement("div", "", "tile");
  tile.setAttribute("aria-hidden", "true");
  tile.dataset.kind = kind || "unknown";
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  const shape = (tag, attrs) => {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
    return node;
  };
  if (kind === "computer") {
    svg.append(shape("rect", { x: "3", y: "4", width: "18", height: "12", rx: "2" }),
      shape("path", { d: "M8 20h8M12 16v4" }));
  } else if (kind === "phone") {
    svg.append(shape("rect", { x: "6", y: "2.5", width: "12", height: "19", rx: "2.5" }),
      shape("path", { d: "M10.5 18h3" }));
  } else if (kind === "tablet") {
    svg.append(shape("rect", { x: "4", y: "3", width: "16", height: "18", rx: "2" }),
      shape("path", { d: "M10.5 17.5h3" }));
  } else {
    svg.append(shape("rect", { x: "5", y: "6", width: "14", height: "12", rx: "2.5" }),
      shape("circle", { cx: "12", cy: "12", r: "1.5" }));
  }
  tile.append(svg);
  return tile;
}

// Asks what to call the new device right after "Make a passkey" succeeded. Closing it or a rename failure keeps the
// server's name and never blocks the sign-in.
function nameDevice({ id, label, kind }) {
  const knownKind = Object.hasOwn(KIND_COLOR, kind) ? kind : null;
  const serverName = typeof label === "string" ? label : "";
  const box = textElement("div", "", "sign-in passkey nameit");
  box.dataset.color = KIND_COLOR[knownKind] ?? "slate";
  const heading = textElement("h3", "Your passkey is ready.");
  const prompt = textElement("p", "What do you call this device? You see this name in Settings.");
  const form = document.createElement("form");
  const input = document.createElement("input");
  input.type = "text";
  input.maxLength = 60;
  input.autocomplete = "off";
  input.setAttribute("aria-label", "Name of this device");
  input.value = serverName;
  const chips = textElement("div", "", "chips");
  for (const word of SUGGESTIONS[knownKind ?? "unknown"]) {
    const chip = textElement("button", word, "chip");
    chip.type = "button";
    chip.addEventListener("click", () => {
      input.value = word;
      input.focus();
    });
    chips.append(chip);
  }
  const actions = textElement("div", "", "nameit-actions");
  const close = textElement("button", "Close", "secondary");
  close.type = "button";
  const save = textElement("button", "Save", "primary");
  save.type = "submit";
  actions.append(close, save);
  form.append(input, chips, actions);
  box.append(deviceTile(knownKind), heading, prompt, form);
  events.replaceChildren(box);
  input.focus();

  return new Promise(resolve => {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      document.removeEventListener("keydown", onKey);
      resolve();
    };
    const onKey = event => {
      if (event.key === "Escape") finish();
    };
    document.addEventListener("keydown", onKey);
    close.addEventListener("click", finish);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (done || save.disabled) return;
      const next = input.value.trim();
      save.disabled = true;
      if (next && next !== serverName) {
        try {
          await answered(request("/api/passkeys/label", { passkey: id, label: next }), ANSWER_MS);
        } catch {
          // A failure keeps the name of the server and never blocks the sign-in.
        }
      }
      finish();
    });
  });
}

// The page behind a link with `#passkey=`. It ends when the new passkey has signed in once. A look sends nothing.
export async function firstPasskey(key, fragment, signal) {
  const view = makeView(MAKE,
    textElement("p", "This device will open Parlor Room with your finger, face or PIN. Nothing leaves this device."));
  if (signal) view.name.textContent = "Save a passkey on this computer";
  show(view);
  // At a bare IP address over HTTP every browser hides its passkeys. The press then names the right address.
  if (window.isSecureContext && !hasPasskeys()) showNoPasskeys(view);
  // The options of the proof, while a passkey is made and has not signed in yet: a cancelled proof makes no second one.
  let proof = null;
  const setProof = value => {
    proof = value;
    view.button.textContent = proof ? SIGN_IN : MAKE;
  };
  let leave;
  const left = new Promise(resolve => {
    leave = () => {
      key = null;
      setProof(null);
      resolve(false);
    };
    signal?.addEventListener("abort", leave, { once: true });
  });
  const ceremony = pressed(view, async () => {
    if (signal?.aborted) return false;
    view.unauthorized = linkOver();
    if (!proof || isOld(proof)) {
      setProof(null);
      const answer = await askOptions({ key }, signal);
      if (!signal) view.name.textContent = answer.publicKey.rp.name;
      if (!isReady(view, answer, fragment)) return undefined;
      const made = await navigator.credentials.create({ signal, publicKey: publicKeyOf(answer.publicKey) });
      if (signal?.aborted) return false;
      const asked = Date.now();
      const { publicKey } = await request("/api/passkey/register", { key, credential: credentialJson(made) }, undefined, signal);
      if (signal?.aborted) return false;
      setProof({ publicKey, asked });
    }
    say(view, "Made. Now sign in with it once, so that we know it works.");
    const credential = await navigator.credentials.get({ signal, publicKey: publicKeyOf(proof.publicKey) });
    if (signal?.aborted) return false;
    // The server takes a challenge out before it judges the answer, so each one is good for one try.
    setProof(null);
    view.unauthorized = UNKNOWN;
    await request("/api/passkey/sign-in", { key, credential: credentialJson(credential) }, undefined, signal);
    key = null;
    say(view, "Done.");
    let current = null;
    try {
      const answer = await answered(request("/api/me"), ANSWER_MS);
      current = Array.isArray(answer?.passkeys) ? answer.passkeys.find(item => item.this) ?? null : null;
    } catch {
      // Keep the name of the server and never block the sign-in.
    }
    if (current) await nameDevice(current);
    return true;
  }, error => Boolean(signal && (signal.aborted || error.status === 401)));
  try {
    return await Promise.race([ceremony, left]);
  } finally {
    key = null;
    signal?.removeEventListener("abort", leave);
  }
}

// The page of a browser that nobody is signed in with. True after a sign-in, and false when this site has none with
// passkeys: nothing was drawn then, or the site changed before the press.
export async function offerSignIn(shown = () => {}) {
  const fragment = location.hash;
  const help = textElement("p", "Lost your device? Run ", "passkey-help");
  help.append(textElement("code", "parlor-room key"), " on the computer where Parlor Room runs.");
  const view = makeView(SIGN_IN);
  view.box.append(help);
  const draw = () => {
    shown(view.box);
    show(view);
  };
  let offer = null;
  const look = async () => {
    offer = null;
    try {
      offer = await askOptions({});
    } catch (error) {
      if (isPassing(error)) throw error;
    }
    return offer?.purpose === "sign-in";
  };
  try {
    if (!await look()) return false;
    draw();
    // The page is on its way to another address, or says why there is no button.
    if (!isReady(view, offer, fragment)) return new Promise(() => {});
  } catch (error) {
    draw();
    sayFailure(view, error);
  }
  const connected = new Promise(resolve => {
    if (!hasPasskeys()) return;
    const button = textElement("button", "Connect from another device", "secondary");
    button.type = "button";
    view.button.after(button);
    button.addEventListener("click", async () => {
      if (view.button.disabled) return;
      view.button.disabled = button.disabled = true;
      say(view, "");
      const result = await connectStart(events, answer => isReady({ button }, answer, ""), firstPasskey);
      view.button.disabled = button.disabled = false;
      if (result.signedIn) return resolve(true);
      if (!result.moved) { draw(); say(view, result.words); }
    });
  });
  const signIn = pressed(view, async () => {
    if (!offer || isOld(offer)) {
      if (!await look()) return false;
    }
    if (!isReady(view, offer, fragment)) return undefined;
    const credential = await navigator.credentials.get({ publicKey: publicKeyOf(offer.publicKey) });
    offer = null;
    await request("/api/passkey/sign-in", { credential: credentialJson(credential) });
    return true;
  });
  return Promise.race([signIn, connected]);
}

let offered = null; // The view of the sign-in that was offered on a page that was in use.
let asked = false;

// The person was signed out while the page was open, and the page says so. A site with passkeys offers its button there,
// as after a reload. The server is asked once: a later refusal only draws the words again, and the view goes back over
// them. A site in link mode keeps the words. After the sign-in only loading again is sure to start every part anew.
export function signInAgain() {
  if (offered) events.replaceChildren(offered);
  if (asked) return;
  asked = true;
  void offerSignIn(view => { offered = view; }).then(done => {
    if (!done) return;
    signedIn();
    window.history.replaceState(null, "", window.location.pathname);
    window.location.reload();
  });
}

// Called after `loadMe`. A cookie from before the site had passkeys still opens the rooms. /api/me says it: the site is
// in passkey mode, and no passkey made this sign-in.
export function showPasskeyNote() {
  const { mode, has_passkey: hasPasskey } = me(getState());
  if (mode !== "passkey" || hasPasskey !== false) return;
  document.querySelector(".workspace").append(
    textElement("p", "Make your passkey: ask an owner for a link", "passkey-note"));
}
