// The vendored htm/preact file must be the pinned upstream bytes, and must export what the page modules will use.
// The pinned hash lives in notices/core.txt (the "sha256:" line); it is read from there, never written here.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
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

const answers = fs.readFileSync(path.join(__dirname, "..", "notices/markdown.txt"), "utf8");
const listed = [...answers.matchAll(/^file: parlor_room\/web\/(vendor\/\S+)$[^]*?^sha256: ([0-9a-f]{64})$/gm)];

test("each vendored file is named in a notice and has the hash that stands there", () => {
  const files = fs.readdirSync(path.join(web, "vendor")).map(name => `vendor/${name}`).sort();
  assert.deepEqual(["vendor/preact-htm.js", ...listed.map(([, name]) => name)].sort(), files);
  for (const [, name, hash] of listed) assert.equal(digest(fs.readFileSync(path.join(web, name))), hash, name);
});

test("the two script bundles give their names to a page that loads them", () => {
  const page = vm.createContext({});
  vm.runInContext("globalThis.self = globalThis", page);
  for (const name of ["marked.umd.js", "katex.min.js"]) {
    vm.runInContext(fs.readFileSync(path.join(web, "vendor", name), "utf8"), page);
  }
  assert.equal(vm.runInContext("typeof marked.lexer + typeof katex.render", page), "functionfunction");
});
