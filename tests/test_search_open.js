// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// A chosen search result opens its chat at the message. All names and words are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
// The harness starts the browser. Required here too: CI tells the browser tests by this word (checks.yml).
require("playwright");
const { fixture, found, hit, withPage } = require("./search_harness.js");

const at = 1797724800;
const event = (id, more = {}) => ({ id, kind: "message", role: "assistant", text: `${id} on the water. `.repeat(6), timestamp: at, ...more });
const many = (prefix, count = 12) => Array.from({ length: count }, (_, index) => event(`${prefix}-${index}`));
const LIVE = many("live");
const snapshot = (more = {}) => ({ status: "Connected", send: true, generation: "one", pending: [], events: LIVE, earlier: 30, ...more });
const PAGES = { 30: { events: many("old"), earlier: 10 }, 10: { events: many("older"), earlier: null } };

const message = (seq, more = {}) => ({ id: `m${seq}`, seq, kind: "message", role: "assistant", sender_id: "claude-a", mentions: [],
  text: `m${seq} on the water. `.repeat(6), timestamp: at, ...more });
const lines = (from, count = 12) => Array.from({ length: count }, (_, index) => message(from + index));
const room = (more = {}) => ({ ...fixture, earlier: 100, images: {}, people: {}, messages: lines(100), ...more });
const ROOM_PAGES = { 60: { messages: lines(50, 10), earlier: 50, images: {}, people: {} },
  50: { messages: lines(20, 10), earlier: null, images: {}, people: {} },
  40: { messages: [...lines(30, 8), message(38, { id: "note-old", kind: "note" }), ...lines(39, 8)], earlier: null, images: {}, people: {} } };

const send = (page, value) => page.evaluate(data => window.testStream.dispatchEvent(new MessageEvent("snapshot", { data })), JSON.stringify(value));
// The found words of each hit are its ID, so a test can name the result it presses.
const results = () => found([hit("demo", "live-2"), hit("demo", "old-5"), hit("demo", "gone", { at: 30 }), hit("demo", "step-b"),
  hit("desk", "m55", { at: "60" }), hit("desk", "m104", { at: null }),
  hit("desk", "note-new", { at: null }), hit("desk", "note-old", { at: "40" })].map(item => ({ ...item, match: item.id })));

// A page with the live chat shown. `held` delays the history, `fails` refuses it, and `asked` holds every history request.
async function opened(run, { kind = "demo", data, width = 1280, ...options } = {}) {
  const asked = [];
  const history = { held: null, fails: false };
  await withPage(async (page, tools) => {
    await page.waitForFunction(() => window.testStream);
    await send(page, data ?? (kind === "desk" ? room() : snapshot()));
    await page.locator(".message").nth(5).waitFor();
    await run(page, { ...tools, asked, history });
  }, {
    ...options, width, hash: `#s=${kind}`, answer: results,
    serve: async (pathname, params) => {
      if (pathname === "/api/send") return { ok: true };
      if (pathname !== "/api/history" && pathname !== "/api/room/history") return null;
      asked.push(Object.fromEntries(params));
      await history.held;
      if (history.fails) return { status: 500 };
      const pages = pathname === "/api/history" ? PAGES : ROOM_PAGES;
      return pages[params.get("before")] ?? { events: [], messages: [], earlier: null };
    },
  });
}

const place = (page, width) => page.locator(width < 700 ? "#drawer-search" : "#rail-search");
async function choose(page, id, width = 1280) {
  if (width < 700) await page.locator("#open-sessions").click();
  const search = place(page, width);
  if (!await search.locator("input").inputValue()) await search.locator("input").fill("on the water");
  await search.locator(".search-result").filter({ has: page.locator("mark", { hasText: new RegExp(`^${id}$`) }) }).click();
}
const HELD = () => { let release; const held = new Promise(done => { release = done; }); return { held, release }; };
const marked = (page, id) => page.waitForFunction(wanted => {
  const node = document.querySelector("[data-found]");
  return (node?.dataset.messageId ?? node?.dataset.activityId) === wanted && document.activeElement === node;
}, id);
const inView = page => page.locator("[data-found]").evaluate(node => {
  const box = (node.closest(".feed") ?? document.getElementById("history")).getBoundingClientRect();
  const own = node.getBoundingClientRect();
  return own.top >= box.top - 1 && own.bottom <= box.bottom + 1 && Math.abs((own.top + own.bottom) / 2 - (box.top + box.bottom) / 2);
});
const ids = (page, selector) => page.locator(`${selector} .message`).evaluateAll(nodes => nodes.map(node => node.dataset.messageId));
const fromEnd = (page, selector) => page.locator(selector).evaluate(node => node.scrollHeight - node.scrollTop - node.clientHeight);
const notice = (page, words) => page.waitForFunction(text => document.getElementById("notice").textContent === text, words);
const settle = () => new Promise(done => setTimeout(done, 500));
test("a held message is shown, marked and focused with no request, and the mail closes", async () => {
  await opened(async (page, { asked }) => {
    await page.evaluate(async () => (await import("/core/view.js")).openView("mail"));
    await choose(page, "live-2");
    await marked(page, "live-2");
    assert.notEqual(await inView(page), false);
    assert.ok(await inView(page) < 200);
    assert.equal(await page.evaluate(async () => (await import("/core/store.js")).getState()["ui.view"]), null);
    assert.ok(await page.locator("[data-found]").evaluate(node => parseFloat(getComputedStyle(node).outlineWidth) >= 3
      && getComputedStyle(node).outlineStyle === "solid"), "the mark is a shape");
    assert.equal(asked.length, 0);
    assert.equal(await page.locator(".newest").count(), 0);
  });
});

test("an older message is shown in a window, which loads earlier and leads back to the newest", async () => {
  await opened(async (page, { asked }) => {
    await page.locator("#message").fill("a draft");
    await choose(page, "old-5");
    await marked(page, "old-5");
    assert.deepEqual(await ids(page, "#events"), PAGES[30].events.map(item => item.id));
    assert.deepEqual(asked.map(item => [item.generation, item.before]), [["one", "30"]]);
    await page.locator(".load-earlier").click();
    await page.locator('[data-message-id="older-0"]').waitFor();
    assert.equal(await page.locator('[data-message-id="old-5"][data-found][tabindex="-1"]').count(), 1, "the mark stays");
    assert.equal((await ids(page, "#events")).length, 24);
    assert.equal(await page.locator(".load-earlier").count(), 0);
    await page.getByRole("button", { name: "Newest messages" }).click();
    assert.deepEqual(await ids(page, "#events"), LIVE.map(item => item.id));
    assert.ok(await fromEnd(page, "#history") < 4);
    assert.equal(await page.locator("#message").inputValue(), "a draft");
    assert.equal(await page.locator(".newest").count(), 0);
  });
});

test("live data under a window does not draw, move or replace it, and no working line stands in it", async () => {
  await opened(async page => {
    await choose(page, "old-5");
    await marked(page, "old-5");
    const before = await page.locator("#history").evaluate(node => { window.kept = document.querySelector("[data-found]"); return node.scrollTop; });
    await send(page, snapshot({ events: [...LIVE, event("arrived"), event("tool", { kind: "tool", role: "system", summary: "Bash" })],
      controls: { active: true }, status: "Working", turn_started_at: at }));
    await settle();
    assert.equal(await page.evaluate(() => window.kept.isConnected), true);
    assert.equal(await page.locator("#history").evaluate(node => node.scrollTop), before);
    assert.deepEqual(await ids(page, "#events"), PAGES[30].events.map(item => item.id));
    assert.equal(await page.locator(".activity[data-live]").count(), 0);
    assert.ok(await page.locator("#session-status").evaluate(node => node.classList.contains("visually-hidden")));
    await page.getByRole("button", { name: "Newest messages" }).click();
    assert.equal(await page.locator('[data-message-id="arrived"]').count(), 1);
  });
});

test("a new generation, a sent message and another chat each end the window", async () => {
  await opened(async page => {
    const gone = () => page.waitForFunction(() => !document.querySelector(".newest") && !document.querySelector('[data-message-id="old-5"]'));
    await choose(page, "old-5");
    await marked(page, "old-5");
    await send(page, snapshot({ generation: "two" }));
    await gone();
    await choose(page, "old-5");
    await marked(page, "old-5");
    await page.locator("#message").fill("hello there");
    await page.locator("#send").click();
    await gone();
    assert.match(await page.locator("#events .message").last().textContent(), /hello there/);
    assert.ok(await fromEnd(page, "#history") < 4);
    await choose(page, "old-5");
    await marked(page, "old-5");
    assert.equal(await page.locator("#events").getByText("hello there").count(), 0, "no outbox row in a window");
    await page.evaluate(() => { location.hash = "s=other"; });
    await page.evaluate(() => { location.hash = "s=demo"; });
    await gone();
    assert.equal(await page.locator('[data-message-id="live-2"]').count(), 1);
  });
});

test("an answer that comes after another chat, a new generation or a sent message is dropped", async () => {
  const ends = {
    chat: async page => page.evaluate(() => { location.hash = "s=other"; }),
    generation: page => send(page, snapshot({ generation: "two" })),
    sent: async page => { await page.locator("#message").fill("hello there"); await page.locator("#send").click(); },
  };
  for (const [name, end] of Object.entries(ends)) {
    await opened(async (page, { asked, history }) => {
      const { held, release } = HELD();
      history.held = held;
      await choose(page, "old-5");
      await notice(page, "Loading message…");
      assert.equal(asked.length, 1, name);
      await end(page);
      release();
      await settle();
      assert.equal(await page.locator('.newest, [data-message-id="old-5"], [data-found]').count(), 0, name);
      assert.notEqual(await page.locator("#notice").textContent(), "Loading message…", name);
    });
  }
});

test("a message that is gone, and a request that fails, leave the chat at its end with a notice", async () => {
  await opened(async (page, { history }) => {
    await page.locator("#history").evaluate(node => { node.scrollTop = 0; });
    await choose(page, "gone");
    await notice(page, "This message is not in the chat any more.");
    await settle();
    assert.ok(await fromEnd(page, "#history") < 4);
    history.fails = true;
    await choose(page, "old-5");
    await notice(page, "Could not load the message. Try again.");
    assert.equal(await page.locator(".newest, [data-found]").count(), 0);
  });
});

test("a history request that stalls says so, the hit opens on a retry, and the late answer changes nothing", async () => {
  // (the chat, the hit, its list, where the notice stands).
  const CASES = [["demo", "old-5", "#events", "#notice"], ["desk", "m55", ".feed", ".found-note"]];
  for (const [kind, id, list, line] of CASES) {
    await opened(async (page, { asked, history }) => {
      // The search has the same deadline, so its answer is here before the clock of the page changes.
      await place(page, 1280).locator("input").fill("on the water");
      await place(page, 1280).locator(".search-result").first().waitFor();
      // The deadline of the first history request comes after one second, and every other timer keeps its time.
      await page.evaluate(async () => {
        const { DEADLINE_MS } = await import("/search/find.js");
        const timer = window.setTimeout.bind(window);
        let first = true;
        window.setTimeout = (done, ms, ...rest) => {
          const short = first && ms === DEADLINE_MS;
          if (short) first = false;
          return timer(done, short ? 1000 : ms, ...rest);
        };
      });
      const { held, release } = HELD();
      history.held = held;
      await choose(page, id);
      for (const words of ["Loading message…", "Could not load the message. Try again."]) {
        await page.locator(line, { hasText: words }).waitFor({ state: "attached" });
      }
      assert.equal(await page.locator(".newest, [data-found]").count(), 0, kind);
      history.held = null;
      await choose(page, id);
      await marked(page, id);
      assert.equal(asked.length, 2, kind);
      const shown = await ids(page, list);
      release();
      await settle();
      assert.deepEqual(await ids(page, list), shown, kind);
      await marked(page, id);
      assert.equal(await page.locator(line, { hasText: "Could not load the message." }).count(), 0, kind);
    }, { kind });
  }
});

test("a message in a closed line of steps opens the line", async () => {
  const step = id => event(id, { kind: "tool", role: "system", text: id, summary: "Bash", call_id: id });
  await opened(async page => {
    assert.equal(await page.locator("details.activity").evaluate(node => node.open), false);
    await choose(page, "step-b");
    await marked(page, "step-b");
    assert.equal(await page.locator("details.activity").evaluate(node => node.open), true);
    assert.notEqual(await inView(page), false);
  }, { data: snapshot({ events: [...LIVE, step("step-a"), step("step-b")] }) });
});

test("on a phone, for a person who only reads, the drawer closes and the message keeps the focus", async () => {
  const me = { account: "wren", label: "Wren", role: "viewer", capabilities: ["read"], mail: [], devices: [] };
  await opened(async page => {
    for (const id of ["live-2", "old-5"]) {
      await choose(page, id, 390);
      await page.locator("#session-drawer[open]").waitFor({ state: "detached" });
      await marked(page, id);
      await settle();
      await marked(page, id);
      assert.notEqual(await inView(page), false);
    }
  }, { width: 390, me });
});

const seen = page => page.evaluate(() => JSON.parse(localStorage.getItem("parlor-room:room-seen:desk"))?.seq);

test("a room shows a window that marks nothing as seen and counts nothing, and leads back to the newest", async () => {
  await opened(async (page, { asked }) => {
    await page.waitForFunction(() => localStorage.getItem("parlor-room:room-seen:desk"));
    await choose(page, "m55");
    await marked(page, "m55");
    assert.deepEqual(asked, [{ room: "desk", before: "60" }]);
    assert.deepEqual(await ids(page, ".feed"), ROOM_PAGES[60].messages.map(item => item.id));
    const was = await seen(page);
    const top = await page.locator(".feed").evaluate(node => { window.kept = document.querySelector("[data-found]"); return node.scrollTop; });
    await send(page, room({ messages: [...lines(100), message(112)] }));
    await settle();
    assert.equal(await page.locator(".feed").evaluate(node => node.scrollTop), top);
    assert.equal(await page.evaluate(() => window.kept.isConnected), true);
    await page.locator(".feed").evaluate(node => { node.scrollTop = node.scrollHeight; });
    await settle();
    assert.equal(await seen(page), was);
    assert.equal(await page.getByRole("button", { name: /new message/ }).count(), 0);
    await page.getByRole("button", { name: "Earlier messages" }).click();
    await page.locator('[data-message-id="m20"]').waitFor();
    assert.equal((await ids(page, ".feed")).length, 20);
    await page.getByRole("button", { name: "Newest messages" }).click();
    await page.locator('[data-message-id="m112"]').waitFor();
    await settle();
    assert.ok(await fromEnd(page, ".feed") < 4);
    assert.equal(await seen(page), 112);
    assert.equal((await ids(page, ".feed")).length, 13);
  }, { kind: "desk" });
});

test("in a room a held message needs no request, and a sent message or a new generation ends a window", async () => {
  await opened(async (page, { asked }) => {
    await choose(page, "m104");
    await marked(page, "m104");
    assert.equal(asked.length, 0);
    const gone = () => page.waitForFunction(() => !document.querySelector(".newest") && !document.querySelector('[data-message-id="m55"]'));
    await choose(page, "m55");
    await marked(page, "m55");
    await page.locator(".room .composer textarea").fill("hello room");
    await page.locator(".room .composer textarea").press("Enter");
    await gone();
    await page.locator(".feed").getByText("hello room").waitFor();
    await choose(page, "m55");
    await marked(page, "m55");
    assert.equal(await page.locator(".feed").getByText("hello room").count(), 0, "no outbox row in a window");
    await send(page, room({ room_generation: "another" }));
    await gone();
  }, { kind: "desk" });
});

test("in a room a failed request and a late answer are handled", async () => {
  await opened(async (page, { history }) => {
    history.fails = true;
    await choose(page, "m55");
    await page.locator(".found-note", { hasText: "Could not load the message. Try again." }).waitFor();
    history.fails = false;
    const { held, release } = HELD();
    history.held = held;
    await choose(page, "m55");
    await page.locator(".found-note", { hasText: "Loading message…" }).waitFor();
    await page.evaluate(() => { location.hash = "s=other"; });
    release();
    await settle();
    await page.evaluate(() => { location.hash = "s=desk"; });
    await send(page, room());
    await page.locator('[data-message-id="m111"]').waitFor();
    assert.equal(await page.locator('.newest, .found-note, [data-message-id="m55"]').count(), 0);
  }, { kind: "desk" });
});

test("a refused page takes the window and its parts with it", async () => {
  for (const [kind, id] of [["demo", "old-5"], ["desk", "m55"]]) {
    await opened(async (page, { site }) => {
      await choose(page, id);
      await marked(page, id);
      site.refused = true;
      // The list is read again when the side menu comes back.
      await page.locator("#open-sessions").click();
      await page.locator("#open-sessions").click();
      await page.locator("#rail-search input").waitFor({ state: "detached" });
      await settle();
      assert.equal(await page.locator(`.newest, [data-message-id="${id}"]`).count(), 0);
      assert.deepEqual(await page.evaluate(async () => (await import("/core/store.js")).getState()["ui.room-feed"].found), {});
    }, { kind });
  }
});

test("a row that is built again keeps the mark and the focus", async () => {
  const step = id => event(id, { kind: "tool", role: "system", text: id, summary: "Bash", call_id: id });
  const events = [...LIVE, step("step-a"), step("step-b")];
  await opened(async page => {
    for (const id of ["live-2", "step-b"]) {
      await choose(page, id);
      await marked(page, id);
      await page.evaluate(() => { window.kept = document.querySelector("[data-found]"); });
      // A change of the first row is no append, so every row is built again.
      await send(page, snapshot({ events: [event("live-0", { text: `changed for ${id}` }), ...events.slice(1)] }));
      await page.locator("#events").getByText(`changed for ${id}`).waitFor();
      assert.equal(await page.evaluate(() => window.kept.isConnected), false, "the row is new");
      await marked(page, id);
      assert.equal(await page.locator("[data-found]").count(), 1);
    }
  }, { data: snapshot({ events }) });
});

test("a line that stood before a result was opened comes back", async () => {
  const before = "Could not stop. It still works.";
  await opened(async (page, { history }) => {
    await page.evaluate(async text => {
      (await import("/core/store.js")).getState().chats.demo.feedback = { text, error: true };
    }, before);
    await send(page, snapshot());
    await notice(page, before);
    const { held, release } = HELD();
    history.held = held;
    await choose(page, "old-5");
    await notice(page, "Loading message…");
    release();
    await marked(page, "old-5");
    await notice(page, before);
    await choose(page, "gone");
    await notice(page, "This message is not in the chat any more.");
    await choose(page, "live-2");
    await marked(page, "live-2");
    await notice(page, before);
    await choose(page, "gone");
    await notice(page, "This message is not in the chat any more.");
    await page.evaluate(() => { location.hash = "s=other"; });
    await page.evaluate(() => { location.hash = "s=demo"; });
    await send(page, snapshot());
    await notice(page, before);
  });
});

test("a note of a room is found, marked and focused, held and in a window", async () => {
  await opened(async (page, { asked }) => {
    await choose(page, "note-new");
    await marked(page, "note-new");
    assert.equal(asked.length, 0);
    assert.notEqual(await inView(page), false);
    await choose(page, "note-old");
    await marked(page, "note-old");
    assert.equal(asked.length, 1);
    assert.equal(await page.locator('[data-message-id="note-old"][data-note]').count(), 1);
    assert.notEqual(await inView(page), false);
  }, { kind: "desk", data: room({ messages: [...lines(100), message(112, { id: "note-new", kind: "note" })] }) });
});

test("the loading line never comes after the last word of a load, also when the rows are slow to draw", async () => {
  await opened(async (page, { history }) => {
    // Two frames, which the page waits for before it goes to a row, now take longer than a load must to say so.
    await page.evaluate(() => {
      const frame = window.requestAnimationFrame.bind(window);
      window.requestAnimationFrame = done => setTimeout(() => frame(done), 250);
    });
    await choose(page, "live-2");
    await marked(page, "live-2");
    await settle();
    assert.notEqual(await page.locator("#notice").textContent(), "Loading message…", "a held message");
    history.fails = true;
    await choose(page, "old-5");
    await notice(page, "Could not load the message. Try again.");
    await settle();
    await settle();
    assert.equal(await page.locator("#notice").textContent(), "Could not load the message. Try again.");
  });
});
