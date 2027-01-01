// The words of the page for each status of the server (core/status-words.js), in one table. No browser.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { web } = require("./web_source.js");

const DIALOG = "Respond to the dialog in the terminal.";
const QUESTION = "A question is open in the terminal.";

test("each status has the words of the page, and an unknown one is called unknown", async () => {
  const { statusWords } = await import(pathToFileURL(path.join(web, "core/status-words.js")).href);
  for (const [status, words, { provider = "claude", stop = false } = {}] of [
    [QUESTION, /^Rivet waits for an answer that this page cannot show\.$/],
    [QUESTION, /^Rivet waits .* Stop says no and ends the turn\.$/, { stop: true }],
    [DIALOG, /^The program of Rivet shows a dialog of its own/],
    [DIALOG, /^The program of Rivet shows a dialog of its own(?!.*Stop)/, { stop: true }],
    // Codex says it for a question of a helper agent or of a connector tool, and never for a dialog.
    [DIALOG, /^Rivet waits for an answer/, { provider: "codex" }],
    [DIALOG, /^Rivet waits .* Stop says no/, { provider: "codex", stop: true }],
    ["Terminal state is unknown. Send from the terminal.", /^The screen of Rivet cannot be read now\. Nothing was sent\.$/],
    ["Terminal state is unknown. Send from the terminal. A detail of the screen.", /^The screen of Rivet cannot be read now\./],
    ["View only. Send from the terminal.", /^View only\.$/],
    ["Session moved. Ask the administrator to reconnect it.", /^Rivet is not connected\.$/],
    ["A picture is still in the box of the terminal. Remove it there.", /^There is a picture in the agent's box\.$/],
    ["Provider is slow.", /^Waiting for Rivet/],
    ["Codex unavailable", /^Codex unavailable$/],
    ["View only. did not come back. Its session does not run.", /^View only\. did not come back\./],
    ["A status of a later version", /unknown.*A status of a later version$/],
    ["", /unknown/],
    [undefined, /unknown/],
  ]) {
    assert.match(statusWords(status, { label: "Rivet", provider }, stop), words, `${status}, ${provider}, ${stop}`);
  }
});
