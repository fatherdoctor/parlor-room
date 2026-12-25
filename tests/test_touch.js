// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The touch of the passkey for one act. The test plays the server and `navigator.credentials`, and no request leaves it.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const BOTH = ["request", "ask"];
const encode = text => Buffer.from(text).toString("base64url");
const decode = text => Buffer.from(text, "base64url").toString();

// Each touch gives a new session, and a challenge is good for the session that it was made for, as on the server.
const touchNeeded = session => ({ status: 401, json: { error: "touch_needed", publicKey: {
  challenge: encode(`session-${session}`), rpId: "localhost", userVerification: "required",
  allowCredentials: [{ type: "public-key", id: encode("key-1") }],
} } });

// `answer(send)` may give the answer to one request; without one the server wants a touch for each act.
async function withPage(run, answer = () => undefined) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.sheets = [];
      window.results = {};
      const bytes = text => new TextEncoder().encode(text).buffer;
      const get = ({ publicKey, signal }) => new Promise((resolve, reject) => {
        const text = value => new TextDecoder().decode(value);
        signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
        window.sheets.push({
          keys: publicKey.allowCredentials.map(({ id }) => text(id)),
          cancel: () => reject(new DOMException("Cancelled", "NotAllowedError")),
          press: () => resolve({ id: "a2V5LTE", rawId: bytes("key-1"), type: "public-key", response: {
            clientDataJSON: bytes(JSON.stringify({ challenge: text(publicKey.challenge) })),
            authenticatorData: bytes("data"), signature: bytes("signed"), userHandle: null,
          } }),
        });
      });
      Object.defineProperty(navigator, "credentials", { value: { get } });
    });
    const sends = [];
    let session = 1;
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/") return route.fulfill({ contentType: "text/html", body: "<!doctype html><button id=opener>Open</button>" });
      if (!pathname.startsWith("/api/")) return serveApp(route, pathname);
      const header = route.request().headers()["parlor-touch"];
      const send = { body: route.request().postData(), touch: header ? JSON.parse(decode(header)) : null };
      sends.push(send);
      const given = await answer(send);
      if (given) return route.fulfill(given);
      if (!send.touch) return route.fulfill(touchNeeded(session));
      const { challenge } = JSON.parse(decode(send.touch.response.clientDataJSON));
      if (challenge !== `session-${session}`) return route.fulfill({ status: 401, json: { error: "unauthorized" } });
      session += 1;
      return route.fulfill({ json: { done: JSON.parse(send.body).act } });
    });
    await page.goto(`${origin}/`);
    await page.locator("#opener").focus();
    await run({
      page, sends,
      // Starts all acts at once: { act, words, via, ms }. With `ms` the act has that limit.
      start: (...acts) => page.evaluate(async list => {
        const { answered, request } = await import("/core/api.js");
        const { ask } = await import("/rooms/new-room.js");
        for (const { act, words, via = "request", ms, path = "/api/act" } of list) {
          const promise = { request, ask }[via](path, { act }, words);
          window.results[act] = (ms ? answered(promise, ms) : promise).then(value => ({ value }),
            ({ message, status, error, answer: whole }) => ({ message, status, word: error ?? whole?.error, line: whole?.line }));
        }
      }, acts),
      result: act => page.evaluate(name => window.results[name], act),
      // Waits until the sheet with this number, from 0, is open.
      sheet: async (number, action) => {
        await page.waitForFunction(count => window.sheets.length > count, number);
        if (action) await page.evaluate(([index, name]) => window.sheets[index][name](), [number, action]);
      },
      sheets: () => page.evaluate(() => window.sheets.length),
      dialogs: () => page.locator("dialog").count(),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

test("a request that needs no touch is sent once, and its refusal is as before", async () => {
  for (const via of BOTH) {
    for (const words of [undefined, "add a device"]) {
      for (const [given, expected] of [
        [{ json: { fine: true } }, { value: { fine: true } }],
        [{ status: 204 }, { value: null }],
        [{ status: 409, json: { error: "stale" } }, { status: 409, word: "stale" }],
        [{ status: 401, json: { error: "unauthorized" } }, { status: 401, word: "unauthorized" }],
      ]) {
        await withPage(async ({ start, result, sends, sheets }) => {
          await start({ act: "one", via, words });
          const { value, status, word } = await result("one");
          assert.deepEqual({ value, status, word }, { value: undefined, status: undefined, word: undefined, ...expected }, via);
          assert.deepEqual(sends, [{ body: '{"act":"one"}', touch: null }]);
          assert.equal(await sheets(), 0);
        }, () => given);
      }
    }
  }
});

test("after the touch the same request goes again with the proof, and the act is named as text", async () => {
  const hostile = "allow <img src=x onerror=alert(1)><b>Kite</b>";
  for (const [via, words] of [["request", "add a device"], ["ask", hostile], ["request", undefined]]) {
    await withPage(async ({ page, start, result, sends, sheet, sheets, dialogs }) => {
      await start({ act: "one", via, words });
      await sheet(0);
      const dialog = page.locator("dialog[open]");
      const title = await dialog.getByRole("heading").textContent();
      assert.ok(words ? title.endsWith(`: ${words}`) : !/undefined|:/.test(title), title);
      assert.equal(await dialog.locator("img, b").count(), 0);
      assert.equal(await dialog.evaluate(node => node.contains(document.activeElement)), true, "it takes the focus");
      assert.deepEqual(await page.evaluate(() => window.sheets[0].keys), ["key-1"]);

      await sheet(0, "press");
      assert.deepEqual(await result("one"), { value: { done: "one" } });
      assert.equal(await sheets(), 1);
      assert.equal(await dialogs(), 0);
      assert.equal(await page.evaluate(() => document.activeElement.id), "opener", "it gives the focus back");
      assert.equal(sends.length, 2);
      assert.equal(sends[1].body, sends[0].body);
      const { id, rawId, type, response } = sends[1].touch;
      assert.deepEqual([id, rawId, type], [encode("key-1"), encode("key-1"), "public-key"]);
      assert.deepEqual([response.authenticatorData, response.signature].map(decode), ["data", "signed"]);
    });
  }
});

test("a cancel in the dialog or in the sheet ends the request, and is no refusal of the server", async () => {
  const ways = {
    button: ({ page }) => page.locator("dialog").getByRole("button", { name: "Cancel" }).click(),
    escape: ({ page }) => page.keyboard.press("Escape"),
    sheet: ({ sheet }) => sheet(0, "cancel"),
  };
  for (const via of BOTH) {
    for (const [way, cancel] of Object.entries(ways)) {
      await withPage(async site => {
        await site.start({ act: "one", via, words: "add a device" });
        await site.sheet(0);
        await cancel(site);
        const { status, word } = await site.result("one");
        assert.deepEqual([status, word], [undefined, "touch_cancelled"], `${via}, ${way}`);
        assert.equal(site.sends.length, 1, "nothing more was sent");
        assert.equal(await site.dialogs(), 0);
        // The next act has its turn.
        await site.start({ act: "two", via, words: "add a device" });
        await site.sheet(1, "press");
        assert.deepEqual(await site.result("two"), { value: { done: "two" } });
      });
    }
  }
});

test("a second touch_needed is a failure and opens no second dialog", async () => {
  for (const via of BOTH) {
    await withPage(async ({ start, result, sends, sheet, sheets, dialogs }) => {
      await start({ act: "one", via, words: "add a device" });
      await sheet(0, "press");
      const { value, word } = await result("one");
      assert.equal(value, undefined);
      assert.equal(word, "touch_needed");
      assert.deepEqual([sends.length, await sheets(), await dialogs()], [2, 1, 0]);
    }, () => touchNeeded(1));
  }
});

test("two acts at once both succeed, though the first touch ends the session of the second", async () => {
  await withPage(async ({ start, result, sends, sheet }) => {
    await start({ act: "one", words: "add a device" }, { act: "two", via: "ask", words: "allow Kite" });
    await sheet(0);
    assert.equal(sends.length, 1, "the second act waits before its first request");
    await sheet(0, "press");
    await sheet(1, "press");
    for (const act of ["one", "two"]) assert.deepEqual(await result(act), { value: { done: act } });
    assert.deepEqual(sends.map(({ body, touch }) => [JSON.parse(body).act, Boolean(touch)]),
      [["one", false], ["one", true], ["two", false], ["two", true]]);
  });
  await withPage(async ({ start, result, sheet, sends }) => {
    const path = "/api/agents/allow";
    await start({ act: "one", via: "ask", path }, { act: "two", via: "ask", path });
    await sheet(0);
    assert.deepEqual(sends.map(({ body }) => JSON.parse(body).act), ["one"]);
    await sheet(0, "press");
    await sheet(1, "press");
    for (const act of ["one", "two"]) assert.deepEqual(await result(act), { value: { done: act } });
  });
});

test("a plain 401 while a proof is out waits for the new cookie, and the request goes once more", async () => {
  let speak;
  const silence = new Promise(resolve => { speak = resolve; });
  let refused = 0;
  await withPage(async ({ page, start, result, sheet, sends }) => {
    await start({ act: "one", words: "add a device" });
    await sheet(0, "press");
    await start({ act: "two" });
    await page.waitForTimeout(200);
    assert.equal(sends.length, 3, "nothing more until the answer of the proof");
    speak();
    assert.deepEqual(await result("two"), { value: { done: "two" } });
    assert.equal(sends.length, 4);
  }, ({ body, touch }) => {
    if (touch) return silence;
    if (!body.includes("two")) return undefined;
    refused += 1;
    return refused === 1 ? { status: 401, json: { error: "unauthorized" } } : { json: { done: "two" } };
  });
});

test("an old cookie with no passkey says what to do", async () => {
  const words = "Make your passkey: ask an owner for a link.";
  for (const via of BOTH) {
    await withPage(async ({ start, result, sheets }) => {
      await start({ act: "one", via, words: "add a device" });
      const { status, word, message, line } = await result("one");
      assert.deepEqual([status, word, message], [403, "passkey_needed", words]);
      // The dialogs of the rooms show the line of the answer.
      if (via === "ask") assert.equal(line, words);
      assert.equal(await sheets(), 0);
    }, () => ({ status: 403, json: { error: "passkey_needed" } }));
  }
});

test("the time of the person and of the queue does not count for the limit", async () => {
  await withPage(async ({ page, start, result, sheet }) => {
    const ms = 1500;
    await start({ act: "one", words: "add a device", ms }, { act: "two", via: "ask", words: "allow Kite", ms });
    for (const number of [0, 1]) {
      await sheet(number);
      await page.waitForTimeout(ms + 300);
      await sheet(number, "press");
    }
    for (const act of ["one", "two"]) assert.deepEqual(await result(act), { value: { done: act } });
  });
});

test("a silent server ends at the limit, holds nobody up, and its late answer opens no dialog", async () => {
  for (const words of [undefined, "add a device"]) {
    let speak;
    const silence = new Promise(resolve => { speak = resolve; });
    await withPage(async ({ page, start, result, sends, sheet, sheets }) => {
      await start({ act: "silent", words, ms: 300 });
      const { value, status, message } = await result("silent");
      assert.deepEqual([value, status], [undefined, undefined]);
      assert.ok(message);
      await start({ act: "two", words: "add a device" });
      await sheet(0, "press");
      assert.deepEqual(await result("two"), { value: { done: "two" } });

      const late = page.waitForResponse(`${origin}/api/act`);
      speak(touchNeeded(2));
      await late;
      await page.waitForTimeout(200);
      assert.equal(await sheets(), 1);
      assert.equal(sends.filter(({ body }) => body.includes("silent")).length, 1);
    }, ({ body }) => body.includes("silent") ? silence : undefined);
  }
});

test("a silent retry times out for the caller and holds the queue until the cookie arrives", async () => {
  let speak;
  const silence = new Promise(resolve => { speak = resolve; });
  await withPage(async ({ start, result, sheet, dialogs, sends }) => {
    await start({ act: "one", words: "add a device", ms: 1500 }, { act: "two", words: "allow Kite" });
    await sheet(0, "press");
    const { value, status } = await result("one");
    assert.deepEqual([value, status], [undefined, undefined]);
    assert.equal(await dialogs(), 0);
    assert.equal(sends.length, 2);
    speak();
    await sheet(1, "press");
    assert.deepEqual(await result("two"), { value: { done: "two" } });
  }, ({ body, touch }) => touch && JSON.parse(body).act === "one" ? silence : undefined);
});
