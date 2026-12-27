// A fake of `navigator.credentials` for tests/test_passkey_page.js. It runs in the page and signs with keys of WebCrypto.
// One authenticator for each browser context: its key is made here and stays in the storage of that context.
// `window.touches` counts the uses of a key, and `window.cancel` makes the person close the system's sheet.
function authenticator() {
  const P256 = { name: "ECDSA", namedCurve: "P-256" };
  const join = (...parts) => Uint8Array.from(parts.flatMap(part => [...new Uint8Array(part)]));
  const text = bytes => btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
  const bytes = value => Uint8Array.from(atob(value.replaceAll("-", "+").replaceAll("_", "/")), letter => letter.charCodeAt(0));
  const words = value => new TextEncoder().encode(value);
  const sha = async data => new Uint8Array(await crypto.subtle.digest("SHA-256", data));
  const client = (type, challenge) => words(JSON.stringify({ type, challenge: text(new Uint8Array(challenge)),
    origin: location.origin, crossOrigin: false }));
  const data = async (flags, more = []) => join(await sha(words(location.hostname)), [flags, 0, 0, 0, 0], more);
  const credential = (id, response) => ({ id: text(id), rawId: id.buffer, type: "public-key", response });
  // WebCrypto signs with r and s side by side, and the server reads DER.
  const der = signature => {
    const number = part => {
      const short = [...part.slice(part.findIndex(byte => byte))];
      if (short[0] & 0x80) short.unshift(0);
      return [2, short.length, ...short];
    };
    const both = [...number(signature.slice(0, 32)), ...number(signature.slice(32))];
    return Uint8Array.from([0x30, both.length, ...both]);
  };
  const create = async ({ publicKey }) => {
    const pair = await crypto.subtle.generateKey(P256, true, ["sign"]);
    const raw = new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey));
    const id = crypto.getRandomValues(new Uint8Array(16));
    localStorage.setItem("key", JSON.stringify({ id: text(id), user: text(new Uint8Array(publicKey.user.id)),
      jwk: await crypto.subtle.exportKey("jwk", pair.privateKey) }));
    const cose = join([0xa5, 1, 2, 3, 0x26, 0x20, 1, 0x21, 0x58, 32], raw.slice(1, 33), [0x22, 0x58, 32], raw.slice(33));
    const auth = await data(0x45, join(new Uint8Array(16), [0, 16], id, cose));
    const name = value => [0x60 + value.length, ...words(value)];
    const object = join([0xa3], name("fmt"), name("none"), name("attStmt"), [0xa0], name("authData"), [0x58, auth.length], auth);
    return credential(id, { clientDataJSON: client("webauthn.create", publicKey.challenge), attestationObject: object });
  };
  const get = async ({ publicKey }) => {
    if (window.cancel) throw new DOMException("No", "NotAllowedError");
    const kept = JSON.parse(localStorage.getItem("key"));
    const key = await crypto.subtle.importKey("jwk", kept.jwk, P256, false, ["sign"]);
    const [clientData, auth] = [client("webauthn.get", publicKey.challenge), await data(0x05)];
    const signed = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, key, join(auth, await sha(clientData)));
    window.touches = (window.touches ?? 0) + 1;
    return credential(bytes(kept.id), { clientDataJSON: clientData, authenticatorData: auth,
      signature: der(new Uint8Array(signed)), userHandle: bytes(kept.user) });
  };
  Object.defineProperty(navigator, "credentials", { value: { create, get } });
  // The page goes on at once, so the last line of the first passkey is noted as it is drawn.
  new MutationObserver(() => {
    if (document.querySelector(".passkey-line")?.textContent === "Done.") localStorage.setItem("done", "Done.");
  }).observe(document, { subtree: true, childList: true, characterData: true });
}

module.exports = authenticator;
