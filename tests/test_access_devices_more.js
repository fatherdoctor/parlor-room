// Settings, "Devices": signing out a box and where the focus goes after it, and the phone + desktop browser checks
// at 360 px and 1280 px. These four checks are apart from tests/test_access_devices.js so that each of the two files
// stays at most 600 working lines. This file takes its helpers (start, device, passkey, person, everybody) from that
// file, which starts no test of its own when this file is started. That file does not load this one, so that
// no check runs twice: start both files to run all fifteen. The browser check needs Playwright and Chromium
// (CHROMIUM_PATH for a system browser) and is skipped without them; the other three need no browser. All people and
// devices are invented.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { settle } = require("./test_device_prefs.js");
const { serveApp } = require("./web_source.js");
const { device, everybody, passkey, person, start } = require("./test_access_devices.js");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  // The browser check needs it; the other checks of this file need no browser.
}

// The status of the whole section, below all boxes: the line of each box has the same role and stands before it.
const pageStatus = page => page.host.all(node => node.getAttribute("role") === "status").at(-1).textContent;
const WHOLE = /device is signed out/i;
const STAYS = /other sign-in.*this browser stays signed in/i;

test("two sign-ins of the same kind with one passkey sign out both, except the one in use", async () => {
  // Neither in use: Sign out revokes both, box turns signed out and focus moves to Remove.
  const both = await start("viewer", {
    devices: [
      device("d-here", { name: "iPhone", kind: "phone", passkey: "p-phone", this_device: true }),
      device("d-pc-1", { name: "Windows PC", kind: "computer", passkey: "p-pc" }),
      device("d-pc-2", { name: "Windows PC", kind: "computer", passkey: "p-pc" }),
    ],
    answers: [200, 200],
    more: {
      mode: "passkey",
      passkeys: [
        passkey("p-phone", "My phone", { kind: "phone", this: true }),
        passkey("p-pc", "Office PC", { kind: "computer" }),
      ],
    },
  });
  const pc = () => both.rows()[1];
  assert.match(pc().textContent, /Signed in 2 times/);
  await both.press(pc(), "Sign out");
  await both.press(pc(), "Sign out");
  assert.deepEqual(
    both.asked.filter(([url]) => url === "/api/devices/revoke"),
    [["/api/devices/revoke", { device: "d-pc-1" }], ["/api/devices/revoke", { device: "d-pc-2" }]],
  );
  assert.match(pc().textContent, /Signed out\. Its passkey still works\./);
  assert.equal(both.doc.activeElement.textContent, "Remove");
  assert.match(pageStatus(both), WHOLE);
  assert.doesNotMatch(pageStatus(both), STAYS);
  await both.end();

  const cross = await start("viewer", {
    devices: [device("here", { this_device: true }),
      device("one", { name: "Mac", kind: "computer", passkey: "phone" }),
      device("two", { name: "Windows PC", kind: "computer", passkey: "phone" })],
    more: { mode: "passkey", passkeys: [passkey("phone", "My phone", { kind: "phone" })] },
  });
  const shared = cross.rows().find(row => /Signed in 2 times/.test(row.textContent));
  assert.ok(shared);
  await cross.press(shared, "Sign out");
  await cross.press(shared, "Sign out");
  assert.deepEqual(cross.asked.filter(([url]) => url === "/api/devices/revoke"),
    [["/api/devices/revoke", { device: "one" }], ["/api/devices/revoke", { device: "two" }]]);
  await cross.end();

  // The second of the two fails: the box keeps its question and says why, and nothing says that the device is signed out.
  const partly = await start("viewer", {
    devices: [device("here", { this_device: true }),
      device("one", { name: "Mac", kind: "computer", passkey: "phone" }),
      device("two", { name: "Windows PC", kind: "computer", passkey: "phone" })],
    answers: [200, 503],
    more: { mode: "passkey", passkeys: [passkey("phone", "My phone", { kind: "phone" })] },
  });
  const rest = () => partly.rows().find(row => /Signs in with the passkey of My phone/.test(row.textContent));
  await partly.press(rest(), "Sign out");
  await partly.press(rest(), "Sign out");
  assert.match(rest().textContent, /Could not sign out the device/);
  assert.deepEqual(partly.buttons(rest()).map(node => node.textContent), ["Cancel", "Sign out"]);
  assert.doesNotMatch(partly.host.textContent, /The device is signed out\./);
  assert.equal(pageStatus(partly), "", "the box itself says what is left");
  await partly.press(rest(), "Sign out");
  assert.equal(rest(), undefined);
  assert.deepEqual(partly.asked.filter(([url]) => url === "/api/devices/revoke").map(([, body]) => body.device), ["one", "two", "two"]);
  assert.match(partly.host.textContent, /The device is signed out\./);
  await partly.end();

  // One in use: Sign out revokes only the others and keeps this browser signed in. In the last case the second of the
  // others fails first, and a second try ends it.
  for (const { others, answers, revoked } of [
    { others: ["d-other"], answers: [200], revoked: ["d-other"] },
    { others: ["d-other", "d-third"], answers: [200, 200], revoked: ["d-other", "d-third"] },
    { others: ["d-other", "d-third"], answers: [200, 503, 200], revoked: ["d-other", "d-third", "d-third"] },
  ]) {
    const name = JSON.stringify(answers);
    const withHere = await start("viewer", {
      devices: [
        device("d-here", { name: "Windows PC", kind: "computer", passkey: "p-pc", this_device: true }),
        ...others.map(id => device(id, { name: "Windows PC", kind: "computer", passkey: "p-pc" })),
      ],
      answers: [...answers],
      more: { mode: "passkey", passkeys: [passkey("p-pc", "Office PC", { kind: "computer", this: true })] },
    });
    const hereBox = () => withHere.rows()[0];
    assert.match(hereBox().textContent, new RegExp(`You are here.*Signed in ${others.length + 1} times`), name);
    await withHere.press(hereBox(), "Sign out");
    await withHere.press(hereBox(), "Sign out");
    if (answers.includes(503)) {
      assert.match(hereBox().textContent, /You are here.*Signed in 2 times.*Could not sign out/, name);
      assert.equal(pageStatus(withHere), "", name);
      await withHere.press(hereBox(), "Sign out");
    }
    assert.deepEqual(
      withHere.asked.filter(([url]) => url === "/api/devices/revoke"),
      revoked.map(id => ["/api/devices/revoke", { device: id }]),
      name,
    );
    assert.doesNotMatch(hereBox().textContent, /\d times/, name);
    assert.match(hereBox().textContent, /You are here.*Signed in now/, name);
    assert.match(pageStatus(withHere), STAYS, name);
    assert.doesNotMatch(pageStatus(withHere), WHOLE, name);
    assert.equal(withHere.doc.activeElement.textContent, "Sign out", name);
    await withHere.end();
  }
});

test("a sign-out asks once, and the row goes only after the answer", async () => {
  let answer;
  const page = await start("viewer", { answers: [undefined, 503, 403, new Promise(resolve => { answer = resolve; })] });
  const old = () => page.rows()[1];
  await page.press(old(), "Sign out");
  assert.equal(page.doc.activeElement.textContent, "Cancel");
  await page.press(old(), "Cancel");
  assert.equal(page.doc.activeElement, page.buttons(old())[0], "the focus is on the button that asked");
  assert.deepEqual(page.asked, []);

  await page.press(old(), "Sign out");
  const said = new Set();
  for (let turn = 0; turn < 3; turn += 1) {
    await page.press(old(), "Sign out");
    assert.equal(page.rows().length, 2, "a failure keeps the row");
    said.add(old().all(node => node.getAttribute("role") === "status")[0].textContent);
  }
  assert.doesNotMatch(old().textContent, /this device/i);
  assert.equal(said.size, 3, "each kind of failure has its own reason");
  assert.ok(!said.has(""));

  await page.press(old(), "Sign out");
  await page.press(old(), "Sign out");
  assert.equal(page.rows().length, 2, "no answer yet");
  assert.deepEqual(page.asked, Array(4).fill(["/api/devices/revoke", { device: "own-old" }]), "a second press sends nothing");
  answer(200);
  await settle();
  assert.equal(page.rows().length, 1);
  assert.equal(page.doc.activeElement, page.buttons(page.rows()[0])[0], "focus moves to the remaining box");
  await page.end();

  // With no box left at all, the heading takes the focus.
  const last = await start("viewer", { devices: [device("only-old")], answers: [200] });
  await last.press(last.rows()[0], "Sign out");
  await last.press(last.rows()[0], "Sign out");
  assert.equal(last.rows().length, 0);
  assert.equal(last.doc.activeElement.localName, "h3", "with no box left the heading has the focus");
  await last.end();
});

test("after a row goes the focus is on its neighbor, or where the person went", async () => {
  let answer;
  const page = await start("owner", { answers: [404, 200, new Promise(resolve => { answer = resolve; })] });
  const row = place => page.rows()[place];
  const signOut = async place => {
    await page.press(row(place), "Sign out");
    await page.press(row(place), "Sign out");
  };
  // The rows: own-here, own-old, moss-one, moss-two, scout-one.
  await signOut(1);
  assert.equal(page.rows().length, 4, "404 is gone already");
  assert.equal(page.doc.activeElement, page.buttons(row(1))[0], "the next row, of another person");
  await signOut(3);
  assert.equal(page.rows().length, 3);
  assert.equal(page.doc.activeElement, page.buttons(row(2))[0], "the row before, when it was the last one");
  assert.deepEqual(page.host.all(node => node.localName === "h4").map(node => node.textContent), ["<b>Moss</b>"]);
  await signOut(2);
  const elsewhere = page.doc.getElementById("elsewhere");
  elsewhere.focus();
  answer(200);
  await settle();
  assert.equal(page.rows().length, 2);
  assert.equal(page.doc.activeElement, elsewhere);
  // The list of the server still has the rows when it is asked again, as an answer from before would.
  page.doc.fire("settings-open");
  await settle();
  assert.equal(page.rows().length, 2, "an old answer brings no row back");
  await page.end();
});

test("at 360 px and 1280 px the colored boxes fit, buttons have room, and contrast holds in light and dark", { skip: !chromium && "Playwright is not installed" }, async () => {
  const origin = "http://localhost";
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const mine = {
      ...person("owner", [
        device("own-here", { name: "Linux computer", kind: "computer", passkey: "p1", this: true, this_device: true }),
        device("own-phone", { name: "iPhone", kind: "phone", passkey: "p2", last_used_day: "2025-12-20" }),
      ]),
      mode: "passkey",
      passkeys: [
        passkey("p1", "Office PC", { kind: "computer", this: true }),
        passkey("p2", "My phone", { kind: "phone" }),
        passkey("p3", "My tablet", { kind: "tablet", last_used_day: "2025-12-12" }),
      ],
    };
    const list = { ...everybody, accounts: everybody.accounts.map(account => ({ ...account, label: account.label.repeat(4) })) };

    for (const [width, colorScheme] of [[360, "dark"], [360, "light"], [1280, "dark"], [1280, "light"]]) {
      const phone = width < 705;
      const context = await browser.newContext({ viewport: { width, height: 740 }, colorScheme, isMobile: phone, hasTouch: phone });
      const page = await context.newPage();
      await page.addInitScript(() => { window.EventSource = class extends EventTarget { close() {} }; });
      await page.route(`${origin}/**`, route => {
        const { pathname } = new URL(route.request().url());
        if (pathname === "/api/me") return route.fulfill({ json: mine });
        if (pathname === "/api/accounts") return route.fulfill({ json: list });
        if (pathname === "/api/devices/revoke") return route.fulfill({ json: { ok: true } });
        if (pathname === "/api/sessions") {
          return route.fulfill({ json: { site: { name: "Example site" }, sessions: [{ id: "desk", label: "Desk", kind: "room", form: "group", room_kind: "local" }] } });
        }
        if (pathname.startsWith("/api/")) return route.fulfill({ status: 404, json: { error: "none" } });
        return serveApp(route, pathname);
      });
      await page.goto(`${origin}/`);
      await page.waitForFunction(() => document.documentElement.dataset.look && document.getElementById("settings-dialog"));
      if (!await page.locator("#rail-settings").isVisible()) await page.locator("#open-sessions").click();
      await page.locator("#rail-settings").click();
      const dialog = page.locator("#settings-dialog");
      if (!phone) await dialog.getByRole("navigation", { name: "Settings sections" }).getByRole("button", { name: "Devices" }).click();
      const boxes = dialog.locator(".dv");
      await boxes.nth(5).waitFor();
      assert.equal(await dialog.getByRole("heading", { name: "This device" }).count(), 0, "no This device section");
      assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), `${width} ${colorScheme}: no horizontal scroll`);

      const here = boxes.first();
      const logout = here.getByRole("button", { name: "Sign out", exact: true });
      await logout.click();
      const cancel = here.getByRole("button", { name: "Cancel" });
      assert.ok(await cancel.evaluate(node => node === document.activeElement));
      if (phone) await cancel.click();
      else await page.keyboard.press("Escape");
      await cancel.waitFor({ state: "detached" });
      assert.ok(await logout.evaluate(node => node === document.activeElement));

      // At phone width, action buttons sit under the text side by side at >= 44px high.
      if (phone) {
        const phoneBox = boxes.nth(1);
        const [body, signOut, remove] = await Promise.all([
          phoneBox.locator(".dv-body").boundingBox(),
          phoneBox.getByRole("button", { name: "Sign out" }).boundingBox(),
          phoneBox.getByRole("button", { name: "Remove" }).boundingBox(),
        ]);
        assert.ok(signOut.y >= body.y + body.height - 1, "buttons sit under text on phone");
        assert.ok(Math.abs(signOut.y - remove.y) < 2, "buttons stand side by side");
        assert.ok(signOut.height >= 44 && remove.height >= 44, "at least 2.75rem high");
      }

      // The fold of "Add a device" is closed at first; open it so that the button is there to measure and to hover.
      const deviceFold = dialog.locator("details.device-fold");
      if (!(await deviceFold.evaluate(node => node.open))) await deviceFold.locator("summary").click();

      // Check real rendered contrast (>= 4.5:1) on box text, pills, and buttons in both schemes.
      const ratios = await dialog.evaluate(() => {
        const parse = value => {
          const nums = value.match(/\d+(\.\d+)?/g).map(Number);
          if (value.startsWith("color(srgb")) return [nums[0] * 255, nums[1] * 255, nums[2] * 255, nums[3] ?? 1];
          return [nums[0], nums[1], nums[2], nums[3] ?? 1];
        };
        const over = (fg, bg) => {
          const a = fg[3] ?? 1;
          return [0, 1, 2].map(i => fg[i] * a + bg[i] * (1 - a));
        };
        const lum = rgb => rgb.slice(0, 3).map(v => {
          const c = v / 255;
          return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
        }).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
        const ratio = (a, b) => {
          const [low, high] = [lum(a), lum(b)].sort((x, y) => x - y);
          return (high + 0.05) / (low + 0.05);
        };
        const panel = parse(getComputedStyle(document.getElementById("settings-dialog")).backgroundColor);
        const out = [];
        const addBtn = document.querySelector("#settings-dialog .device-fold .device-add > button:first-child");
        if (addBtn) {
          const style = getComputedStyle(addBtn);
          const rawBg = parse(style.backgroundColor);
          const bg = (rawBg[3] ?? 1) < 1 ? over(rawBg, panel) : rawBg;
          const fg = over(parse(style.color), bg);
          out.push([addBtn.textContent.trim(), ratio(fg, bg)]);
        }
        for (const box of document.querySelectorAll("#settings-dialog .dv")) {
          const boxBg = over(parse(getComputedStyle(box).backgroundColor), panel);
          for (const node of box.querySelectorAll(".nm, .st, .pill, button")) {
            const style = getComputedStyle(node);
            const rawBg = parse(style.backgroundColor);
            const bg = (rawBg[3] ?? 1) < 1 ? over(rawBg, boxBg) : rawBg;
            const fg = over(parse(style.color), bg);
            out.push([node.textContent.trim().slice(0, 20), ratio(fg, bg)]);
          }
        }
        return out;
      });
      for (const [label, value] of ratios) {
        assert.ok(value >= 4.5, `${width} ${colorScheme} "${label}": contrast ${value.toFixed(2)} < 4.5`);
      }

      // "Add a device" keeps its accent ground and readable text on hover and while pressed in both schemes.
      if (!phone) {
        const add = dialog.getByRole("button", { name: "Add a device" });
        const addColors = () => add.evaluate(node => {
          const parse = value => {
            const nums = value.match(/\d+(\.\d+)?/g).map(Number);
            if (value.startsWith("color(srgb")) return [nums[0] * 255, nums[1] * 255, nums[2] * 255, nums[3] ?? 1];
            return [nums[0], nums[1], nums[2], nums[3] ?? 1];
          };
          const over = (fg, bg) => {
            const a = fg[3] ?? 1;
            return [0, 1, 2].map(i => fg[i] * a + bg[i] * (1 - a));
          };
          const lum = rgb => rgb.slice(0, 3).map(v => {
            const c = v / 255;
            return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
          }).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
          const ratio = (a, b) => {
            const [low, high] = [lum(a), lum(b)].sort((x, y) => x - y);
            return (high + 0.05) / (low + 0.05);
          };
          const panel = parse(getComputedStyle(document.getElementById("settings-dialog")).backgroundColor);
          const style = getComputedStyle(node);
          const rawBg = parse(style.backgroundColor);
          const bg = (rawBg[3] ?? 1) < 1 ? over(rawBg, panel) : rawBg;
          const fg = over(parse(style.color), bg);
          return { bg: style.backgroundColor, color: style.color, filter: style.filter, contrast: ratio(fg, bg) };
        });
        const rest = await addColors();
        await add.hover();
        const hovered = await addColors();
        assert.equal(hovered.bg, rest.bg, `${width} ${colorScheme}: hover ground`);
        assert.equal(hovered.color, rest.color, `${width} ${colorScheme}: hover text`);
        assert.notEqual(hovered.filter, "none", `${width} ${colorScheme}: hover brightness`);
        assert.ok(hovered.contrast >= 4.5, `${width} ${colorScheme}: hover contrast ${hovered.contrast.toFixed(2)} < 4.5`);

        const [btnBox, titleBox] = await Promise.all([add.boundingBox(), dialog.locator("#devices-title").boundingBox()]);
        await page.mouse.move(btnBox.x + btnBox.width / 2, btnBox.y + btnBox.height / 2);
        await page.mouse.down();
        const pressed = await addColors();
        await page.mouse.move(titleBox.x + titleBox.width / 2, titleBox.y + titleBox.height / 2);
        await page.mouse.up();
        assert.equal(pressed.bg, rest.bg, `${width} ${colorScheme}: active ground`);
        assert.equal(pressed.color, rest.color, `${width} ${colorScheme}: active text`);
        assert.notEqual(pressed.filter, "none", `${width} ${colorScheme}: active brightness`);
        assert.ok(pressed.contrast >= 4.5, `${width} ${colorScheme}: active contrast ${pressed.contrast.toFixed(2)} < 4.5`);
      }

      // Sign out the second device (passkey-backed): turns signed out, keeping its box and moving focus to Remove.
      if (width === 360 && colorScheme === "dark") {
        await boxes.nth(1).getByRole("button", { name: "Sign out" }).tap();
        await boxes.nth(1).getByRole("button", { name: "Sign out" }).tap();
        await boxes.nth(1).getByText(/Signed out\. Its passkey still works/).waitFor();
        assert.ok(await boxes.nth(1).getByRole("button", { name: "Remove" }).evaluate(node => node === document.activeElement));
      }
      await context.close();
    }
  } finally {
    await browser.close();
  }
});
