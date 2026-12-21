// The vendored htm/preact file must be the pinned upstream bytes, and must export what the page modules will use.
// The pinned hash lives in notices/core.txt (the "sha256:" line); it is read from there, never written here.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { web } = require("./web_source.js");

const vendored = path.join(web, "vendor/preact-htm.js");
const notice = fs.readFileSync(path.join(__dirname, "..", "notices/core.txt"), "utf8");

function pinned() {
  const match = /^sha256: ([0-9a-f]{64})$/m.exec(notice);
  assert.ok(match, "notices/core.txt has no 'sha256: <64 hex>' line");
  return match[1];
}

const digest = bytes => crypto.createHash("sha256").update(bytes).digest("hex");

test("the vendored file matches the hash in notices/core.txt", () => {
  assert.equal(digest(fs.readFileSync(vendored)), pinned());
});

test("a one-byte change to a temporary copy fails the check", () => {
  const bytes = Buffer.from(fs.readFileSync(vendored));
  bytes[0] ^= 1;
  assert.notEqual(digest(bytes), pinned());
});

test("the module exports the seven names of open point 1", async () => {
  const source = fs.readFileSync(vendored);
  const mod = await import(`data:text/javascript;base64,${source.toString("base64")}`);
  for (const name of ["h", "html", "render", "useState", "useEffect", "useRef", "useMemo"]) {
    assert.equal(typeof mod[name], "function", name);
  }
});
