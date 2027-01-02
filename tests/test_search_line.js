// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The preview of a result whose message holds a table and a command. All names and words are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
// The harness starts the browser. Required here too: CI tells the browser tests by this word (checks.yml).
require("playwright");
const { found, hit, withPage } = require("./search_harness.js");

test("the preview drops the pipes of table rows and keeps the pipes of a command next to the table", async () => {
  // The name of the case, the three parts as the server clips and folds them, and the words the line shows.
  const CASES = [
    ["a command after a table", "| name | size | | --- | --- | | ", "tide", " | 12 | Then run sort | uniq",
      " name size tide 12 Then run sort | uniq"],
    ["a command that holds the hit", "| a | b | | --- | --- | | 1 | 2 | cat ", "tide", " | sort | uniq",
      " a b 1 2 cat tide | sort | uniq"],
    ["a command before a table", "Run sort | uniq for the ", "tide", " first: | name | size | | --- | --- | | ebb | 12 |",
      "Run sort | uniq for the tide first: name size ebb 12 "],
    ["a command between two tables", "| a | | --- | | ", "tide", " | ls | wc | b | c | | --- | --- | | 1 | 2 |",
      " a tide ls | wc b c 1 2 "],
    ["cells that are command names", "| sort | uniq | | --- | --- | | ", "tide", " | head | Then run ls | wc",
      " sort uniq tide head Then run ls | wc"],
    ["a table without outer pipes", "name | size --- | --- ", "tide", " | 12 then run ls | sort",
      "name size tide 12 then run ls | sort"],
    ["a table whose divider was cut off", "…ebb | 10 | | flow | 11 | | ", "tide", " | 12 | Then run ls | mytool",
      "…ebb 10 flow 11 tide 12 Then run ls | mytool"],
    ["two complete rows without a divider", "| ebb | 10 | | ", "tide", " | 12 | Then run foo | bar",
      " ebb 10 tide 12 Then run foo | bar"],
    ["a table cut inside its divider", "Run ls | wc on the ", "tide", ": | name | size | | --- | ---…",
      "Run ls | wc on the tide: name size …"],
  ];
  const answer = () => found(CASES.map(([, before, match, after], index) => hit("demo", `case-${index}`, { before, match, after })));
  await withPage(async page => {
    await page.locator("#rail-search input").fill("tide");
    const previews = page.locator("#rail-search .search-preview");
    await previews.nth(CASES.length - 1).waitFor();
    for (const [index, [name, , , , shown]] of CASES.entries()) {
      assert.equal(await previews.nth(index).textContent(), shown, name);
    }
  }, { answer });
});
