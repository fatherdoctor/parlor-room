// Run with Playwright and Chromium. Set CHROMIUM_PATH to use a system browser.
// The part "People" of Settings. The test plays the routes of the accounts, and no request leaves it.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { serveApp } = require("./web_source.js");

const origin = "http://localhost";
const RIVET = "account-rivet";
const MOSS = "account-moss";
const MARKUP = "<img src=x onerror=alert(1)><b>Kite</b>";

const people = () => ({
  accounts: [
    { id: RIVET, label: "Rivet", role: "owner", enabled: true, mail: [], revision: 2, devices: 1 },
    { id: MOSS, label: "Moss", role: "viewer", enabled: true, mail: ["box-1"], revision: 4, devices: 2 },
    { id: "account-kite", label: MARKUP, role: "viewer", enabled: false, mail: [], revision: 1, devices: 0 },
  ],
  mail: [{ id: "box-1", label: "Garden" }, { id: "box-2", label: "Workshop" }],
  can_add: false,
});

// `answer(body, site)` may give the answer of an update; without one the server makes the change.
async function withPeople(run, { site = people(), answer = () => undefined, list = () => undefined, width = 1280, mode } = {}) {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width, height: 740 } });
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget { close() {} };
      Object.defineProperty(navigator, "clipboard", { value: { writeText: async text => { window.copiedText = text; } } });
    });
    const sends = [];
    const owner = { account: RIVET, label: "Rivet", role: "owner", capabilities: ["read", "write", "administer"], mail: [], devices: [], mode };
    await page.route(`${origin}/**`, async route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/api/sessions") return route.fulfill({ json: { site: { name: "Example site" }, sessions: [] } });
      if (pathname === "/api/me") return route.fulfill({ json: owner });
      if (pathname === "/api/accounts" && route.request().method() === "GET") return route.fulfill(list() ?? { json: site });
      if (pathname.startsWith("/api/accounts")) {
        const body = route.request().postDataJSON();
        sends.push([pathname, body]);
        const given = await answer(body, site);
        if (given) return route.fulfill(given);
        const { account, revision, ...change } = body;
        const found = site.accounts.find(item => item.id === account);
        if (found.revision !== revision) return route.fulfill({ status: 409, json: { error: "stale" } });
        Object.assign(found, change, { revision: revision + 1 });
        return route.fulfill({ json: { ok: true } });
      }
      if (pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: { error: "none" } });
      return serveApp(route, pathname);
    });
    await page.goto(`${origin}/`);
    await page.locator("#settings-dialog").waitFor({ state: "attached" });
    await page.evaluate(async value => (await import("/core/me.js")).setMe(value), owner);
    const dialog = page.locator("#settings-dialog");
    const row = id => dialog.locator(`[data-account="${id}"]`);
    const listed = page.waitForResponse(`${origin}/api/accounts`);
    await page.evaluate(() => document.getElementById("settings-dialog").showModal());
    const response = await listed;
    if (width >= 705 && response.status() !== 503) await dialog.getByRole("button", { name: "People", exact: true }).click();
    await run({
      page, sends, site, dialog, row,
      open: async id => {
        await row(id).locator("summary").click();
        return row(id);
      },
      // The label of a role goes on with what it may do, and those words name other roles.
      choice: (id, name) => row(id).getByLabel(new RegExp(`^\\s*${name}`)),
      save: id => row(id).getByRole("button", { name: "Save" }),
      says: (id, words) => row(id).locator("[role=status]").filter({ hasText: words }).first().waitFor(),
      hasFocus: locator => locator.evaluate(node => node === document.activeElement),
    });
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

test("each account has a row with its state, and a label with markup is text", async () => {
  await withPeople(async ({ dialog, row }) => {
    await row(MOSS).waitFor();
    assert.equal(await dialog.locator("[data-account]").count(), 3);
    const cases = [
      [RIVET, ["Rivet", "You", "Owner", "On", "1 device"]],
      [MOSS, ["Moss", "Viewer", "On", "Garden", "2 devices"]],
      ["account-kite", [MARKUP, "Viewer", "Off", "0 devices"]],
    ];
    for (const [id, parts] of cases) {
      const words = await row(id).locator("summary").textContent();
      for (const part of parts) assert.ok(words.includes(part), `${part}: ${words}`);
      assert.equal(words.includes("You"), id === RIVET, words);
    }
    assert.equal(await dialog.locator(".people img, .people b").count(), 0);
    assert.equal(await dialog.getByRole("button", { name: "Add a person" }).count(), 0);
  });
});

test("the owner's words name people, mailboxes, devices and settings, and the old words of them are gone", async () => {
  await withPeople(async ({ open }) => {
    const moss = await open(MOSS);
    // The words under each label of the role, read from the row itself: one for each of the three roles.
    const said = await moss.locator('[data-field="role"] small').evaluateAll(nodes => nodes.map(node => node.textContent));
    assert.equal(said.length, 3);
    assert.equal(said[0], "All that an operator may do. Also manages people, mailboxes, devices, and settings.");
    // The old words of the owner named roles, mail grants, any device and room members, and named no person or mailbox.
    assert.ok(!/accounts, roles|mail grants|any device|room members/.test(await moss.textContent()));
  });
});

test("a change is asked about, sent once with the revision, and shown only after the answer", async () => {
  const cases = [
    ["Operator", { role: "operator" }, "Operator"],
    ["Workshop", { mail: ["box-1", "box-2"] }, "Workshop"],
    ["May sign in", { enabled: false }, "Off"],
  ];
  for (const [name, change, fact] of cases) {
    let release;
    const held = new Promise(resolve => { release = resolve; });
    await withPeople(async ({ sends, open, row, choice, save, says }) => {
      await open(MOSS);
      const facts = row(MOSS).locator("summary");
      const before = await facts.textContent();
      await choice(MOSS, name).click();
      await row(MOSS).getByText("This ends all sign-ins of Moss").waitFor();
      assert.deepEqual(sends, [], "the choice alone sends nothing");
      await save(MOSS).dblclick();
      await row(MOSS).getByText("Saving").waitFor();
      assert.equal(await facts.textContent(), before, "the answer is not there yet");
      release();
      await facts.filter({ hasText: fact }).waitFor();
      await says(MOSS, /\S/);
      assert.deepEqual(sends, [["/api/accounts/update", { account: MOSS, revision: 4, ...change }]], name);
    }, { answer: async () => { await held; } });
  }
});

test("a second change of a row goes with the new revision", async () => {
  await withPeople(async ({ sends, open, choice, save, says }) => {
    await open(MOSS);
    for (const name of ["Operator", "Workshop"]) {
      await choice(MOSS, name).click();
      await save(MOSS).click();
      await says(MOSS, /\S/);
    }
    assert.deepEqual(sends.map(([, { revision }]) => revision), [4, 5]);
  });
});

test("a refusal is words in the row, and the choice goes back", async () => {
  const refuse = (status, error) => () => ({ status, json: { error } });
  const cases = [
    ["last_owner", RIVET, "Owner", refuse(409, "last_owner"), "One owner must stay."],
    ["another refusal", MOSS, "Viewer", refuse(503, "unavailable"), /\S/],
    // Another device made this person an owner after the list came.
    ["stale", MOSS, "Owner", (_, site) => {
      Object.assign(site.accounts[1], { role: "owner", revision: 5 });
      return refuse(409, "stale")();
    }, "Changed on another device."],
  ];
  for (const [what, id, after, answer, words] of cases) {
    await withPeople(async ({ sends, open, row, choice, save, says }) => {
      await open(id);
      await choice(id, "Operator").click();
      await save(id).click();
      await says(id, words);
      assert.equal(await choice(id, after).isChecked(), true, what);
      assert.ok((await row(id).locator("summary").textContent()).includes(after), what);
      assert.equal(sends.length, 1, what);
    }, { answer });
  }
});

test("with links the page holds no command, and one plain sentence points to the guide", async () => {
  await withPeople(async ({ sends, open, row }) => {
    const moss = await open(MOSS);
    // The terminal is the only way here, so the command leaves and one plain sentence stays with the link.
    assert.equal(await moss.getByRole("button", { name: "New link" }).count(), 0);
    assert.equal(await moss.getByRole("button", { name: "Make a sign-in link" }).count(), 0, "the page makes no link here");
    assert.equal(await moss.getByRole("button", { name: /^Copy/ }).count(), 0);
    const words = await moss.locator(".account-link").textContent();
    assert.ok(words.includes(`To make a sign-in link for Moss, use the computer that runs Parlor Room (account ID: ${MOSS}).`), words);
    const link = moss.locator(".account-link a");
    assert.equal(await link.count(), 1);
    assert.equal(await link.textContent(), "How to make a sign-in link");
    // The guide that holds the command is this one, and not the page of the linking of agents, which has no command.
    assert.equal(await link.getAttribute("href"),
      "https://github.com/fatherdoctor/parlor-room/blob/main/docs/sign-in.md");
    assert(!/parlor-room|CONFIG|--account|enroll-device/.test(await row(MOSS).textContent()),
      "no command of the terminal stands in the row");
    assert.deepEqual(sends, []);

    // An account that is off has no link, and the sentence of the terminal does not stand for it.
    const kite = await open("account-kite");
    assert.ok((await kite.locator(".account-link").textContent()).includes("Turn access on first."));
    assert.equal(await kite.locator(".account-link a").count(), 0);
  });
});

test("a server that has no accounts yet leaves the part out, and a failure can be tried again", async () => {
  await withPeople(async ({ page, dialog }) => {
    await page.waitForTimeout(200);
    assert.equal(await dialog.locator(".people").count(), 0);
  }, { list: () => ({ status: 503, json: { error: "not_built" } }) });

  let calls = 0;
  await withPeople(async ({ dialog, row }) => {
    await dialog.getByRole("button", { name: "Try again" }).click();
    await row(MOSS).waitFor();
  }, { list: () => calls++ ? undefined : { status: 500, json: { error: "broken" } } });
});

test("the words after a person is added name the way this site has, and no command stands in them", async () => {
  // The answer of the server: the new row stands in the list then.
  const answer = ({ label }, site) => {
    site.accounts.push({ id: "account-juniper", label, role: "viewer", enabled: true, mail: [], revision: 1, devices: 0 });
    return { json: { ok: true } };
  };
  for (const [mode, words] of [
    [undefined, "Added as a viewer. Make the sign-in link on the computer that runs Parlor Room."],
    ["passkey", "Added as a viewer. Make a sign-in link in the new row."],
  ]) {
    await withPeople(async ({ dialog }) => {
      await dialog.getByLabel("Name of a new person").fill(" Juniper ");
      await dialog.getByRole("button", { name: "Add a person" }).click();
      await dialog.getByText(words).last().waitFor();
      // No command of the terminal stands in the words of this site.
      assert.ok(!/parlor-room|CONFIG/.test(await dialog.locator(".people").textContent()), words);
    }, { mode, site: { ...people(), can_add: true }, answer });
  }
});

test("with can_add a person is added by name, and the list then has the new row", async () => {
  await withPeople(async ({ sends, dialog, row }) => {
    await dialog.getByLabel("Name of a new person").fill(" Juniper ");
    await dialog.getByRole("button", { name: "Add a person" }).click();
    await row("account-juniper").waitFor();
    assert.deepEqual(sends, [["/api/accounts", { label: "Juniper" }]]);
  }, {
    site: { ...people(), can_add: true },
    answer: ({ label }, site) => {
      site.accounts.push({ id: "account-juniper", label, role: "viewer", enabled: true, mail: [], revision: 1, devices: 0 });
      return { json: { ok: true } };
    },
  });
});

test("a role is changed with the keyboard only, at 360 px, with full targets and nothing cut off", async () => {
  await withPeople(async ({ page, sends, dialog, row, choice, save, says, hasFocus }) => {
    const tabTo = async locator => {
      for (let press = 0; press < 100; press += 1) {
        if (await locator.count() && await hasFocus(locator)) return;
        await page.keyboard.press("Tab");
      }
      assert.fail("Tab does not reach it");
    };
    await row(MOSS).waitFor();
    await tabTo(row(MOSS).locator("summary"));
    await page.keyboard.press("Enter");
    await tabTo(choice(MOSS, "Viewer"));
    await page.keyboard.press("ArrowUp");
    await save(MOSS).waitFor();
    assert.equal(await choice(MOSS, "Operator").isChecked(), true);

    await tabTo(row(MOSS).getByRole("button", { name: "Cancel" }));
    await page.keyboard.press("Enter");
    await save(MOSS).waitFor({ state: "detached" });
    assert.equal(await hasFocus(choice(MOSS, "Viewer")), true);
    assert.deepEqual(sends, []);

    await page.keyboard.press("ArrowUp");
    await save(MOSS).waitFor();
    // The one sentence of the terminal stands in the row without a press.
    assert.ok((await row(MOSS).locator(".account-link").textContent()).includes("computer that runs Parlor Room"));
    assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true, "nothing scrolls sideways");
    for (const target of await row(MOSS).locator("summary, label, button").all()) {
      const box = await target.boundingBox();
      assert.ok(box.height >= 44 && box.width >= 44 && box.x >= 0 && box.x + box.width <= 360, JSON.stringify(box));
    }
    await choice(MOSS, "Operator").focus();
    await tabTo(save(MOSS));
    await page.keyboard.press("Enter");
    await says(MOSS, /\S/);
    assert.equal(await hasFocus(choice(MOSS, "Operator")), true);
    assert.deepEqual(sends, [["/api/accounts/update", { account: MOSS, revision: 4, role: "operator" }]]);
  }, { width: 360 });
});

test("in passkey mode the page makes the link, which ends with its time and with Settings", async () => {
  let seconds = 1;
  await withPeople(async ({ page, sends, row, open }) => {
    const moss = await open(MOSS);
    const make = moss.getByRole("button", { name: "Make a sign-in link" });
    const link = moss.locator("code").getByText("join-here");
    await make.click();
    await link.waitFor();
    await link.waitFor({ state: "detached" });
    seconds = 600;
    await make.click();
    await link.waitFor();
    await page.evaluate(() => document.getElementById("settings-dialog").close());
    await link.waitFor({ state: "detached" });
    assert.deepEqual(sends[0], ["/api/accounts/link", { account: MOSS }]);
    await page.evaluate(() => document.getElementById("settings-dialog").showModal());
    // The page makes the link itself, so the terminal has no part here: no button and no command.
    assert.equal(await moss.getByRole("button", { name: "Use the terminal" }).count(), 0);
    assert.ok(!(await moss.textContent()).includes("enroll-device"));
    assert.equal(await row("account-kite").locator("button").count(), 0, "no link for an account that is off");
  }, { mode: "passkey", answer: () => ({ json: { link: "join-here", seconds } }) });
});

test("each change that gives names itself, and a cancel or a missing passkey is said in the row", async () => {
  let word = "touch_needed";
  await withPeople(async ({ page, dialog, row, open, choice, save, says }) => {
    await page.evaluate(() => {
      Object.defineProperty(navigator, "credentials", { value: { get: async () => {
        window.title = document.getElementById("touch-title").textContent;
        throw new DOMException("No", "NotAllowedError");
      } } });
    });
    await open(MOSS);
    await open("account-kite");
    const cases = [
      [MOSS, "Operator", ": make Moss an Operator"],
      [MOSS, "Workshop", ": give Moss the mailbox Workshop"],
      [MOSS, "Garden", ""],
      [MOSS, "May sign in", ""],
      ["account-kite", "May sign in", `: turn on access for ${MARKUP}`],
    ];
    for (const [id, name, words] of cases) {
      const before = await choice(id, name).isChecked();
      await choice(id, name).click();
      await save(id).click();
      await says(id, "Cancelled. Nothing was changed.");
      assert.equal(await page.evaluate(() => window.title), `Confirm it is you${words}`);
      assert.equal(await choice(id, name).isChecked(), before, name);
    }
    await dialog.getByLabel("Name of a new person").fill("Juniper");
    await dialog.getByRole("button", { name: "Add a person" }).click();
    await dialog.getByText("Cancelled. Nothing was changed.").last().waitFor();
    await page.waitForFunction(() => window.title === "Confirm it is you: add Juniper");
    word = "passkey_needed";
    await choice(MOSS, "Operator").click();
    await row(MOSS).getByText("can sign in again with the passkey").waitFor();
    await save(MOSS).click();
    await says(MOSS, "Make your passkey");
  }, {
    mode: "passkey", site: { ...people(), can_add: true },
    answer: () => ({ status: word === "touch_needed" ? 401 : 403, json: { error: word, publicKey: { challenge: "AA" } } }),
  });
});
