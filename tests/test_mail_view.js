// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The mail view. The three routes of docs/designs/card-172.md, section 7.3, are answered here, and no request leaves the
// test. The page has the security header of server.py. Every name and every mail is invented.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const policy = /"Content-Security-Policy", "([^"]+)"/.exec(
  fs.readFileSync(path.join(__dirname, "../parlor_room/server.py"), "utf8"))[1];
const sessions = [{ id: "rivet", label: "Rivet", provider: "claude", kind: "session", send: true },
  { id: "moss", label: "Moss", provider: "claude", kind: "session", send: true }];
const pairs = [{ id: "desk", label: "Desk", counts: { new: 3, completed: 12 }, refreshed_at: 1797724800 },
  { id: "shed", label: "Shed", counts: { new: 1, completed: null }, refreshed_at: 1797724800 }];
const person = (account, mail = pairs.map(({ id, label }) => ({ id, label }))) =>
  ({ account, label: "", role: "viewer", capabilities: ["read"], mail, devices: [] });

const row = (number, extra) => ({ id: `item-${number}`, title: `Note ${number}`, time: 1797724800 - number * 60, status: "new", ...extra });
const rows = (from, to) => Array.from({ length: to - from + 1 }, (_, index) => row(from + index));
const pause = ms => new Promise(resolve => { setTimeout(resolve, ms); });

// Not page.waitForFunction: the page's header can block the way it runs a check.
async function until(check, words) {
  for (const end = Date.now() + 5000; Date.now() < end; await pause(20)) if (await check()) return;
  assert.fail(`not in time: ${words}`);
}

// `list(query)` and `item(query)` give the answer of their route: its JSON, or { refused: status, error }.
async function withPage(run, { list = () => ({ rows: rows(1, 3) }), item = () => ({ ...row(1), body: "Hello" }),
  who = person("kite"), width = 1280 } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 740 } });
    const problems = [];
    const asked = [];
    page.on("pageerror", error => problems.push(error.message));
    page.on("console", entry => {
      if (/content security policy/i.test(entry.text())) problems.push(entry.text());
    });
    page.on("request", request => {
      if (!request.url().startsWith(`${origin}/`)) problems.push(`A request to ${request.url()}`);
    });
    await page.addInitScript(() => {
      window.streams = [];
      window.EventSource = class extends EventTarget {
        constructor(url) {
          super();
          Object.assign(this, { url, closed: false });
          window.streams.push(this);
        }

        close() { this.closed = true; }
      };
    });
    const answers = { "/api/mail": () => ({ pairs }), "/api/mail/list": list, "/api/mail/item": item };
    await page.route(`${origin}/**`, async route => {
      const { pathname, searchParams } = new URL(route.request().url());
      if (pathname === "/") {
        return route.fulfill({ path: path.join(web, "index.html"), contentType: "text/html",
          headers: { "Content-Security-Policy": policy } });
      }
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions } });
      if (pathname === "/api/me") return route.fulfill({ json: who });
      if (!answers[pathname]) return serveApp(route, pathname);
      const query = Object.fromEntries(searchParams);
      asked.push([pathname, query]);
      if (route.request().method() !== "GET") problems.push(`${route.request().method()} ${pathname}`);
      const answer = await answers[pathname](query);
      return route.fulfill(answer.refused ? { status: answer.refused, json: { error: answer.error } } : { json: answer })
        .catch(() => {}); // The page can be closed before a slow answer.
    });
    await page.goto(`${origin}/#s=rivet`);
    await until(() => page.evaluate(() => window.streams.length > 0), "the stream of the chat");
    const view = page.locator(".mail");
    const tools = {
      page, view, asked, titles: () => view.locator(".mail-row .mail-title").allTextContents(),
      button: name => view.getByRole("button", { name }), note: view.locator(".mail-note"),
      become: value => page.evaluate(async next => (await import("/core/me.js")).setMe(next), value),
      openStreams: () => page.evaluate(() => window.streams.filter(stream => !stream.closed).map(({ url }) => url)),
      focused: () => page.evaluate(() => document.activeElement.textContent.trim()),
      openMail: async () => {
        if (width <= 704) await page.locator("#open-sessions").click();
        await page.getByRole("button", { name: "Mail", exact: true }).click();
        await view.waitFor();
        await until(() => view.locator('[aria-busy="false"]').count(), "the first answer");
      },
    };
    await tools.become(who);
    await run(tools);
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
}

test("the entry stands only for a person with a mailbox, and the view goes with the last one", async () => {
  for (const width of [390, 1280]) {
    await withPage(async ({ page, become, view, openMail, openStreams, asked }) => {
      const entry = page.getByRole("button", { name: "Mail", exact: true });
      if (width <= 704) await page.locator("#open-sessions").click();
      assert.equal(await entry.count(), 0);
      assert.equal(asked.length, 0);
      if (width <= 704) await page.keyboard.press("Escape");
      await become(person("kite"));
      await openMail();
      assert.equal(await page.locator("#session-drawer").isVisible(), false);
      await become(person("kite", []));
      await view.waitFor({ state: "detached" });
      await until(async () => (await openStreams()).length === 1, "the chat connects again");
    }, { width, who: person("kite", []) });
  }
});

test("a slow answer for what was chosen before does not replace the present list", async () => {
  const titleOf = ({ pair, status, search = "" }) => `${pair} ${status} ${search}`;
  const cases = [
    ["search", ({ view }) => view.getByRole("searchbox").fill("old"), ({ view }) => view.getByRole("searchbox").fill("fresh"),
      "desk all old", "desk all fresh"],
    ["filter", ({ button }) => button(/^New$/).click(), ({ button }) => button(/^Completed$/).click(),
      "desk new ", "desk completed "],
    ["mailbox", ({ button }) => button(/^Shed/).click(), ({ button }) => button(/^Desk/).click(), "shed all ", "desk all "],
    ["person", ({ button }) => button(/^Shed/).click(), ({ become }) => become(person("scout")), "shed all ", "desk all "],
  ];
  for (const [name, first, second, slow, present] of cases) {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    let held = false;
    const list = async query => {
      const title = titleOf(query);
      if (title === slow) {
        held = true;
        await gate;
      }
      return { rows: [row(1, { title })] };
    };
    await withPage(async tools => {
      await tools.openMail();
      await first(tools);
      await until(() => held, `${name}: the slow request`);
      await second(tools);
      await until(async () => (await tools.titles()).join() === present, `${name}: the present list`);
      release();
      await pause(150);
      assert.deepEqual(await tools.titles(), [present], name);
    }, { list });
  }
});

test("fast typing asks once, for the last text", async () => {
  await withPage(async ({ view, asked, openMail, titles }) => {
    await openMail();
    const before = asked.length;
    await view.getByRole("searchbox").pressSequentially("kettle", { delay: 10 });
    await until(async () => (await titles()).join() === "kettle", "the answer");
    assert.deepEqual(asked.slice(before).map(([, { search }]) => search), ["kettle"]);
  }, { list: ({ search = "" }) => ({ rows: [row(1, { title: search })] }) });
});

test("a message pressed right after typing opens, and the list for the typed words comes after it", async () => {
  const cases = [
    ["read", { ...row(1), body: "Hello" }],
    ["refused", { refused: 503, error: "unavailable" }],
    ["empty", { refused: 503, error: "unavailable" }],
  ];
  for (const [name, answer] of cases) {
    await withPage(async ({ view, button, note, openMail, titles, asked }) => {
      await openMail();
      const before = asked.length;
      // Both in one step, so the wait of the search cannot end between them.
      await view.evaluate(node => {
        const field = node.querySelector('input[type="search"]');
        field.value = "kettle";
        field.dispatchEvent(new Event("input", { bubbles: true }));
        node.querySelector(".mail-row").click();
      });
      if (name === "read") await button("Back").click();
      if (name === "empty") {
        await note.getByText("No mail with this text.").waitFor({ timeout: 5000 });
        assert.deepEqual(await titles(), []);
      } else {
        await until(async () => (await titles()).join() === "Kettle", `${name}: the list for the typed words`);
      }
      assert.equal(/could not be read/.test(await note.textContent()), name !== "read", name);
      assert.deepEqual(asked.slice(before).map(([route, { search }]) => [route, search]),
        [["/api/mail/item", undefined], ["/api/mail/list", "kettle"]], name);
    }, {
      list: ({ search }) => ({ rows: search ? (name === "empty" ? [] : [row(1, { title: "Kettle" })]) : rows(1, 3) }),
      // Slower than the wait of the search.
      item: async () => { await pause(500); return answer; },
    });
  }
});

test("markup in a title and in a text is text", async () => {
  const title = '<img src="https://pictures.example.org/a.png" onerror="alert(1)"> **bold**';
  const body = `${title}\n<script>alert(1)</script>\n[a link](https://example.org/) https://example.org/ ![x](https://example.org/x.png)`;
  await withPage(async ({ view, openMail, titles }) => {
    await openMail();
    assert.deepEqual(await titles(), [title]);
    await view.locator(".mail-row").click();
    await view.getByRole("button", { name: "Back" }).waitFor();
    assert.equal(await view.getByRole("heading", { level: 2 }).textContent(), title);
    assert.equal(await view.locator(".mail-text").textContent(), body);
    assert.equal(await view.locator("img, a, script, strong, b, iframe, textarea").count(), 0);
  }, { list: () => ({ rows: [row(1, { title })] }), item: () => ({ ...row(1, { title }), body }) });
});

test("an empty, an incomplete and a failed folder have different words", async () => {
  const words = { empty: /No mail/, incomplete: /not complete/, failed: /could not be read/ };
  const cases = [
    ["empty", { rows: [] }, 0],
    ["incomplete", { rows: [], incomplete: true }, 0],
    ["incomplete", { rows: rows(1, 2), incomplete: true }, 2],
    ["failed", { refused: 503, error: "unavailable" }, 0],
    ["failed", { rows: rows(1, 2), failed: ["completed"] }, 2],
    ["failed", {}, 0],
  ];
  for (const [kind, answer, count] of cases) {
    await withPage(async ({ note, openMail, titles }) => {
      await openMail();
      const text = await note.textContent();
      const label = `${kind} ${JSON.stringify(answer)}`;
      assert.deepEqual(Object.keys(words).filter(name => words[name].test(text)), [kind], label);
      assert.equal((await titles()).length, count, label);
    }, { list: () => answer });
  }
});

test("a failed Refresh of an empty folder does not say that there is no mail", async () => {
  let refused = false;
  await withPage(async ({ button, note, openMail }) => {
    await openMail();
    assert.match(await note.textContent(), /No mail/);
    refused = true;
    await button("Refresh").click();
    await note.getByText("This folder could not be read.").waitFor({ timeout: 5000 });
    assert.doesNotMatch(await note.textContent(), /No mail/);
  }, { list: () => refused ? { refused: 503, error: "unavailable" } : { rows: [] } });
});

for (const width of [1280, 360]) {
  test(`at ${width} px Older adds a page, and Back keeps the place in the list`, async () => {
    const long = "Harvest".repeat(30);
    await withPage(async ({ page, view, button, openMail, titles, focused }) => {
      const fits = () => page.evaluate(() => [document.documentElement, ...document.querySelectorAll(".mail, .mail-page:not([hidden])")]
        .every(node => node.scrollWidth <= node.clientWidth));
      await openMail();
      assert.ok(await fits(), "the list");
      await button("Older").click();
      await until(async () => (await titles()).length === 60, "the second page");
      assert.equal(new Set(await titles()).size, 60, "the row that both pages have stands once");
      assert.equal(await button("Older").count(), 0);

      const target = view.locator('[data-item="item-40"]');
      await target.scrollIntoViewIfNeeded();
      const top = () => view.locator(".mail-list").evaluate(node => node.scrollTop);
      const before = await top();
      assert.ok(before > 0);
      await target.click();
      await button("Back").waitFor();
      assert.ok(await fits(), "the message");
      await button("Back").click();
      await target.waitFor();
      assert.ok(Math.abs(await top() - before) <= 1, `${before} and ${await top()}`);
      assert.match(await focused(), /^Note 40/);
      assert.equal((await titles()).length, 60);
    }, { width, list: ({ cursor }) => cursor === "page-2" ? { rows: rows(50, 60) }
      : { rows: [row(1, { title: long }), ...rows(2, 50)], cursor: "page-2" },
    item: () => ({ ...row(40, { title: long }), body: long.repeat(20) }) });
  });
}

test("409 refresh keeps the list and offers Refresh", async () => {
  const moved = { refused: 409, error: "refresh" };
  for (const press of ["Older", "Note 1"]) {
    await withPage(async ({ button, note, openMail, titles, asked }) => {
      await openMail();
      await button(new RegExp(`^${press}`)).click();
      const refresh = note.getByRole("button", { name: "Refresh" });
      await refresh.waitFor();
      assert.equal((await titles()).length, 3, press);
      const before = asked.length;
      await refresh.click();
      await refresh.waitFor({ state: "detached" });
      await until(() => asked.length === before + 2, "the mailboxes and the list");
    }, { list: ({ cursor }) => cursor ? moved : { rows: rows(1, 3), cursor: "page-2" }, item: () => moved });
  }
});

test("the chat has no stream while the mail is open, and is as before after it", async () => {
  await withPage(async ({ page, view, button, openMail, openStreams }) => {
    const said = text => page.evaluate(words => window.streams.at(-1).dispatchEvent(new MessageEvent("snapshot", {
      data: JSON.stringify({ status: "Connected", send: true, generation: "demo", pending: [],
        events: [{ id: "one", kind: "message", role: "assistant", text: words, timestamp: Date.now() / 1000 }] }),
    })), text);
    const streamOf = id => [`/api/events?session=${id}`];
    await said("Before the mail");
    await page.locator("#events").getByText("Before the mail").waitFor();
    await page.locator("#message").fill("Half a thought");
    assert.deepEqual(await openStreams(), streamOf("rivet"));

    await openMail();
    assert.deepEqual(await openStreams(), []);
    assert.equal(await page.locator("#message").isVisible(), false);
    await page.evaluate(() => {
      document.dispatchEvent(new Event("visibilitychange"));
      window.dispatchEvent(new Event("online"));
      window.dispatchEvent(new Event("pageshow"));
    });
    assert.deepEqual(await openStreams(), [], "the page came back into view");

    await button("Close").click();
    await view.waitFor({ state: "detached" });
    await until(async () => (await openStreams()).length === 1, "the chat connects");
    assert.deepEqual(await openStreams(), streamOf("rivet"));
    await said("After the mail");
    await page.locator("#events").getByText("After the mail").waitFor();
    assert.equal(await page.locator("#message").inputValue(), "Half a thought");

    await openMail();
    const before = await page.evaluate(() => window.streams.length);
    await page.locator('#session-list [data-session="moss"]').click();
    await view.waitFor({ state: "detached" });
    await pause(100);
    assert.deepEqual(await openStreams(), streamOf("moss"));
    assert.equal(await page.evaluate(() => window.streams.length), before + 1, "another chat connects once");
  });
});

test("by keyboard only: open Mail, read a message, go back, search and close", async () => {
  await withPage(async ({ page, view, focused, titles }) => {
    const tabTo = async (name, key = "Tab") => {
      for (let step = 0; step < 40; step += 1) {
        if ((await focused()).startsWith(name)) return;
        await page.keyboard.press(key);
      }
      assert.fail(`no way to "${name}"`);
    };
    await page.locator("#session-list [data-session]").last().focus();
    await tabTo("Mail");
    await page.keyboard.press("Enter");
    await view.locator(".mail-row").first().waitFor();
    assert.equal(await focused(), "Mail");
    await tabTo("Note 2");
    await page.keyboard.press("Enter");
    await view.locator(".mail-text").waitFor();
    assert.equal(await focused(), "Note 1", "the title of the message");
    await tabTo("Back", "Shift+Tab");
    await page.keyboard.press("Enter");
    await view.locator(".mail-text").waitFor({ state: "detached" });
    assert.match(await focused(), /^Note 2/);
    for (let step = 0; step < 10 && !await page.evaluate(() => document.activeElement.type === "search"); step += 1) {
      await page.keyboard.press("Shift+Tab");
    }
    await page.keyboard.type("kettle");
    await until(async () => (await titles()).join() === "Kettle", "the answer to the search");
    await tabTo("Close", "Shift+Tab");
    await page.keyboard.press("Enter");
    await view.waitFor({ state: "detached" });
    await until(() => page.getByRole("button", { name: "Mail", exact: true }).evaluate(node => node === document.activeElement), "focus returns to Mail");
  }, { list: ({ search }) => ({ rows: search ? [row(1, { title: "Kettle" })] : rows(1, 3) }) });
});
