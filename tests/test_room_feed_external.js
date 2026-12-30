// Run with Playwright and Chromium. The fixture server listens only on loopback.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { test } = require("node:test");
const { chromium } = require("playwright");

const fixture = require("./fixtures/room_snapshot.json");
const rows = [
  { kind: "unknown", id: "moss" },
  { kind: "mail", id: "kite" },
];
const body = [
  "**Moss** [Kite](https://outside.invalid/read) ![Scout](https://outside.invalid/image)",
  "[Scout](javascript:alert(1))",
  '<img src="/unexpected" onerror="alert(1)"><iframe src="https://outside.invalid/frame"></iframe>',
  '<style>article { display: none }</style><form action="/unexpected"><input></form>',
  "@" + "x".repeat(340),
  "",
  "[pitch]\nname: Pebble\nlook: rose",
].join("\n");

const serve = String.raw`
import json
import sys
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit

from exchange_fakes import FIXTURE, FakeSite
from parlor_room import assets
from parlor_room.exchange import records
from parlor_room.server import Handler

body, refs = json.loads(sys.argv[1])
site = FakeSite()
proposal = next(row for row in FIXTURE["envelopes"]["roster"]["members"]
                if row["role"] == records.MEMBER_ROLES[0])
assert site.roster.confirmed(proposal["id"])
for ref in refs:
    offer = site.from_partner(sender=proposal["id"], body=body, ref=ref)
    assert site.inbox.take(site.room, *offer, pair=site.pair) == "taken"

class Page(Handler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        asset = assets.TABLE.get(urlsplit(self.path).path)
        if asset is None:
            self.headers_for(404, "text/plain", 0)
            self.end_headers()
            return
        name, kind = asset
        raw = (assets.WEB / name).read_bytes()
        self.headers_for(200, kind, len(raw))
        self.end_headers()
        self.wfile.write(raw)

with ThreadingHTTPServer(("127.0.0.1", 0), Page) as server:
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    partner = {"site": site.partner, "slug": site.partner_slug, "label": site.partner_label}
    exchange = site.receipts.snapshot(site.seen.values(), site.streams.values(), site.outbox.rows,
                                      site.border.counts, site.reports, site.now, pair=site.pair, state=site.state,
                                      site_slug=site.site_slug, partner=partner, removed=site.retention.rows)
    print(json.dumps({"port": server.server_port, "exchange": exchange,
                      "member": proposal, "messages": site.messages}), flush=True)
    sys.stdin.read()
    server.shutdown()
`;

test("external rows display stored identity and inert Markdown at phone width", async t => {
  const server = spawn("python3", ["-B", "-c", serve, JSON.stringify([body, rows])], {
    env: { ...process.env, PYTHONPATH: "tests" }, stdio: ["pipe", "pipe", "inherit"],
  });
  const exited = once(server, "exit");
  t.after(async () => {
    server.stdin.end();
    assert.equal((await exited)[0], 0);
  });
  const lines = createInterface({ input: server.stdout });
  const { value } = await lines[Symbol.asyncIterator]().next();
  assert.ok(value, "fixture server started");
  const { port, exchange, member, messages } = JSON.parse(value);
  const origin = `http://127.0.0.1:${port}`;
  const room = { ...fixture.room, kind: "shared" };
  const outside = { ...member, name: "\u202eJuniper", id: messages[0].sender_id, site: "outside",
    profile: { name: member.name, look: member.look } };
  const snapshot = { ...fixture, room, exchange, earlier: null, members: [outside], images: {},
    messages: messages.map(({ body: text, ...row }, index) => ({
      ...row, id: String(row.seq).padStart(32, "0"), role: "assistant", text,
      timestamp: exchange.external[row.seq].sent + 10, ref: rows[index],
    })) };

  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 740 } });
    const unexpected = [];
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", request => {
      const url = new URL(request.url());
      if (url.origin !== origin || url.pathname === "/unexpected") unexpected.push(url.href);
    });
    await page.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === "/api/sessions") return route.fulfill({ json: {
        site: { name: "North" }, sessions: [{ ...room, kind: "room", room_kind: room.kind }],
      } });
      return route.continue();
    });
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          window.testStream = this;
        }
        close() {}
      };
      window.violations = [];
      document.addEventListener("securitypolicyviolation", event => window.violations.push(event.blockedURI));
    });
    const response = await page.goto(`${origin}/#s=${room.id}`);
    assert.ok(response.headers()["content-security-policy"]);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    await page.evaluate(snapshot => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(snapshot) })), snapshot);

    for (const [index, ref] of rows.entries()) {
      const row = page.locator(`article[data-seq="${messages[index].seq}"]`);
      const copy = row.locator(".copy");
      const name = row.getByText(outside.name, { exact: true });
      const globe = row.locator(".site-mark");
      assert.ok(await globe.isVisible());
      for (const words of ["title", "aria-label"]) {
        assert.equal(await globe.getAttribute(words), `External, ${exchange.partner.label}`);
      }
      assert.equal(await row.getByText(/information only/i).isVisible(), false, "a press on the name shows it");
      await name.click();
      if (index === 0) {
        assert.equal(await name.evaluate(node => getComputedStyle(node).unicodeBidi), "isolate");
        assert.equal(await row.locator(".by time").first().evaluate(node => getComputedStyle(node).direction), "ltr");
      }
      await row.getByText(`@${member.handle}`, { exact: true }).waitFor();
      assert.equal((await row.textContent()).includes(`@${exchange.partner.slug}/`), false, "no name of the site in it");
      await row.getByText(member.model, { exact: true }).waitFor();
      assert.ok(await row.getByText(/information only/i).isVisible());
      assert.ok(await row.getByText(exchange.partner.label, { exact: true }).first().isVisible());
      assert.ok(await row.getByText(/origin.*verified/i).isVisible());
      assert.ok(await copy.getByText("Moss", { exact: true }).isVisible());
      assert.ok((await copy.textContent()).includes('<img src="/unexpected"'));
      assert.equal(await row.locator(".pitch").count(), 0);
      assert.deepEqual(await copy.evaluate(node => [...node.querySelectorAll("*")].filter(element =>
        !["P", "STRONG", "A"].includes(element.tagName) ||
        [...element.attributes].some(attr => attr.name.startsWith("on") || attr.name === "style"))
        .map(element => element.outerHTML)), []);
      assert.ok(await copy.getByRole("link", { name: "Kite" }).isVisible());
      for (const link of await copy.getByRole("link").all()) {
        assert.match(await link.getAttribute("href"), /^https:\/\//);
        assert.equal(await link.getAttribute("target"), "_blank");
        assert.deepEqual((await link.getAttribute("rel")).split(/\s+/).sort(), ["noopener", "noreferrer"]);
      }
      const reference = row.locator(".reference");
      if (ref.kind === "unknown") {
        assert.ok((await reference.textContent()).includes(ref.id));
        assert.equal(await reference.getByRole("link").count(), 0);
      } else {
        assert.equal(await reference.getByRole("link").getAttribute("href"), room.links.mail.url.replace("{id}", ref.id));
      }
      assert.ok(await row.evaluate(node => node.getBoundingClientRect().right <= innerWidth &&
        node.scrollWidth <= node.clientWidth));
      const faceBox = await row.locator(".face").boundingBox();
      const globeBox = await globe.boundingBox();
      assert.ok(faceBox && globeBox && (faceBox.x + faceBox.width <= globeBox.x ||
        faceBox.y + faceBox.height <= globeBox.y || globeBox.x + globeBox.width <= faceBox.x ||
        globeBox.y + globeBox.height <= faceBox.y));
    }

    // An outside operator has the neutral bubble: the time and the details are muted, as on any outside row.
    await page.evaluate(snapshot => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(snapshot) })), { ...snapshot,
      members: [{ ...outside, role: "operator", handle: null }],
      messages: snapshot.messages.map(row => ({ ...row, role: "user" })) });
    const operator = page.locator('.external-message[data-role="operator"]').first();
    await operator.waitFor();
    const [ground, ...marks] = await operator.evaluate(node => [".body", ".by > time", ".external-details"]
      .map(part => getComputedStyle(node.querySelector(part)).color));
    assert.equal(marks[0], marks[1]);
    assert.notEqual(marks[0], ground);

    assert.deepEqual(unexpected, []);
    assert.deepEqual(errors, []);
    assert.deepEqual(await page.evaluate(() => window.violations), []);
  } finally {
    await browser.close();
  }
});
