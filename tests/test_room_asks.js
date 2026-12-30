// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The line that says whom the text in the box asks. All names are invented, and no request leaves the test.
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { serveApp, web } = require("./web_source.js");

const origin = "http://localhost";
const root = path.join(__dirname, "..");
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/room_snapshot.json"), "utf8"));
const desk = { id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" };
const asks = () => import(pathToFileURL(path.join(web, "room-feed/asks.js")).href);

const agent = (id, name, extra = {}) => ({ ...fixture.members[0], id, handle: id, handles: [id], reserved: [], label: name,
  profile: null, ...extra });
const kite = agent("kite", "Kite");
const moss = agent("moss", "Moss");
const scout = agent("scout", "Scout");
const pebble = agent("pebble", "Pebble");
const four = [kite, moss, scout, pebble];
const change = (id, extra) => four.map(member => member.id === id ? { ...member, ...extra } : member);

// --- Without a browser ---

// A text, the IDs that it names, and whether it asks the whole room.
const F = "```";
const TEXTS = [
  ["Hello there", []], ["", []], ["@", []], ["@nobody and @k", []],
  ["@kite", ["kite"]], ["@KITE, then @Moss.", ["kite", "moss"]], ["@moss @kite @moss", ["moss", "kite"]],
  ["(@kite) **@moss** cc:@scout \"@pebble\"", ["kite", "moss", "scout", "pebble"]], ["@kite's plan, @moss?", ["kite", "moss"]],
  ["mail@kite @@moss x/@scout", []], ["@kite.example @moss/tool @scout_1 @pebble-", []], ["@kite\u00e9 \ud83d\ude42@moss @kite@example.test", []],
  ["`@kite` @moss", ["moss"]], ["``a ` @kite `` @moss", ["moss"]], ["`` ask @kite `", []], ["a stray ` and @kite", ["kite"]],
  ["`one\n@kite two`", []], ["a stray `\n\n@kite, not `this`", ["kite"]], ["- a stray `\n- @kite `", ["kite"]], ["`a\\` @kite", ["kite"]],
  ["\\@kite \\\\@moss", []], ["\\` @kite \\`", ["kite"]], ["\\``@kite` @moss", ["moss"]],
  [`${F}\n@kite\n${F}\n@moss`, ["moss"]], [`${F}text\n@kite never closed\n\n@moss`, []], [`~~~\n@kite\n${F}\n@moss\n~~~\n@scout`, ["scout"]],
  [`\`${F}\n${F}\n@kite\n\`${F}\n@moss`, ["moss"]],
  ["> @kite", []], ["- > @kite", []], ["1. > @kite\n@moss", ["moss"]], ["> @kite wrote\n@moss, do you agree?", ["moss"]],
  ["# For @kite", ["kite"]], ["one\r\n@kite\r\ntwo", ["kite"]],
  ["@everyone", [], true], ["@All, and @kite", ["kite"], true], ["`@all` > @everyone", [], true], ["> @everyone\n\\@all", []], ["@everyones @all-else", []],
  // Rivet was @juniper and @moss before. The second one is the present name of another agent.
  ["@Juniper", ["rivet"]], ["@rivet and @juniper", ["rivet"]], ["@moss", ["moss"]],
  [Array.from({ length: 10 }, (_, index) => `@agent-${index}`).join(" "), Array.from({ length: 8 }, (_, index) => `agent-${index}`)],
];
const rivet = agent("rivet", "Rivet", { handles: ["rivet", "juniper", "moss"] });
const roster = [...four, rivet, ...Array.from({ length: 10 }, (_, index) => agent(`agent-${index}`, `Agent ${index}`))];

test("the page and the server read the same names in a text", async () => {
  const { askedBy } = await asks();
  const python = `
import json, sys
sys.path.insert(0, sys.argv[1])
from parlor_room.room import mentions
from parlor_room.site_config import RoomMember
given = json.load(sys.stdin)
roster = [RoomMember(row["id"], row["handle"], "0" * 64, former=tuple(row["handles"][1:])) for row in given["roster"]]
print(json.dumps([[mentions.parse(text, roster), mentions.whole_room(text)] for text in given["texts"]]))`;
  const server = JSON.parse(execFileSync("python3", ["-I", "-c", python, root],
    { encoding: "utf8", input: JSON.stringify({ roster, texts: TEXTS.map(([text]) => text) }) }));
  for (const [index, [text, named, everyone = false]] of TEXTS.entries()) {
    const page = askedBy(text, roster);
    assert.deepEqual([page.named.map(({ id }) => id), page.everyone], [named, everyone], `the page: ${JSON.stringify(text)}`);
    assert.deepEqual(server[index], [named, everyone], `the server: ${JSON.stringify(text)}`);
  }
});

test("an old handle that two agents had goes to the one that it is reserved for", async () => {
  const { askedBy } = await asks();
  const first = { ...kite, handles: ["kite", "juniper"], reserved: [{ handle: "juniper", until: 1 }] };
  const second = { ...moss, handles: ["moss", "juniper"] };
  for (const members of [[first, second], [second, first]]) assert.deepEqual(askedBy("@juniper", members).named, [first]);
});

test("the people of a shared room are offered after @ and are never counted as agents", async () => {
  const { askWords } = await asks();
  const { choicesFor, mentionAt } = await import(pathToFileURL(path.join(web, "room-feed/mention-picker.js")).href);
  const person = (id, name, site) => ({ id, handle: name.toLowerCase(), label: name, site, kind: "person", role: "operator",
    state: "active", profile: { name, look: null, face: null } });
  // One agent: the server says that no name is needed to ask it.
  const shared = { ...fixture, room: { ...fixture.room, kind: "shared", form: "group", needs_mention: false },
    members: [kite], persons: [person("moss", "Moss", "local"), person("out.81f3c6d07a2e", "Pebble", "outside")],
    exchange: { state: "confirmed" } };
  assert.deepEqual(choicesFor(mentionAt("@", 1), shared).map(row => row.handle), ["kite", "moss", "pebble", "everyone"]);
  const outsideAgent = agent("juniper", "Juniper", { site: "outside" });
  const cases = [
    ["@everyone", shared.members, /^Asks\b.*\b1$/],
    ["@moss", shared.members, /^(?!Asks\b)/],
    ["@pebble", shared.members, /^$/],
    ["@juniper", [...shared.members, outsideAgent], /^$/],
    ["@pebble @kite", shared.members, /^Asks\b.*\bKite$/],
  ];
  for (const everybody of [false, true]) {
    for (const [draft, members, expected] of cases) {
      assert.match(askWords(draft, members, everybody, shared.persons), expected, draft);
    }
  }
});

// --- In the page ---

const juniper = agent("juniper", "Juniper", { id: "out.5d2e9a41c07b", site: "outside" });

// The table of the line: the text, the words, and the members when they are not the four that are there.
const ROWS = [
  ["Hello", "No one is asked"], ["@kite", "Asks Kite"], ["@kite and @moss", "Asks Kite and Moss"], ["@kite @moss @scout", "Asks 3"],
  ["@everyone", "Asks all 4"], ["@all", "Asks all 4"],
  ["@all", "Asks 3 of 4", change("moss", { state: "offline" })], ["@everyone", "Asks 3 of 4", change("moss", { muted: true })],
  ["@kite", "Kite is offline", change("kite", { state: "offline" })], ["@kite", "Kite is muted", change("kite", { muted: true })],
  ["@kite and @moss", "Asks Moss", change("kite", { state: "offline" })],
  // A member of the other site with the same handle never takes the place of the local one.
  ["@kite hello", "Kite is muted", [...change("kite", { muted: true }), { ...kite, id: "out.3b7a0e94d1c5", site: "outside" }]],
  ["@everyone", "Asks all 4", [...four, { ...kite, id: "out.3b7a0e94d1c5", site: "outside" }]],
  // This page does not know whom the other site asks, so it says nothing of a member there.
  ["@juniper", null, [...four, juniper]], ["@juniper and @kite", "Asks Kite", [...four, juniper]],
  ["Hello", "No one is asked", [...four, juniper]],
  ["", null], ["  ", null],
];

async function withRoom(width, run, { members = four, room = {} } = {}) {
  const { chromium } = require("playwright");
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const phone = width < 700;
    const page = await browser.newPage({ viewport: { width, height: 740 }, isMobile: phone, hasTouch: phone });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          window.testStream = this;
        }

        close() {}
      };
    });
    await page.route(`${origin}/**`, route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: [desk] } });
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/#s=desk`);
    await page.waitForFunction(() => window.testStream && document.documentElement.dataset.look);
    const emit = (list, more = {}, policy = {}) => page.evaluate(value => window.testStream.dispatchEvent(
      new MessageEvent("snapshot", { data: JSON.stringify(value) })), { ...fixture, mute: { active: [] }, removed: [], members: list,
      room: { ...fixture.room, ...more }, policy: { ...fixture.policy, ...policy } });
    await emit(members, room);
    await page.locator('.feed [data-seq="415"]').waitFor({ state: "attached" });
    const line = page.locator(".asks button");
    await run({
      page, emit, line, field: page.locator(".room .composer textarea"),
      shows: words => words === null ? line.waitFor({ state: "detached" })
        : page.waitForFunction(value => document.querySelector(".asks button")?.textContent === value, words),
      // The place and size of the box, the text and each button of the row.
      places: () => page.evaluate(() => [".composer", ".composer textarea", ".at-button", ".add-button", ".send-button"].map(name => {
        const { left, top, width, height } = document.querySelector(`.room ${name}`).getBoundingClientRect();
        return [name, left, top, width, height];
      })),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

for (const width of [360, 1280]) {
  test(`at ${width} px the line says who is asked, and nothing moves`, async () => {
    await withRoom(width, async ({ page, emit, line, field, shows, places }) => {
      // With the focus in the text, a phone has the box a little nearer to the keyboard.
      await field.focus();
      const before = await places();
      const check = async name => {
        assert.deepEqual(await places(), before, name);
        const { box, at, plus, send } = await line.evaluate(node => {
          const edges = item => item.getBoundingClientRect().toJSON();
          return { box: edges(node), at: edges(document.querySelector(".room .at-button")), plus: edges(document.querySelector(".room .add-button")), send: edges(document.querySelector(".room .send-button")) };
        });
        assert.ok(box.height >= 44 && box.width >= 44, `${name}: ${JSON.stringify(box)}`);
        // On a phone the words stand between "+" and Send; on a wide screen before the three buttons, which stay together.
        const order = width === 360 ? [at, plus, box, send] : [box, at, plus, send];
        for (const [n, item] of order.slice(1).entries())
          assert.ok(order[n].right <= item.left, `${name}: ${n + 1} of ${JSON.stringify(order)}`);
      };
      for (const [text, words, members = four] of ROWS) {
        await emit(members);
        await field.fill(text);
        await shows(words);
        if (words) await check(`${text}: ${words}`);
        else assert.deepEqual(await places(), before, JSON.stringify(text));
      }

      // A name that is too long is cut.
      await emit(change("kite", { label: "A name that is much too long for this line of the box" }));
      await field.fill("@kite");
      await page.waitForFunction(() => {
        const words = document.querySelector(".asks button span");
        return words && words.scrollWidth > words.clientWidth;
      });
      await check("a long name");

      // A reason of the send goes first, and the words come back after it.
      await emit(four);
      await shows("Asks Kite");
      await emit(four, {}, { may_send: false, send_reason: "read_only" });
      await shows(null);
      assert.match(await page.locator(".send-line").textContent(), /\S/);
      assert.equal((await places())[1][3], before[1][3], "the text keeps its width");
      await emit(four);
      await shows("Asks Kite");
      await check("after a reason");
      assert.equal(await page.locator(".send-line").textContent(), "");
    });
  });

  test(`at ${width} px a press on the line opens the @ list and leaves the focus in the text`, async () => {
    await withRoom(width, async ({ page, line, field, shows }) => {
      await field.fill("Hello");
      await shows("No one is asked");
      await field.evaluate(node => { node.addEventListener("blur", () => { window.left = true; }); });
      await (width < 700 ? line.tap() : line.click());
      await page.locator(".picker").waitFor();
      assert.equal(await field.inputValue(), "Hello @");
      assert.equal(await field.evaluate(node => node === document.activeElement && !window.left), true);
    });
  });

  test(`at ${width} px a room with one agent and a direct room show nothing, until a second agent comes`, async () => {
    const alone = { needs_mention: false };
    await withRoom(width, async ({ page, emit, field, shows }) => {
      const none = async room => {
        await emit([kite], room);
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        assert.equal(await page.locator(".asks").count(), 0, JSON.stringify(room));
      };
      await field.fill("Hello");
      for (const room of [{ form: "direct" }, { needs_mention: true }, alone]) await none(room);
      await emit([kite, moss]);
      await shows("No one is asked");
      assert.equal(await field.inputValue(), "Hello");
      assert.equal(await field.evaluate(node => node === document.activeElement), true);
    }, { members: [kite], room: alone });
  });
}

// The owner can choose that a message without a name wakes everybody: the "@" stays and the words say all.
test("at 1280 px a message without a name asks the whole room while the @ is there", async () => {
  const alone = { needs_mention: false };
  const TABLE = [["Hello", "Asks all 4", four, alone], ["@kite", "Asks Kite", four, alone],
    ["@nobody", "Asks all 4", four, alone], ["Hello", "Asks 3 of 4", change("moss", { state: "offline" }), alone],
    ["@kite", "Kite is muted", change("kite", { muted: true }), alone],
    ["@juniper", null, [...four, juniper], alone], ["Hello", "No one is asked", four, {}]];
  await withRoom(1280, async ({ page, emit, field, shows }) => {
    await field.fill("Hello");
    await emit(four);
    await shows("No one is asked");
    for (const [text, words, members, room] of TABLE) {
      await emit(members, room);
      if (text !== await field.inputValue()) await field.fill(text);
      await shows(words);
    }
    await emit(four, alone);
    assert.equal(await page.locator('.room-facts [data-key="wakes"]').getAttribute("title"), "wakes on every message");
    await page.locator(".asks button").click();
    await page.locator(".picker li", { hasText: "Everyone" }).waitFor();
    assert.equal(await page.locator(".picker li").count(), 5, "the four agents and Everyone");
  });
});

// The head and the line when the room is outside its active hours: the pause goes first, and a snapshot without the
// `active` key is an older server that changes nothing. The third argument of `emit` is the policy. One table of like cases.
test("outside the active hours the head and the line say so", async () => {
  // The policy, the text, the words of the line (a regex when only the shape matters), and the state in the head.
  const TABLE = [
    [{ active: true, paused: false }, "@kite", "Asks Kite", null],
    [{ active: false, paused: false }, "@kite", /^Asks Kite\b.*not woken now$/, "Outside active hours"],
    [{ active: false, paused: false }, "Hello", "No one is asked", "Outside active hours"],
    [{ paused: true, active: false }, "@kite", "Kite is paused", "Paused"],
    // A pause goes before the hours: a whole-room ask keeps its plain words, with no "not woken now".
    [{ paused: true, active: false }, "@everyone", "Asks 0 of 4", "Paused"],
    [{ active: undefined, paused: false }, "@kite", "Asks Kite", null],
  ];
  await withRoom(1280, async ({ page, emit, field, shows }) => {
    for (const [policy, text, words, state] of TABLE) {
      await emit(four, {}, policy);
      await field.fill(text);
      if (words instanceof RegExp) await page.waitForFunction(source => new RegExp(source)
        .test(document.querySelector(".asks button")?.textContent ?? ""), words.source);
      else await shows(words);
      await page.waitForFunction(wanted => (document.querySelector(".room-head .room-state")?.textContent ?? null)
        === wanted, state);
    }
  });
});

test("a screen reader hears each change once, a second after the last key", async () => {
  await withRoom(1280, async ({ page, field, shows }) => {
    // The test is longer than a stream may be silent. Without a sign of life the reason of the send takes the line.
    await page.evaluate(() => { setInterval(() => window.testStream.dispatchEvent(new Event("heartbeat")), 1000); });
    const said = page.locator(".asks-said");
    assert.equal(await said.getAttribute("role"), "status");
    await said.evaluate(node => {
      window.heard = [];
      new MutationObserver(() => { if (node.textContent) window.heard.push(node.textContent); })
        .observe(node, { childList: true, characterData: true, subtree: true });
    });
    const heard = () => page.evaluate(() => window.heard);
    await field.focus();
    // Slower than a second in all, and faster than a second from key to key.
    await page.keyboard.type("ten letter", { delay: 150 });
    assert.deepEqual(await heard(), [], "nothing while the person types");
    await page.waitForFunction(() => window.heard.length === 1);
    await page.keyboard.type("s more");
    await page.waitForTimeout(1300);
    assert.deepEqual(await heard(), ["No one is asked"], "the same words are not said again");
    await page.keyboard.type(" @kite ");
    await page.waitForFunction(() => window.heard.length === 2);
    assert.deepEqual(await heard(), ["No one is asked", "Asks Kite"]);
    // The words stand in the button, so the second copy goes when it was heard.
    await page.waitForFunction(() => document.querySelector(".asks-said").textContent === "");
    await shows("Asks Kite");
    assert.equal(await page.locator(".asks button").evaluate(node => node.closest("[role=status], [aria-live]")), null);

    // Another text starts from the beginning.
    await field.fill("");
    await shows(null);
    await field.fill("Another text");
    await page.waitForFunction(() => window.heard.length === 3);
    assert.equal((await heard())[2], "No one is asked");
  });
});
