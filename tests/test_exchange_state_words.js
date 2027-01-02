// What a message in a room shared with another site says about its way there: the round mark, or "Not sent. Check options"
// with the reason in its menu. The rows are the `outbound` entries of the snapshot (parlor_room/exchange/receipts.py).
// tests/test_exchange_not_sent.js presses the entries of the menu in a real page. Every name and text is invented, and no
// request leaves this file.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

// Preact looks for these once, when it is imported.
globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
globalThis.cancelAnimationFrame = clearTimeout;

const load = name => import(pathToFileURL(path.join(web, name)).href);

class Classes extends Set {
  contains(word) { return this.has(word); }
}

// What a row of the feed and its menu need beyond the stand-in of test_device_prefs.js.
class Row extends FakeNode {
  constructor(tag, data) {
    super(tag, data);
    this.classList = new Classes();
  }
  get children() { return this.childNodes.filter(node => node.nodeType === 1); }
  get firstElementChild() { return this.children[0] ?? null; }
  append(...nodes) {
    return super.append(...nodes.map(node => typeof node === "string" ? new FakeNode(null, node) : node));
  }
  get textContent() { return super.textContent; }
  set textContent(text) { this.replaceChildren(String(text)); }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  removeEventListener() {}
  remove() { this.parentNode?.removeChild(this); }
  contains(node) {
    for (let current = node; current; current = current.parentNode) if (current === this) return true;
    return false;
  }
  press() {
    const event = { type: "click", target: this, currentTarget: this, defaultPrevented: false, preventDefault() {} };
    for (const callback of this.listeners.click ?? []) callback.call(this, event);
  }
}

const doc = fakeDocument([]);
doc.createElement = tag => new Row(tag);
doc.createElementNS = (_space, tag) => new Row(tag);
doc.createTextNode = text => new Row(null, text);
Object.assign(globalThis, {
  document: doc,
  window: Object.assign(new Row("window"), { matchMedia: () => Object.assign(new Row("media"), { matches: false }) }),
  localStorage: memoryStorage(),
});
globalThis.getComputedStyle ??= () => ({ getPropertyValue: () => "" });
globalThis.MutationObserver ??= class { observe() {} disconnect() {} };

const owner = { account: "kite", role: "owner", capabilities: ["read", "write", "administer"] };
const operator = { account: "kite", role: "operator", capabilities: ["read", "write"] };
const own = seq => ({ id: String(seq).padStart(32, "0"), seq, kind: "message", role: "user", sender_id: "kite",
  text: "A line of Kite.", timestamp: 1797724790 + seq });
const ofAgent = seq => ({ ...own(seq), role: "assistant", sender_id: "scout" });
const byClass = (node, name) => node.all(one => one.getAttribute?.("class") === name);

// Draws the messages for `person` and gives what each one says: the word for a screen reader, whether the sign of the mark
// is there, and the small line in the bubble. A message with options is pressed, and gives its reason and its entries.
async function draw(messages, outbound, person = owner) {
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { Message } = await load("room-feed/message.js");
  setMe(person);
  const snapshot = { room: { kind: "shared", links: {} }, messages, members: [],
    exchange: { partner: { site: "0c93e5d1a7b84f26", slug: "south", label: "South" }, external: {}, outbound } };
  const said = [];
  for (const item of messages) {
    const host = doc.createElement("div");
    doc.body.append(host);
    render(html`<${Message} item=${item} members=${[]} snapshot=${snapshot} roomId="annex"
      feed=${{ people: {}, images: {}, messages }} follows=${false} continuation=${false} direct=${false}
      opens=${() => false} />`, host);
    await settle();
    const [receipt] = byClass(host, "receipt");
    const shown = { word: receipt?.getAttribute("data-word") ?? null, sign: receipt ? byClass(receipt, "sign").length === 1 : false,
      note: byClass(host, "exchange-note").map(node => node.textContent).join() };
    const [button] = byClass(host, "again");
    if (button) {
      assert.equal(button.textContent, "Not sent. Check options");
      button.press();
      await settle();
      // The menu stands outside of the row, and there is one at a time.
      assert.equal(host.all(node => node.id === "not-sent-reason").length, 0);
      const reasons = doc.body.all(node => node.id === "not-sent-reason");
      assert.equal(reasons.length, 1);
      shown.reason = reasons[0].textContent;
      shown.entries = doc.body.all(node => node.getAttribute?.("role") === "menuitem").map(node => node.textContent);
    }
    said.push(shown);
    render(null, host);
    host.remove();
    await settle();
  }
  return said;
}

const mark = (word, sign) => ({ word, sign, note: "" });
const nothing = mark(null, false);
const both = ["Edit and send again", "Remove"];
const notSent = (reason, entries) => ({ ...mark("Not sent", true), reason, entries });
const checkStopped = notSent("The secret check cannot run. It goes out by itself when that is repaired.", ["Remove"]);

test("each state of an own message has its mark, or its reason and what the person can do", async () => {
  for (const [entry, expected, explanation] of [
    [{ state: "taken" }, mark("Received", true)],
    [{ state: "published" }, mark("Sent", true)],
    [{ state: "unconfirmed" }, nothing, /^not confirmed\b/i],
    [{ state: "not_taken", why: "rate" }, nothing, /^not taken.*limit/i],
    [{ state: "not_taken", why: "paused" }, nothing, /^not taken.*paused/i],
    [{ state: "not_taken", why: "muted" }, nothing, /^not taken.*muted/i],
    [{ state: "not_taken", why: "window" }, nothing, /^not taken.*hours/i],
    [{ state: "not_taken", why: "late" }, nothing, /^not taken.*late/i],
    [{ state: "not_taken", why: "unknown_member" }, nothing, /^not taken.*not confirmed/i],
    [{ state: "not_taken", why: "shape" }, nothing, /^not taken.*format/i],
    [{ state: "not_taken", why: "unknown_type" }, nothing, /^not taken.*type.*not recognized/i],
    [{ state: "not_taken", why: "unknown_kind" }, nothing, /^not taken.*kind.*not recognized/i],
    [{ state: "not_taken", why: "skipped" }, nothing, /^not taken.*skipped/i],
    [{ state: "not_taken" }, nothing, /^not taken/i],
    [{ state: "queued" }, mark("Sent", false)],
    [{ state: "waiting", why: "not_confirmed" }, mark("Sent", false)],
    [{ state: "waiting", why: "of a later release" }, mark("Sent", false)],
    [{ state: "waiting", why: "access" }, checkStopped],
    [{ state: "waiting", why: "secret_files", file: 1, of: 2 }, checkStopped],
    [{ state: "not_sent", why: "secret" }, notSent("It looks like a password or key.", both)],
    [{ state: "not_sent", why: "unsupported" }, notSent("The other side needs a newer Parlor.", both)],
    [{ state: "not_sent", why: "not_confirmed" }, notSent("The other side has not confirmed you yet.", both)],
    [{ state: "not_sent" }, notSent("It stayed here.", both)],
    [{ state: "not_sent", why: "toString" }, notSent("It stayed here.", both)],
    [{ state: "removed", why: "here_only" }, { ...nothing, note: "Removed here only" }],
    [{ state: "removed", why: "not_sent" }, nothing],
    [undefined, nothing],
    [{ state: "of a later release" }, nothing],
  ]) {
    const [shown] = await draw([own(1)], { 1: entry });
    if (explanation) {
      assert.match(shown.note, explanation, JSON.stringify(entry));
      shown.note = "";
    }
    assert.deepEqual(shown, expected, JSON.stringify(entry));
  }
});

test("only the newest message that arrived has the filled mark, and each open mark stays", async () => {
  const arrived = mark("Received", false), newest = mark("Received", true);
  const taken = { state: "taken" };
  for (const [name, messages, outbound, expected] of [
    ["three that arrived", [own(1), own(2), own(3)], { 1: taken, 2: taken, 3: taken }, [arrived, arrived, newest]],
    ["one between them that did not arrive yet", [own(1), own(2), own(3)], { 1: taken, 2: { state: "published" }, 3: taken },
      [arrived, mark("Sent", true), newest]],
    ["one of an agent after them", [own(1), own(2), ofAgent(3)], { 1: taken, 2: taken, 3: taken }, [arrived, newest, nothing]],
  ]) {
    assert.deepEqual(await draw(messages, outbound), expected, name);
  }
});

test("a message of an agent has no mark, and only a person who may administer sees that it was not sent, or removes one", async () => {
  const refused = { state: "not_sent", why: "unsupported" };
  const reason = "The other side needs a newer Parlor.";
  for (const [name, item, entry, person, expected] of [
    ["an agent's message on its way", ofAgent(1), { state: "published" }, owner, nothing],
    ["an agent's message for an owner", ofAgent(1), refused, owner, notSent(reason, both)],
    ["an agent's message for an operator", ofAgent(1), refused, operator, nothing],
    ["an own message of an operator", own(1), refused, operator, nothing],
    ["an agent's message the other site refused, for an owner", ofAgent(1), { state: "not_taken", why: "rate" }, owner,
      { ...nothing, note: "Not taken: over their limit" }],
    ["an agent's message the other site refused, for an operator", ofAgent(1), { state: "not_taken", why: "rate" }, operator,
      nothing],
  ]) {
    assert.deepEqual(await draw([item], { 1: entry }, person), [expected], name);
  }
});
