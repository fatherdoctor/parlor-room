// The sender of a model change: one request, and the word that the page then shows.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

test("the menu sends one model change and leaves a lost answer unknown", async () => {
  const source = readFileSync(path.join(__dirname, "../parlor_room/web/menu/index.js"), "utf8");
  const body = { session: "demo", field: "model", offer: "a".repeat(32), choice: "b", confirmed: false };
  let send, reply;
  const calls = [];
  runInNewContext(source.replace(/^import .*$/gm, "").replace(/^export /gm, "") + "\ninit();", {
    initMenu() {},
    connectSettings(sender) { send = sender; },
    answered: promise => promise,
    async request(url, data) {
      calls.push([url, data]);
      if (reply?.message) throw reply;
      return reply;
    },
  });
  for (const [answer, expected] of [
    [{ ok: true, result: "sent" }, "sent"], [{ ok: true, result: "busy" }, "busy"],
    [{ ok: true, result: "refused" }, "refused"], [{ ok: true, result: "gone" }, "refused"],
    [{ ok: true, result: "uncertain" }, "unknown"], [new TypeError("offline"), "unknown"], [null, "unknown"],
    [Object.assign(new Error("no"), { status: 409 }), "refused"], [Object.assign(new Error("no"), { status: 502 }), "unknown"],
  ]) {
    reply = answer;
    assert.equal(await send(body), expected);
    assert.deepEqual(calls.splice(0), [["/api/session-setting", body]]);
  }
});
