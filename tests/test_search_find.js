// The search of the page: the requests and the data of parlor_room/web/search/find.js, with no DOM and no Preact.
// `globalThis.fetch` is a small fake that answers from a table and keeps every address, so no request leaves the
// test, and the clock of a 429 is the mock timers of `node:test`. Every name, ID and text is invented.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");

const web = path.join(__dirname, "../parlor_room/web");
const find = () => import(pathToFileURL(path.join(web, "search/find.js")).href);

// One turn of the event loop: every answer that was already there has run by then. The mock timers leave the
// microtasks to run on their own, and setImmediate is not one of the APIs that they mock.
const flush = () => new Promise(resolve => setImmediate(resolve));

const WORD = "quokka";
// The states as the page is told them, and the answer of a search.
const hits = (id = "e1") => [{ chat: "alpha", id }];
const answer = (results = hits(), more = false, unread = [], week = []) => ({ results, more, unread, week });
const busy = (text, chat = null) => ({ text, chat, state: "busy" });
const idle = (text, chat = null) => ({ text, chat, state: "idle" });
const done = (text, results = hits(), more = false, unread = [], chat = null, week = []) =>
  ({ text, chat, state: "done", results, more, unread, week });
const failed = (text, words, chat = null) => ({ text, chat, state: "failed", words });

// The query of an address as the page sent it, so a test can read one value of it without spelling out the encoding.
const queryOf = address => Object.fromEntries(new URLSearchParams(address.split("?")[1] ?? ""));

// A fake `fetch` that answers from `table` and keeps every address it was given. A word of the table is the answer
// itself, or a function of `(query, ask)` that gives it: one path can then answer differently to each ask, and a test
// can hold one request by hand with the promise it returns. A `body` that is a promise holds the body alone: the status
// is there and the JSON is not. `signals` keeps the signal of every request; this server never heeds one, so an answer
// can come late.
async function withServer(table, run) {
  const asked = [];
  const signals = [];
  const kept = globalThis.fetch;
  globalThis.fetch = async (whole, { signal } = {}) => {
    const [url, search = ""] = String(whole).split("?");
    asked.push(whole);
    signals.push(signal);
    const given = table[url];
    assert.ok(given !== undefined, `the test has no answer for ${whole}`);
    const query = Object.fromEntries(new URLSearchParams(search));
    const one = typeof given === "function" ? await given(query, asked.length) : given;
    const { status = 200, body: held, ...body } = one;
    return { ok: status < 400, status, json: async () => held ?? body };
  };
  try {
    await run(asked, signals);
  } finally {
    globalThis.fetch = kept;
  }
}

// Three pages of one chat, each with the `before` of the page below it and the items of its own. Two pages can share
// the item at their edge. The pages of a test answer by their cursor, so a wrong `before` fails the test.
const event = id => ({ id, kind: "message", role: "assistant", text: `A line with ${id}` });
const SESSION_PAGES = {
  "100": { events: [event("e8"), event("e9")], earlier: "50", week: false },
  "50": { events: [event("e4"), event("e5"), event("e6"), event("e7")], earlier: "10", week: false },
  "10": { events: [event("e1"), event("e2"), event("e3")], earlier: null, week: false },
};
const sessionServer = {
  "/api/history": query => {
    const page = SESSION_PAGES[query.before];
    assert.ok(page, `the test has no session page before ${query.before}`);
    return Promise.resolve(page);
  },
};
const alpha = { id: "alpha", kind: "session" };

const message = id => ({ id, kind: "message", role: "assistant", text: `A line with ${id}`, seq: Number(id.slice(1)) });
const ROOM_PAGES = {
  "101": { messages: [message("m8"), message("m9")], earlier: 50,
    images: { m9: { path: "/i/9" } }, people: { m9: { label: "Kite" } } },
  "50": { messages: [message("m5"), message("m6"), message("m7"), message("m8")], earlier: 10,
    images: { m5: { path: "/i/5" } }, people: {} },
  "10": { messages: [message("m1"), message("m2")], earlier: null, images: {}, people: { m1: { label: "Moss" } } },
};
const roomServer = {
  "/api/room/history": query => {
    const page = ROOM_PAGES[query.before];
    assert.ok(page, `the test has no room page before ${query.before}`);
    return Promise.resolve(page);
  },
};
const desk = { id: "desk", kind: "room" };

// --- One search at a time ---

test("one ask names its text and its chat, and shows busy, done and failed", async () => {
  const { searcher } = await find();
  const shown = [];
  const { ask } = searcher(state => shown.push(state));
  await withServer({ "/api/search": answer() }, async asked => {
    await ask(WORD);
    assert.deepEqual(asked, [`/api/search?q=${WORD}`], "no chat word when the search is over every chat");
    assert.deepEqual(shown, [busy(WORD), done(WORD)]);
    // One chat by its ID. An ID that holds `&` and `#` stays one value, and the page is told the ID as it is.
    shown.length = 0;
    await ask(WORD, "a&b#c");
    assert.deepEqual(asked.at(-1), `/api/search?q=${WORD}&chat=a%26b%23c`);
    assert.deepEqual(shown, [busy(WORD, "a&b#c"), done(WORD, hits(), false, [], "a&b#c")]);
  });
  // A refusal that is neither a 422 nor a 429 is a failure of the search; the next test names its words.
  await withServer({ "/api/search": { status: 500, error: "boom" } }, async () => {
    shown.length = 0;
    await ask(WORD);
    assert.deepEqual(shown, [busy(WORD), failed(WORD, "Search failed. Try again.")]);
  });
  // An answer that holds none of the four words shows a search with no hit, no chat left unread and no seven-day end.
  await withServer({ "/api/search": {} }, async () => {
    shown.length = 0;
    await ask(WORD);
    assert.deepEqual(shown, [busy(WORD), done(WORD, [], false, [])]);
  });
  // Chats whose walk ended at the seven days pass through to the page.
  await withServer({ "/api/search": answer(hits(), false, [], ["alpha"]) }, async () => {
    shown.length = 0;
    await ask(WORD);
    assert.deepEqual(shown, [busy(WORD), done(WORD, hits(), false, [], null, ["alpha"])]);
  });
});

test("three texts typed fast give two requests, and only the newest answer is shown", async () => {
  const { searcher } = await find();
  // The first request waits for the test, so all three asks happen while it is on its way.
  let endFirst;
  const held = new Promise(resolve => { endFirst = resolve; });
  const table = { "/api/search": (query, count) => (count === 1 ? held : Promise.resolve(answer(hits("e2")))) };
  await withServer(table, async asked => {
    const shown = [];
    const { ask } = searcher(state => shown.push(state));
    ask("one");
    ask("two");
    ask("three");
    await flush();
    assert.deepEqual(asked, [`/api/search?q=one`], "the second and the third text wait for the first");
    assert.deepEqual(shown, [busy("one")]);
    // The first request ends with a newer text waiting, so its answer is not shown.
    endFirst(answer(hits("e1")));
    await flush();
    assert.deepEqual(asked, [`/api/search?q=one`, `/api/search?q=three`], "only the newest waiting text goes out");
    assert.deepEqual(shown, [busy("one"), busy("three"), done("three", hits("e2"))]);
  });
  // Four texts typed fast leave one ask behind: the three that waited are the newest one alone.
  await withServer({ "/api/search": () => Promise.resolve(answer()) }, async asked => {
    const shown = [];
    const { ask } = searcher(state => shown.push(state));
    for (const text of ["one", "two", "three", "four"]) ask(text);
    await flush();
    assert.deepEqual(asked, [`/api/search?q=one`, `/api/search?q=four`]);
    assert.deepEqual(shown, [busy("one"), busy("four"), done("four")]);
  });
});

test("a text that cannot be searched sends nothing, and the answer of an older text is not shown", async () => {
  const { searcher } = await find();
  await withServer({ "/api/search": () => Promise.resolve(answer()) }, async asked => {
    const shown = [];
    const { ask } = searcher(state => shown.push(state));
    // The spaces are tidied before the count, and the count is of characters as Python counts a str: one emoji is one
    // character and not two UTF-16 units.
    const FACE = "😀";
    const LONG = "x".repeat(101);
    const SMALL = ["", "   ", "\t\n", "q", "  q  ", FACE];
    const BIG = [LONG, `  ${LONG}  `, FACE.repeat(101)];
    for (const text of [...SMALL, ...BIG]) {
      ask(text);
      assert.deepEqual(shown.at(-1), idle(text), JSON.stringify(text));
    }
    assert.deepEqual(asked, [], "a text that cannot be searched costs no request");
    // A text that never came is no text either: it shows idle and costs no request.
    ask();
    assert.deepEqual(shown.at(-1), idle(undefined));
    // Two characters and one hundred are searched, and a run of whitespace inside the text is no reason to stop.
    const SEARCHABLE = ["qu", FACE.repeat(100), "  ab\t\ncd  "];
    for (const text of SEARCHABLE) {
      await ask(text);
      assert.equal(shown.at(-1).state, "done", JSON.stringify(text));
    }
    assert.deepEqual(asked.map(queryOf).map(({ q }) => q), SEARCHABLE,
      "the text goes as it was typed; the server tidies it");
    // The answer of a text that is on its way is dropped when the text became too short.
    shown.length = 0;
    ask("hello there");
    ask("x");
    await flush();
    assert.deepEqual(shown, [busy("hello there"), idle("x")], "the answer of the older text is not shown");
    assert.equal(asked.length, 4, "only the first of the two went out");
  });
});

test("a refusal gives its words, and a 429 waits and asks the same text again", async t => {
  const { searcher } = await find();
  t.mock.timers.enable({ apis: ["setTimeout"] });
  // (what the server answers, the words of the failure). Only a 422 names the text; every other status is the same.
  const CASES = [
    [{ status: 422, error: "Search for 2 to 100 characters." }, "Search for 2 to 100 characters."],
    [{ status: 404, error: "Unknown chat" }, "Search failed. Try again."],
    [{ status: 401, error: "Open a one-time Parlor Room link" }, "Search failed. Try again."],
    [{ status: 500 }, "Search failed. Try again."],
  ];
  for (const [one, words] of CASES) {
    await withServer({ "/api/search": one }, async () => {
      const shown = [];
      const { ask } = searcher(state => shown.push(state));
      await ask(WORD);
      assert.deepEqual(shown, [busy(WORD), failed(WORD, words)]);
    });
  }
  const told = (retry_after = 2) => ({ status: 429, error: "search_busy", retry_after });
  // Two 429s and then an answer: the same text goes out three times, the waits are the seconds of the server, and
  // the state stays busy all the while.
  const three = [told(2), told(2), answer()];
  await withServer({ "/api/search": (query, count) => Promise.resolve(three[count - 1] ?? answer()) }, async asked => {
    const shown = [];
    const { ask } = searcher(state => shown.push(state));
    ask(WORD);
    await flush();
    assert.deepEqual(asked, [`/api/search?q=${WORD}`]);
    assert.deepEqual(shown, [busy(WORD)], "a 429 is no failure: the state stays busy");
    t.mock.timers.tick(1999);
    await flush();
    assert.equal(asked.length, 1, "the wait is not over before the seconds of the server");
    t.mock.timers.tick(1);
    await flush();
    assert.deepEqual(asked, [`/api/search?q=${WORD}`, `/api/search?q=${WORD}`], "the same text goes out again");
    assert.deepEqual(shown, [busy(WORD)]);
    t.mock.timers.tick(2000);
    await flush();
    assert.equal(asked.length, 3);
    assert.deepEqual(shown.at(-1), done(WORD));
  });
  // A wait that is no positive number is one second: zero, a negative number, none at all, and a text.
  for (const value of [0, -1, null, "2"]) {
    const once = (query, count) => Promise.resolve(count === 1 ? told(value) : answer());
    await withServer({ "/api/search": once }, async asked => {
      const shown = [];
      const { ask } = searcher(state => shown.push(state));
      ask(WORD);
      await flush();
      t.mock.timers.tick(999);
      await flush();
      assert.equal(asked.length, 1, `${JSON.stringify(value)} is no positive number, so the wait is one second`);
      t.mock.timers.tick(1);
      await flush();
      assert.deepEqual(shown.at(-1), done(WORD));
    });
  }
  // A newer text during the wait: the older text is not asked again, and the newer one goes out.
  const waiting = { "/api/search": (query, count) => Promise.resolve(count === 1 ? told(2) : answer(hits(query.q))) };
  await withServer(waiting, async asked => {
    const shown = [];
    const { ask } = searcher(state => shown.push(state));
    ask(WORD);
    await flush();
    ask("another text");
    t.mock.timers.tick(2000);
    await flush();
    assert.deepEqual(asked, [`/api/search?q=${WORD}`, "/api/search?q=another+text"],
      "the older text is not asked again");
    assert.deepEqual(shown, [busy(WORD), busy("another text"), done("another text", hits("another text"))]);
  });
  // Five asks again are the most. The server is still busy after them, so the search fails.
  await withServer({ "/api/search": told(1) }, async asked => {
    const shown = [];
    const { ask } = searcher(state => shown.push(state));
    ask(WORD);
    for (let index = 0; index < 6; index += 1) {
      t.mock.timers.tick(1000);
      await flush();
    }
    assert.equal(asked.length, 6, "one ask and five asks again");
    assert.equal(shown.filter(state => state.state === "busy").length, 1, "the state stays busy through the waits");
    assert.deepEqual(shown.at(-1), failed(WORD, "Search failed. Try again."));
  });
});

// --- A connection that stalls ---

test("a stalled request ends at its deadline, the next one is answered, and a late answer changes nothing", async t => {
  const { around, searcher, DEADLINE_MS } = await find();
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const words = "Search failed. Try again.";
  const openHit = shown => around(alpha, { id: "e9", at: "100" }, { generation: "g1" })
    .then(page => shown.push(page), () => shown.push("failed"));
  const search = shown => searcher(state => shown.push(state)).ask;
  const LATE_PAGE = { events: [event("late"), event("e9")], earlier: null };
  // (the case, the path, what starts it, what the deadline shows, what a retry shows after that, the late answer).
  // `start` gives the function that tries again, or null when a newer text goes out by itself.
  const CASES = [
    ["a query alone", "/api/search", shown => {
      const ask = search(shown);
      ask(WORD);
      return () => ask(WORD);
    }, [busy(WORD), failed(WORD, words)], [busy(WORD), done(WORD, hits(WORD))], answer(hits("late"))],
    ["a query with a newer one", "/api/search", shown => {
      const ask = search(shown);
      ask(WORD);
      ask("newer text");
      return null;
    }, [busy(WORD), busy("newer text"), done("newer text", hits("newer text"))], [], answer(hits("late"))],
    ["a page of history", "/api/history", shown => {
      openHit(shown);
      return () => openHit(shown);
    }, ["failed"], [SESSION_PAGES["100"]], LATE_PAGE],
  ];
  for (const [name, url, start, ended, retried, late] of CASES) {
    for (const part of ["no answer", "no body"]) {
      const label = `${name}, ${part}`;
      let release;
      const held = new Promise(resolve => { release = resolve; });
      const good = query => (url === "/api/search" ? answer(hits(query.q)) : SESSION_PAGES[query.before]);
      const stalled = part === "no body" ? { body: held } : held;
      await withServer({ [url]: (query, count) => (count === 1 ? stalled : good(query)) }, async (asked, signals) => {
        const shown = [];
        const again = start(shown);
        await flush();
        t.mock.timers.tick(DEADLINE_MS - 1);
        await flush();
        assert.equal(asked.length, 1, `${label}: nothing ends before the deadline`);
        assert.equal(signals[0].aborted, false, label);
        t.mock.timers.tick(1);
        await flush();
        assert.deepEqual(shown, ended, label);
        assert.equal(signals[0].aborted, true, `${label}: the connection is let go`);
        await again?.();
        await flush();
        const visible = [...ended, ...retried];
        assert.deepEqual(shown, visible, `${label}: the next request is answered`);
        assert.equal(asked.length, 2, label);
        release(late);
        await flush();
        assert.deepEqual(shown, visible, `${label}: the late answer is dropped`);
      });
    }
  }
});

// --- The messages around a hit ---

test("the pages around a hit of a session are joined oldest first, each event once", async () => {
  const { around } = await find();
  await withServer(sessionServer, async asked => {
    // A hit on the first page that was read, and the `before` of the page below it.
    assert.deepEqual(await around(alpha, { id: "e9", at: "100" }, { generation: "g1" }),
      { events: [event("e8"), event("e9")], earlier: "50", week: false });
    assert.deepEqual(asked, ["/api/history?session=alpha&generation=g1&before=100"]);
    // A hit on the second page: the page above it is read too, and `earlier` is the one of the oldest page loaded.
    asked.length = 0;
    assert.deepEqual(await around(alpha, { id: "e7", at: "100" }, { generation: "g1" }),
      { events: [event("e4"), event("e5"), event("e6"), event("e7"), event("e8"), event("e9")], earlier: "10", week: false });
    assert.deepEqual(asked, ["/api/history?session=alpha&generation=g1&before=100",
      "/api/history?session=alpha&generation=g1&before=50"]);
    // A hit on the third page: every page down to the beginning is read and joined.
    asked.length = 0;
    assert.deepEqual(await around(alpha, { id: "e2", at: "100" }, { generation: "g1" }),
      { events: ["e1", "e2", "e3", "e4", "e5", "e6", "e7", "e8", "e9"].map(event), earlier: null, week: false });
    // `at` is null: the walk begins where the messages that the page holds begin.
    asked.length = 0;
    assert.deepEqual(await around(alpha, { id: "e6", at: null }, { generation: "g1", earlier: "50" }),
      { events: [event("e4"), event("e5"), event("e6"), event("e7")], earlier: "10", week: false });
    assert.deepEqual(asked, ["/api/history?session=alpha&generation=g1&before=50"]);
    // No `at` and no `earlier`: there is no place to begin, so nothing is asked.
    asked.length = 0;
    assert.equal(await around(alpha, { id: "e9", at: null }, { generation: "g1", earlier: null }), null);
    assert.deepEqual(asked, []);
  });
  // When the oldest loaded page ended at the seven days, the window keeps that flag.
  await withServer({ "/api/history": () => Promise.resolve({ events: [event("e1")], earlier: null, week: true }) },
    async () => {
      assert.deepEqual(await around(alpha, { id: "e1", at: "10" }, { generation: "g1" }),
        { events: [event("e1")], earlier: null, week: true });
    });
});

test("the pages around a hit of a room join their messages, pictures and people", async () => {
  const { around } = await find();
  await withServer(roomServer, async asked => {
    // A hit on the first page. A room page asks for the room and the cursor alone: no generation.
    assert.deepEqual(await around(desk, { id: "m9", at: "101" }, { earlier: null }), {
      messages: [message("m8"), message("m9")], earlier: 50,
      images: { m9: { path: "/i/9" } }, people: { m9: { label: "Kite" } },
    });
    assert.deepEqual(asked, ["/api/room/history?room=desk&before=101"]);
    // A hit on the second page: the message that both pages hold comes once, and the records are merged.
    asked.length = 0;
    assert.deepEqual(await around(desk, { id: "m6", at: "101" }, {}), {
      messages: [message("m5"), message("m6"), message("m7"), message("m8"), message("m9")], earlier: 10,
      images: { m5: { path: "/i/5" }, m9: { path: "/i/9" } }, people: { m9: { label: "Kite" } },
    });
    assert.deepEqual(asked, ["/api/room/history?room=desk&before=101", "/api/room/history?room=desk&before=50"]);
    // `at` is null: the walk begins at the `earlier` of the page.
    asked.length = 0;
    assert.deepEqual(await around(desk, { id: "m2", at: null }, { earlier: 10 }), {
      messages: [message("m1"), message("m2")], earlier: null, images: {}, people: { m1: { label: "Moss" } },
    });
    assert.deepEqual(asked, ["/api/room/history?room=desk&before=10"]);
  });
  // A key that the two pages both name comes from the newer page, as joinPage of the room feed does.
  const newerPage = { messages: [message("m9")], earlier: 50, people: {},
    images: { m9: { path: "/i/9" }, m8: { path: "/i/8-new" } } };
  const olderPage = { messages: [message("m8")], earlier: null, people: {},
    images: { m8: { path: "/i/8-old" } } };
  await withServer({ "/api/room/history": query => Promise.resolve(query.before === "101" ? newerPage : olderPage) },
    async asked => {
      // The hit stands on the page below the one that names it, so both are read and joined.
      assert.deepEqual(await around(desk, { id: "m8", at: "101" }, {}), {
        messages: [message("m8"), message("m9")], earlier: null,
        images: { m8: { path: "/i/8-new" }, m9: { path: "/i/9" } }, people: {},
      });
      assert.deepEqual(asked.map(address => queryOf(address).before), ["101", "50"]);
    });
});

test("a hit that no page holds gives null, four pages are the most, and an error goes to the caller", async () => {
  const { around } = await find();
  // The chat no longer holds the message: every page down to the beginning is read, and then null.
  await withServer(sessionServer, async asked => {
    assert.equal(await around(alpha, { id: "gone", at: "100" }, { generation: "g1" }), null);
    assert.deepEqual(asked.map(address => queryOf(address).before), ["100", "50", "10"]);
  });
  await withServer(roomServer, async asked => {
    assert.equal(await around(desk, { id: "gone", at: "101" }, {}), null);
    assert.deepEqual(asked.map(address => queryOf(address).before), ["101", "50", "10"]);
  });
  // An `earlier` that is the same again is no page below this one, so the walk ends after the one page.
  await withServer({ "/api/history": () => Promise.resolve({ events: [event("e1")], earlier: "7" }) }, async asked => {
    assert.equal(await around(alpha, { id: "gone", at: "7" }, { generation: "g1" }), null);
    assert.deepEqual(asked, ["/api/history?session=alpha&generation=g1&before=7"], "the page is read once");
  });
  // Four pages are the most: a chat that keeps going gives null after the fourth.
  const going = query => ({ events: [event("old")], earlier: String(Number(query.before) - 1) });
  await withServer({ "/api/history": query => Promise.resolve(going(query)) }, async asked => {
    assert.equal(await around(alpha, { id: "gone", at: "100" }, { generation: "g1" }), null);
    assert.deepEqual(asked.map(address => queryOf(address).before), ["100", "99", "98", "97"]);
  });
  // A page that holds no list of its own is an empty page, and the walk goes on below it.
  const bare = query => (query.before === "100" ? { earlier: "50" } : SESSION_PAGES[query.before]);
  await withServer({ "/api/history": query => Promise.resolve(bare(query)) }, async asked => {
    assert.deepEqual(await around(alpha, { id: "e7", at: "100" }, { generation: "g1" }),
      { events: [event("e4"), event("e5"), event("e6"), event("e7")], earlier: "10", week: false });
    assert.deepEqual(asked.map(address => queryOf(address).before), ["100", "50"]);
  });
  // An error of a page goes to the caller and is not turned into null.
  const broken = () => Promise.reject(Object.assign(new Error("Refresh the conversation"), { status: 409 }));
  await withServer({ "/api/history": broken }, async () => {
    await assert.rejects(around(alpha, { id: "e9", at: "100" }, { generation: "g1" }), { status: 409 });
  });
});
