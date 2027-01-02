// Run with Playwright and Chromium, except the last test, which reads the preview of the page with no browser at all.
// Set CHROMIUM_PATH to use a system browser.
// The search line of the side menu and of the drawer. All names and words are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const vm = require("node:vm");
// The harness starts the browser. Required here too: CI tells the browser tests by this word (checks.yml).
require("playwright");
const { CHATS, fixture, found, hit, withPage } = require("./search_harness.js");
const { declarations, moduleScript } = require("./web_source.js");

const rail = page => page.locator("#rail-search");
const drawer = page => page.locator("#drawer-search");
const results = place => place.locator(".search-result");
const status = place => place.getByRole("status");
const says = async (place, words) => {
  await place.page().waitForFunction(([id, text]) => document.querySelector(`#${id} [role=status]`)?.textContent.trim() === text,
    [await place.getAttribute("id"), words]);
};
const openDrawer = async page => {
  await page.locator("#open-sessions").click();
  await page.locator("#session-drawer[open]").waitFor();
};
const later = ms => new Promise(done => setTimeout(done, ms));

test("the field stands above the chat list in the rail and in the drawer, with a label and a target for a finger", async () => {
  for (const width of [1280, 390]) {
    await withPage(async page => {
      if (width === 390) {
        await openDrawer(page);
        assert.equal(await page.evaluate(() => document.activeElement.getAttribute("aria-label")), "Close", "the drawer does not take the field");
      }
      const place = width === 390 ? drawer(page) : rail(page);
      const field = place.getByRole("searchbox", { name: "Search messages" });
      assert.equal(await field.getAttribute("placeholder"), "Search messages");
      const box = await field.boundingBox();
      const list = await page.locator(width === 390 ? "#mobile-session-list" : "#session-list").boundingBox();
      assert.ok(box.y + box.height <= list.y);
      if (width === 390) {
        assert.ok(box.height >= 44, `${box.height}`);
        assert.ok(await field.evaluate(node => parseFloat(getComputedStyle(node).fontSize)) >= 16);
      }
    }, { width });
  }
});

test("typing asks once after a pause, Enter asks at once, and a short text is not asked", async () => {
  await withPage(async (page, { asked }) => {
    const field = rail(page).locator("input");
    await field.pressSequentially("t");
    await later(500);
    assert.equal(asked.length, 0);
    await field.pressSequentially("id", { delay: 60 });
    const typed = Date.now();
    await field.press("e");
    await says(rail(page), "1 message found");
    assert.deepEqual(asked.map(({ q, chat }) => [q, chat]), [["tide", null]]);
    assert.ok(asked[0].time - typed >= 290, `${asked[0].time - typed} ms`);
    await field.fill("noon");
    const pressed = Date.now();
    await field.press("Enter");
    await page.waitForTimeout(100);
    assert.equal(asked.at(-1).q, "noon");
    assert.ok(asked.at(-1).time - pressed < 250);
    await later(400);
    assert.equal(asked.length, 2, "the pause asks nothing after Enter");
  });
});

test("the results take the place of the list and the links while the field has a text", async () => {
  for (const width of [1280, 390]) {
    await withPage(async page => {
      if (width === 390) await openDrawer(page);
      const [place, list, links] = width === 390 ? [drawer(page), "#mobile-session-list", "#mobile-quick-links"]
        : [rail(page), "#session-list", "#quick-links"];
      const shown = () => Promise.all([list, links].map(part => page.locator(part).isVisible()));
      assert.deepEqual(await shown(), [true, true]);
      await place.locator("input").fill("tide");
      await says(place, "1 message found");
      assert.deepEqual(await shown(), [false, false]);
      assert.equal(await page.locator(`${list} .session-button`).count(), 3, "the rows stay in the page");
      await place.locator("input").fill("");
      assert.deepEqual(await shown(), [true, true]);
      assert.equal(await results(place).count(), 0);
    }, { width });
  }
});

test("Escape clears a text and nothing else, and on an empty field does what it did", async () => {
  await withPage(async page => {
    const field = rail(page).locator("input");
    await field.fill("tide");
    await field.press("Escape");
    assert.equal(await field.inputValue(), "");
    assert.equal(await page.locator("#session-rail").isVisible(), true);
    await field.press("Escape");
    await page.locator("#session-rail").waitFor({ state: "hidden" });
  });
  await withPage(async page => {
    await openDrawer(page);
    const field = drawer(page).locator("input");
    await field.fill("tide");
    await field.press("Escape");
    await later(100);
    assert.equal(await field.inputValue(), "");
    assert.equal(await page.locator("#session-drawer[open]").count(), 1);
    await field.press("Escape");
    await page.locator("#session-drawer[open]").waitFor({ state: "detached" });
  }, { width: 390 });
});

test("This chat asks with the open chat, and asks again when another chat is opened", async () => {
  await withPage(async (page, { asked }) => {
    const place = rail(page);
    assert.equal(await place.getByRole("button").count(), 0);
    await place.locator("input").fill("tide");
    await says(place, "1 message found");
    assert.equal(await place.getByRole("button", { name: "All chats" }).getAttribute("aria-pressed"), "true");
    await place.getByRole("button", { name: "This chat" }).click();
    assert.equal(await place.getByRole("button", { name: "This chat" }).getAttribute("aria-pressed"), "true");
    await says(place, "1 message found");
    assert.equal(asked.at(-1).chat, "demo");
    await page.evaluate(() => { location.hash = "s=other"; });
    await page.waitForTimeout(200);
    assert.equal(asked.at(-1).chat, "other");
    await place.getByRole("button", { name: "All chats" }).click();
    await page.waitForTimeout(200);
    assert.equal(asked.at(-1).chat, null);
  });
  await withPage(async page => {
    await rail(page).locator("input").fill("tide");
    await says(rail(page), "1 message found");
    assert.equal(await page.getByRole("button", { name: "This chat" }).count(), 0);
  }, { hash: "" });
});

test("a result says the chat, the writer, the time and the words, and server text is only text", async () => {
  const today = Math.floor(Date.now() / 1000);
  const results_ = [hit("demo", "mine", { role: "user", before: "<img src=x onerror=alert(1)> ", match: "<b>tide</b>", timestamp: today }),
    hit("demo", "reply"), hit("desk", "own", { role: "user", sender: "heron" }), hit("desk", "them", { role: "user", sender: "wren" }),
    hit("desk", "member", { sender: "claude-a" }), hit("desk", "gone", { sender: "claude-z" }), hit("removed", "lost")];
  const me = { account: "heron", label: "Heron", role: "owner", capabilities: ["read", "write", "administer"], mail: [], devices: [] };
  await withPage(async page => {
    await rail(page).locator("input").fill("tide");
    await says(rail(page), "6 messages found");
    const rows = results(rail(page));
    assert.equal(await rows.count(), 6, "a chat that left the list has no result");
    const part = (selector) => rows.evaluateAll((nodes, wanted) => nodes.map(node => node.querySelector(wanted)?.textContent ?? ""), selector);
    assert.deepEqual(await part("strong"), ["Demo chat", "Demo chat", "Desk", "Desk", "Desk", "Desk"]);
    // A room that was not opened names a member by the chat that the list has for it.
    assert.deepEqual(await part(".search-who"), ["You", "", "You", "", "Kite work", ""]);
    assert.equal(await rows.nth(0).locator("mark").textContent(), "<b>tide</b>");
    assert.equal(await rows.nth(0).locator("img, b").count(), 0);
    const [now, old] = await Promise.all([0, 1].map(index => rows.nth(index).locator("time")
      .evaluate(node => [node.textContent, node.title])));
    assert.match(now[0], /^\d{1,2}:\d\d\s[AP]M$/);
    assert.match(old[0], /2026/);
    assert.equal(old[0], old[1]);
    assert.match(now[1], /\d{4}/);
    // The open room gives the chat name of a member and the label of another person.
    await page.evaluate(() => { location.hash = "s=desk"; });
    await page.waitForFunction(() => document.getElementById("session-title").textContent === "Desk");
    await page.evaluate(value => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data: JSON.stringify(value) })),
      { ...fixture, earlier: null, images: {}, messages: [], people: { wren: "Wren" },
        members: [{ id: "claude-a", handle: "quill", profile: { name: "Quill" }, state: "idle" }] });
    await page.waitForFunction(() => document.querySelector("#rail-search").textContent.includes("Quill"));
    assert.deepEqual(await part(".search-who"), ["You", "", "You", "Wren", "Quill", ""]);
  }, { me, answer: () => found(results_) });
});

test("the status line says what the search does and what it left out", async () => {
  const chats = [...CHATS, { id: "four", label: "Four", kind: "session" }, { id: "five", label: "Five", kind: "session" }];
  const answers = {
    none: found([]),
    many: found([hit("demo", "one"), hit("demo", "two")], true),
    part: found([], false, ["demo", "other", "desk", "four", "five"]),
    bad: { status: 422, error: "Search for 2 to 100 characters." },
    down: { status: 500 },
  };
  let release;
  const held = new Promise(done => { release = done; });
  await withPage(async page => {
    const place = rail(page);
    const ask = async (text, words) => {
      await place.locator("input").fill(text);
      await says(place, words);
    };
    await ask("slow", "Searching…");
    release(found([]));
    await says(place, "No messages found");
    await ask("many", "The newest 2 are shown. Write more words to find others.");
    // The scope of this search is All chats, so the line names the step of a narrower search.
    await ask("part", "No messages found Not all messages were searched in: Demo chat, Kite work, Desk and 2 more."
      + " Open one of them and choose This chat.");
    await ask("bad", "Search for 2 to 100 characters.");
    await ask("down", "Search failed. Try again.");
    await ask("none", "No messages found");
    assert.equal(await status(place).count(), 1);
  }, { chats, answer: ({ q }) => q === "slow" ? held : answers[q] });
});

test("the line about the chats that were not searched names the step that fits the scope", async () => {
  // The word "tide" leaves Demo chat unread in a search of every chat and in a search of that chat, and the word
  // "noon" finds a message and reads every chat of the list to its end.
  const answer = ({ q }) => q === "noon" ? found([hit("demo", "one")]) : found([], false, ["demo"]);
  const ONE = "No messages found Not all messages were searched in: Demo chat.";
  // (the name of the case, the word typed, the scope of the row, the whole line). The two rows that leave a chat
  // unread leave the same chat, so only the scope can tell the two steps apart.
  const CASES = [
    ["every chat of the list", "tide", "all", `${ONE} Open one of them and choose This chat.`],
    ["the chat that is open", "tide", "this", `${ONE} Try again.`],
    ["every chat was searched", "noon", "all", "1 message found"],
  ];
  await withPage(async (page, { asked }) => {
    const place = rail(page);
    const field = place.locator("input");
    for (const [name, word, scope, words] of CASES) {
      await field.fill("");
      await page.waitForFunction(() => document.querySelector("#rail-search [role=status]")?.dataset.state === "idle");
      await field.fill(word);
      // The two choices stand under the field only while it has a text, and the scope of the row is chosen before the
      // ask, so that no row reads a line another row left behind. A scope that changes asks at once, and Enter asks
      // again with the same scope.
      await place.getByRole("button", { name: scope === "this" ? "This chat" : "All chats" }).click();
      await field.press("Enter");
      await says(place, words);
      assert.equal(await status(place).getAttribute("data-state"), "done", name);
      assert.equal(asked.at(-1).chat, scope === "this" ? "demo" : null, `${name}: the line is the answer of a search of ${scope}`);
    }
  }, { answer });
});

test("the status line gives the seven days when the answer names a chat that ended there", async () => {
  const one = [hit("demo", "one")];
  // (the text, the answer, the hit count, whether the status names the seven-day limit).
  const CASES = [
    ["no hit and no such chat", { ...found([]), week: [] }, 0, false],
    ["no hit and such a chat", { ...found([]), week: ["demo"] }, 0, true],
    ["a hit and no such chat", { ...found(one), week: [] }, 1, false],
    ["a hit and two such chats", { ...found(one), week: ["demo", "other"] }, 1, true],
    ["a chat that left the list", { ...found([]), week: ["removed"] }, 0, false],
  ];
  await withPage(async page => {
    const place = rail(page);
    const field = place.locator("input");
    for (const [text, , count, limited] of CASES) {
      await field.fill("");
      await page.waitForFunction(() => document.querySelector("#rail-search [role=status]")?.dataset.state === "idle");
      await field.fill(text);
      await field.press("Enter");
      await page.waitForFunction(() => document.querySelector("#rail-search [role=status]")?.dataset.state === "done");
      assert.equal(await results(place).count(), count, text);
      const shown = (await status(place).textContent()).trim();
      assert.equal(count === 0 ? /no messages/i.test(shown) : shown.includes(String(count)), true, `${text}: ${shown}`);
      assert.equal(/7 days/i.test(shown), limited, `${text}: ${shown}`);
    }
  }, { answer: ({ q }) => CASES.find(([text]) => text === q)[1] });
});

test("a chosen result opens its chat, and the drawer closes", async () => {
  const two = () => found([hit("other", "one"), hit("desk", "two")]);
  await withPage(async page => {
    const field = rail(page).locator("input");
    await field.fill("tide");
    await results(rail(page)).first().click();
    await page.waitForFunction(() => location.hash === "#s=other" && document.getElementById("session-title").textContent === "Kite work");
    assert.equal(await field.inputValue(), "tide");
    assert.equal(await results(rail(page)).count(), 2);
    await results(rail(page)).nth(1).click();
    await page.waitForFunction(() => location.hash === "#s=desk");
  }, { answer: two });
  await withPage(async page => {
    await openDrawer(page);
    await drawer(page).locator("input").fill("tide");
    await results(drawer(page)).first().click();
    await page.locator("#session-drawer[open]").waitFor({ state: "detached" });
    await page.waitForFunction(() => location.hash === "#s=other");
    await openDrawer(page);
    assert.equal(await drawer(page).locator("input").inputValue(), "tide");
    assert.equal(await results(drawer(page)).count(), 2);
  }, { width: 390, answer: two });
  // The start page of a phone: the rail is the page.
  await withPage(async page => {
    await rail(page).locator("input").fill("tide");
    await results(rail(page)).first().click();
    await page.waitForFunction(() => location.hash === "#s=other" && !document.querySelector(".workspace[data-fresh]"));
  }, { width: 390, hash: "", answer: two });
});

test("a refused page forgets the text and the results, and an answer that comes later is not shown", async () => {
  let release;
  const held = new Promise(done => { release = done; });
  await withPage(async (page, { site }) => {
    const field = rail(page).locator("input");
    await field.fill("tide");
    await says(rail(page), "1 message found");
    await field.fill("slow");
    await field.press("Enter");
    await says(rail(page), "Searching…");
    site.refused = true;
    // The list is read again when the side menu comes back.
    await page.locator("#open-sessions").click();
    await page.locator("#open-sessions").click();
    await field.waitFor({ state: "detached" });
    release(found([hit("demo", "late")]));
    await later(300);
    assert.equal(await page.locator(".search-result").count(), 0);
    assert.deepEqual(await page.evaluate(async () => (await import("/core/store.js")).getState()["ui.search"]),
      { text: "", scope: "all", state: "idle", results: [], more: false, unread: [], week: [], words: "" });
    assert.equal(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]).includes("tide")), false);
  }, { answer: ({ q }) => q === "slow" ? held : found([hit("demo", "one")]) });
});

test("an answer for a text that was cleared is not shown", async () => {
  let release;
  const held = new Promise(done => { release = done; });
  await withPage(async page => {
    const field = rail(page).locator("input");
    await field.fill("slow");
    await field.press("Enter");
    await says(rail(page), "Searching…");
    await field.press("Escape");
    release(found([hit("demo", "late")]));
    await later(300);
    assert.equal(await page.locator(".search-result").count(), 0);
    await field.fill("tide");
    await says(rail(page), "1 message found");
  }, { answer: ({ q }) => q === "slow" ? held : found([hit("demo", "one")]) });
});

test("the keyboard reaches each result in order, and long words wrap on a narrow page with large text", async () => {
  const long = "unbroken".repeat(20);
  const chats = [{ ...CHATS[0], label: long }, ...CHATS.slice(1)];
  const answer = () => found([hit("demo", "one", { before: long, match: long, after: long }), hit("other", "two")], false, ["demo"]);
  await withPage(async page => {
    const field = rail(page).locator("input");
    await field.fill("unbroken");
    await results(rail(page)).nth(1).waitFor();
    await field.focus();
    const reached = [];
    for (let press = 0; press < 5; press += 1) {
      await page.keyboard.press("Tab");
      reached.push(await page.evaluate(() => [document.activeElement.querySelector("strong")?.textContent ?? document.activeElement.textContent,
        getComputedStyle(document.activeElement).outlineStyle]));
    }
    // The first stop after the field can be the field's own button that empties it.
    const names = reached.map(([name]) => name).filter(Boolean);
    assert.deepEqual(names.slice(0, 4), ["All chats", "This chat", long, "Kite work"]);
    assert.ok(reached.filter(([name]) => name === long || name === "Kite work").every(([, outline]) => outline === "solid"));
  }, { chats, answer });
  for (const hash of ["", "#s=demo"]) {
    await withPage(async page => {
      await page.evaluate(() => { document.documentElement.dataset.textSize = "extra-large"; });
      if (hash) await openDrawer(page);
      const [place, box] = hash ? [drawer(page), ".drawer-panel"] : [rail(page), "#session-rail"];
      await place.locator("input").fill("unbroken");
      await results(place).nth(1).waitFor();
      assert.deepEqual(await page.locator(box).evaluate(node => node.scrollWidth - node.clientWidth), 0);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
    }, { width: 320, hash, chats, answer });
  }
});

// The name of the case, the three parts as the server clips and folds them, and the words the line shows. The last
// test of this file reads the same table from the page itself, with no browser.
const PREVIEWS = [
  ["a command", "the run `ls | grep ", "tide", "` finds it", "the run ls | grep tide finds it"],
  ["a table", "| name | size | | --- | :---: | | ", "tide", " | 12 |", " name size tide 12 "],
  ["a table without its divider", "… | one | two | | ", "tide", " | four |", "… one two tide four "],
  ["a fenced command", "try ``` ls | ", "grep", " tide ``` now", "try ls | grep tide now"],
  ["a searched mark", "try `", "``", "sh echo tide", "try ``sh echo tide"],
  ["ordinary punctuation", "…well, 5 | 3 - and it is ", "tide", " fine --- really?…", "…well, 5 | 3 - and it is tide fine --- really?…"],
  ["a repeated word", "tide is the first ", "tide", " is the second", "tide is the first tide is the second"],
  ["HTML-like text", "<img src=x onerror=alert(1)> ", "<b>tide</b>", " comes at noon", "<img src=x onerror=alert(1)> <b>tide</b> comes at noon"],
  // One row of a table, cut so that two rows never meet, a pipe table with no pipes of its own outside, a row cut
  // between its pipes, so that one pipe stands before the match and one after it, and a command that pipes one run
  // into another: several pipes in one window are the cells of a table row, so its pipes go and its words stay.
  ["one row of a table", "| color | count | ", "tide", " | 3 | ", " color count tide 3 "],
  ["a table without its outer pipes", "Name | Value --- | --- ", "tide", " | 12", "Name Value tide 12"],
  ["a table with an empty cell", "| color || ", "tide", " |", " color tide "],
  ["a row cut between its pipes", "… | ", "tide", " | the end", "… tide the end"],
  ["a command with several pipes", "ps aux | grep ", "tide", " | wc -l", "ps aux grep tide wc -l"],
  // The name that a fence gives to its block is no word of the message; the fence of "a fenced command" keeps its
  // word, and two backticks are a code span and not a fence, so its word stays too.
  ["a fenced snippet", "the fix ```python ", "print", "(1) ``` done", "the fix print(1) done"],
  ["a code span of two backticks", "see ``print ", "tide", "(1) `` done", "see print tide(1) done"],
  // The name of a fence goes whole, also when it holds a sign or a digit that is no letter, or begins with one.
  ["a fence with a plus in its name", "run ```c++ ", "tide", " done ``` yes", "run tide done yes"],
  ["a fence whose name begins with a digit", "try ```2pass ", "tide", " now ``` end", "try tide now end"],
  // Neither of these is a mark of a table or the name of a fence.
  ["a logical or", "run a || ", "tide", " || b", "run a || tide || b"],
  ["a word between three backticks", "say ```moss``` and ", "tide", " now", "say moss and tide now"],
];

test("the preview drops the marks of the text and keeps the words, the hit and the punctuation", async () => {
  const at = 1797724800;
  const answer = () => found(PREVIEWS.map(([name, before, match, after], index) =>
    hit("demo", `case-${index}`, { before, match, after, timestamp: at })));
  const events = PREVIEWS.map(([name, before, match, after], index) =>
    ({ id: `case-${index}`, kind: "message", role: "assistant", text: `${before}${match}${after}`, timestamp: at }));
  for (const width of [1280, 390]) {
    await withPage(async page => {
      // The messages of the hits stand in the chat, so opening a result needs no request.
      await page.waitForFunction(() => window.testStream);
      await page.evaluate(data => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data })),
        JSON.stringify({ status: "Connected", send: true, generation: "demo", pending: [], events, earlier: null }));
      await page.locator(".message").nth(PREVIEWS.length - 1).waitFor();
      if (width === 390) await openDrawer(page);
      const place = width === 390 ? drawer(page) : rail(page);
      const field = place.locator("input");
      const adds = page.locator(width === 390 ? "#session-drawer .add-another button" : "#session-rail .add-another button");
      const list = page.locator(width === 390 ? "#mobile-session-list" : "#session-list");
      await adds.waitFor();
      assert.equal(await adds.isVisible(), true, `${width}: the button that adds an agent stands before a search`);
      await field.fill("tide");
      await says(place, `${PREVIEWS.length} messages found`);
      assert.equal(await adds.isVisible(), false, `${width}: a search hides the button`);
      assert.equal(await list.isVisible(), false, `${width}: a search hides the list`);
      const rows = results(place);
      for (const [index, [name, , match, , shown]] of PREVIEWS.entries()) {
        const preview = rows.nth(index).locator(".search-preview");
        assert.equal(await preview.textContent(), shown, name);
        // Only the mark is an element: the words of the message are text, never a node the page builds from them.
        assert.deepEqual(await preview.evaluate(node => [...node.children].map(child => child.tagName)), ["MARK"], name);
        assert.equal(await rows.nth(index).locator("mark").textContent(), match, name);
      }
      // The mark stays on the hit that was searched, not on the same word that stands earlier in the text.
      assert.deepEqual(await rows.nth(6).locator(".search-preview").evaluate(node => [...node.childNodes].map(part => part.textContent)),
        ["tide is the first ", "tide", " is the second"], "the mark is on the hit, not on the first word");
      // Clearing brings the list and the button back.
      await field.fill("");
      assert.equal(await adds.isVisible(), true, `${width}: clearing brings the button back`);
      assert.equal(await list.isVisible(), true, `${width}: clearing brings the list back`);
      assert.equal(await results(place).count(), 0);
      // Opening a hit reaches its message and its chat, and the text of the field stays.
      await field.fill("tide");
      await says(place, `${PREVIEWS.length} messages found`);
      await rows.nth(0).click();
      if (width === 390) await page.locator("#session-drawer[open]").waitFor({ state: "detached" });
      await page.waitForFunction(() => document.getElementById("session-title").textContent === "Demo chat");
      await page.waitForFunction(() => document.querySelector("[data-found]")?.dataset.messageId === "case-0");
      assert.equal(await field.inputValue(), "tide");
    }, { width, answer, serve: async pathname => (pathname === "/api/agents" ? { agents: [] } : null) });
  }
});

// The same table read from the page itself, with no browser: `plain` of search/line.js is the whole of a preview, and
// the page only puts its three parts in order around the mark. So the words of each case are the two parts it answers
// with the match between them, and one change of the marks changes one row of this table.
test("the words of a preview come from the page, with no browser and no window", () => {
  const env = {};
  vm.createContext(env);
  vm.runInContext(declarations(["plain"], moduleScript("search/line.js")), env);
  for (const [name, before, match, after, shown] of PREVIEWS) {
    const { before: head, after: tail } = env.plain({ before, match, after });
    assert.equal(head + match + tail, shown, name);
  }
  // A hit with no parts at all, and one with only the match: neither holds a mark to drop. The parts come from the
  // realm of the page, so the two words are read one by one and not as one object.
  for (const given of [{}, { match: "tide" }]) {
    const { before: head, after: tail } = env.plain(given);
    assert.deepEqual([head, tail], ["", ""], JSON.stringify(given));
  }
});
