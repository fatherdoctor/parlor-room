// The words under an own message of the two states the exchange adds: `waiting`, a line that has no number yet, and
// `removed`, a line this site took out of the room (docs/designs/v05-exchange-room.md, section 3.10 and 5.4). No
// browser and no request: the page module is loaded as tests/test_exchange_status.js loads it, on a stand-in
// document, and the one function is called with made-up entries. Every name and every file is invented.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { fakeDocument } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
globalThis.cancelAnimationFrame = clearTimeout;

const load = name => import(pathToFileURL(path.join(web, name)).href);
// A chat name that looks like markup: it stands in the line as text, and the row of the feed draws it as text.
const MARKUP = "<img src=x onerror=alert(1)>Kite";

test("each entry of the two new states has its sentence, and the states of today keep theirs", async t => {
  const before = globalThis.document;
  globalThis.document = fakeDocument([]);
  t.after(() => { globalThis.document = before; });
  const { outboundLine } = await load("exchange/status.js");
  const { outboundLine: rowLine } = await load("room-feed/message.js");

  // One table. Each row: what the `outbound` entry of the snapshot is, and the sentence under the message. The name
  // is the chat name of the writer, from the list of people of this site; a secret file is named by its place in the
  // settings; and no path is shown, because the entry holds none and the page adds none.
  const cases = [
    ["a line that waits for the other house to admit its writer",
      { state: "waiting", why: "not_confirmed", name: "Moss" }, "Waits until the other house confirms Moss"],
    ["a line that stayed local while the other house admits its writer",
      { state: "not_sent", why: "not_confirmed", name: "Moss" },
      "Not sent: the other house has not confirmed Moss yet"],
    ["a secret file that cannot be read", { state: "waiting", why: "secret_files", file: 2, of: 5 },
      "Waits here: secret file 2 of 5 cannot be read, so the secret check cannot run"],
    ["the list of devices and invitations cannot be read", { state: "waiting", why: "access" },
      "Waits here: the sign-in list cannot be read, so the secret check cannot run"],
    ["a waiting line with a reason the page does not know", { state: "waiting", why: "nonsense" }, "Waits here"],
    ["a waiting line with no reason", { state: "waiting" }, "Waits here"],
    ["a line removed here alone", { state: "removed", why: "here_only" }, "Removed here only"],
    ["a line removed here that never had a number", { state: "removed", why: "not_sent" },
      "Removed from the room. It was not sent."],
    // The same entries with what the server does not put in them, and the states of today beside them. A line that
    // stays local keeps the words of its own reason whatever the entry holds beside it, and a removal that the page
    // cannot name draws no line, because the body of the message already says the words of the room.
    ["a name that looks like markup", { state: "waiting", why: "not_confirmed", name: MARKUP },
      `Waits until the other house confirms ${MARKUP}`],
    ["a waiting line whose writer has no name", { state: "waiting", why: "not_confirmed" }, "Waits here"],
    ["a file whose place cannot be read", { state: "waiting", why: "secret_files", file: 0, of: 5 }, "Waits here"],
    ["a removal with a reason the page does not name", { state: "removed", why: "nonsense" }, null],
    ["a writer whose name is not there", { state: "not_sent", why: "not_confirmed" }, "Not sent: it stayed local"],
    ["a line that stayed local for another reason, with a name",
      { state: "not_sent", why: "secret", name: "Moss" }, "Not sent: looked like a secret; stayed local"],
    ["a state of today", { state: "queued" }, "Queued"],
    ["a state the page does not know", { state: "nonsense" }, null],
  ];
  for (const [step, entry, sentence] of cases) {
    // The partner names the other site in the words of the row alone, and the sentences of the two new states name
    // no site of their own, so the label of the other site changes none of them.
    assert.equal(outboundLine(entry), sentence, step);
    assert.equal(rowLine(entry), sentence, step);
    assert.equal(outboundLine(entry, "South"), sentence, step);
  }
});