// The code to scan: its cells against pictures of another program, its size at each limit, and how Settings draws it. All
// links are invented.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { FakeNode, fakeDocument, memoryStorage, settle } = require("./test_device_prefs.js");
const { web } = require("./web_source.js");

// Preact can look for these once, when it is imported, so they are here before any page module.
globalThis.requestAnimationFrame = callback => setTimeout(callback, 0);
globalThis.cancelAnimationFrame = clearTimeout;
const load = name => import(pathToFileURL(path.join(web, name)).href);

// The three pictures and their texts are data of another project, written there as hex and here as 0 and 1:
// https://github.com/forgesworn/qr, vectors/encode-vectors.json, entries auto6-M, auto8-M and full-v9,
// as of commit 7772d0c588c4. MIT license, Copyright (c) 2026 TheCryptoDonkey.
// The program that made each of them is ZXing "core" 3.5.3, which also chose the mask.
const PICTURES = [
  { program: "ZXing core 3.5.3", text: "hello world", rows: `
    1111 1110 0101 1011 1111 1
    1000 0010 0010 0010 0000 1
    1011 1010 1111 0010 1110 1
    1011 1010 1110 1010 1110 1
    1011 1010 1010 1010 1110 1
    1000 0010 1001 0010 0000 1
    1111 1110 1010 1011 1111 1
    0000 0000 1010 0000 0000 0
    1011 1110 0101 0011 1110 0
    0110 1101 0101 1111 1110 1
    1010 1111 0110 1110 0111 0
    1010 0100 0101 1100 1110 0
    0001 0111 1100 1110 0000 1
    0000 0000 1010 1000 1100 1
    1111 1110 0001 0010 0011 0
    1000 0010 1000 0101 0111 1
    1011 1010 1001 0011 0000 1
    1011 1010 1100 1111 1100 0
    1011 1010 1100 1001 0010 0
    1000 0010 0110 1100 1110 0
    1111 1110 1101 1010 1001 0` },
  { program: "ZXing core 3.5.3", text: `https://example.com/j/#${"x".repeat(40)}`, rows: `
    1111 1110 0100 1000 1110 0100 1101 0011 1111 1
    1000 0010 1110 1100 1100 0101 1011 0010 0000 1
    1011 1010 0101 0000 0011 0010 1010 1010 1110 1
    1011 1010 0110 1000 0010 1011 1010 0010 1110 1
    1011 1010 1001 1010 0001 0101 0111 1010 1110 1
    1000 0010 0010 0011 1101 0011 0101 1010 0000 1
    1111 1110 1010 1010 1010 1010 1010 1011 1111 1
    0000 0000 0100 1000 1111 0001 0101 1000 0000 0
    1010 1010 0100 0010 1011 0001 1100 0000 1001 0
    0000 1100 1000 0111 1011 0001 1110 1010 0110 1
    1110 0110 0001 0001 1010 0011 1110 1110 1011 1
    1100 0100 1011 1100 1101 0100 1111 0001 1001 0
    1011 1111 1000 0001 0100 0101 0101 1110 0101 1
    0100 1001 0110 1010 1010 1110 1000 1010 0000 1
    0001 1110 0010 0010 1100 1010 0010 1001 0011 1
    1011 0001 1011 1011 0001 0110 0101 1100 1001 0
    1110 0010 1100 1011 0001 1010 0101 0111 0100 0
    0110 1101 1000 0001 0001 1011 0010 1010 0110 1
    0100 0011 1101 0000 0011 1010 0100 1000 1011 1
    0011 1101 1101 0101 0100 1101 0111 0101 1001 0
    0001 0110 1010 1010 0101 0100 1101 1110 0100 0
    0111 1000 1000 1100 1110 1010 0000 1111 0100 1
    0110 1111 0101 0100 1010 1100 0010 1001 0011 1
    0010 0100 0110 0101 0111 0000 1101 0100 1001 0
    1010 0111 0100 0101 1011 0001 1100 0111 0100 0
    0100 0000 1101 0001 1011 0001 1010 1010 0111 1
    1001 1011 0111 1101 1010 0011 1000 1010 1011 1
    0100 0001 0000 1010 1101 0100 1111 0001 1000 1
    1011 0110 0001 1111 0100 0101 1111 1111 1101 0
    0000 0000 1100 1010 1010 1110 0000 1000 1100 1
    1111 1110 0001 1100 1100 1010 1011 1010 1101 1
    1000 0010 0110 0001 0001 0110 0100 1000 1101 0
    1011 1010 1000 0001 0001 1011 1100 1111 1100 0
    1011 1010 0101 0101 0001 1011 0010 0001 1110 1
    1011 1010 1101 1010 0011 1010 1101 0000 1010 1
    1000 0010 0101 0001 0100 1101 0110 1111 1001 0
    1111 1110 1001 0000 0101 0101 1101 1010 0101 1` },
  // Version 9 has blocks of two lengths, and the version in its cells.
  { program: "ZXing core 3.5.3", text: [
    "achxtf2#hm9~n7w1cfi#", "h_cz4.06//xumeq2j6eq", "i3ty=d.ac6gvwo0bwf&5", "u1yj5jp3&0vzlj1v07f6", "_do/~&-yig?147p-1ve#",
    "of8znpjy-7d1p6v4xd?n", "/br1eymri1zy1h-r1l3f", "ta_k.z8r.9o67vi4o.3d", "hw0_#~qg8lspkf_8/s~x",
  ].join(""), rows: `
    1111 1110 0001 1100 0100 0011 1010 1111 0101 1001 1110 0011 1111 1
    1000 0010 0100 1010 0110 1011 0111 0101 0110 0110 1111 0010 0000 1
    1011 1010 1010 1110 0001 0001 0101 1101 1101 1101 1001 0010 1110 1
    1011 1010 1101 0100 1110 1001 0011 0110 0101 1110 0110 1010 1110 1
    1011 1010 1110 0111 0110 0111 1111 1010 1000 1100 1110 0010 1110 1
    1000 0010 1001 0010 0100 0000 1000 1100 1110 1110 1110 0010 0000 1
    1111 1110 1010 1010 1010 1010 1010 1010 1010 1010 1010 1011 1111 1
    0000 0000 1111 1100 1110 0110 1000 1001 1010 0101 1001 0000 0000 0
    1011 1110 0110 0001 1000 1101 1111 1110 0011 1011 0011 1011 1110 0
    0011 1001 1011 1111 1110 0011 1111 1011 1101 1101 1111 0000 1011 1
    1110 1111 0100 1011 0101 1010 0110 0101 0010 0010 1000 0111 1010 0
    1100 0100 0101 1101 0001 0111 1000 1001 1011 0100 1101 0111 0000 0
    0000 1110 0000 1010 1101 0000 0011 0011 0000 1011 0111 0000 1111 0
    1010 0001 1111 0000 1010 1010 0100 1110 1001 0000 1111 0100 0110 1
    1010 1011 0010 1111 1101 0000 0101 0000 1011 1011 0000 1011 0000 0
    0000 1001 0111 1100 1100 1100 1101 1110 1011 0000 1101 0101 0101 1
    1100 1010 0001 0011 1001 1001 0011 1010 0010 1011 0101 1101 1010 1
    1011 1001 0011 0110 0111 0110 1111 1010 0101 0101 1110 0101 1111 1
    0011 0011 1010 0100 1111 0100 0111 0000 0111 0110 1001 0010 1101 0
    1010 1101 0111 0011 1101 0011 1101 1111 1100 0001 1000 1101 0000 0
    0100 0011 0000 1001 1111 0001 1010 0110 0011 1111 0010 1100 1111 1
    1001 1101 0100 0110 1110 1011 1001 1010 1000 0100 1111 0100 0011 1
    0010 0011 1111 1010 0110 1000 0100 0101 0111 1010 1001 1011 1010 0
    0100 1100 0100 1111 1011 1000 1101 0011 1101 0101 1110 0110 0001 1
    1101 1111 1110 1001 0101 1000 1111 1111 0110 1111 0001 1111 1111 1
    1010 1000 1111 1111 0010 1010 1000 1111 1001 0001 1111 1000 1001 1
    1111 1010 1111 1100 0110 1100 1010 1100 0011 1110 1000 1010 1110 0
    0000 1000 1010 1000 1001 0101 1000 1010 1101 0100 1100 1000 1101 1
    1010 1111 1100 0110 1111 0000 1111 1111 0001 1110 0110 1111 1011 0
    1110 0000 0000 0011 1000 1011 0011 0111 0101 1100 1011 1001 1101 1
    1011 1111 1101 0000 1001 0100 0100 1000 0011 1110 1100 1001 1010 0
    1000 1000 0101 0101 0110 1101 1010 0101 1100 0111 1111 0110 1101 0
    1010 0011 1011 1000 1100 1000 0100 0011 0111 1100 0010 0001 0010 0
    1011 0000 1000 1100 0101 0111 0100 1111 0001 1100 0011 1111 1011 1
    0111 0110 0001 0000 1111 1100 1111 1100 0110 0111 0000 1100 1011 0
    0011 0101 1000 0100 0100 1000 1111 0101 1100 0001 1111 0010 0000 1
    0011 1010 0111 1000 0100 1001 0100 0001 0011 1010 0010 0100 0111 1
    0111 1000 0101 1101 0101 0001 1110 0011 1001 0001 1111 1010 1100 1
    0100 0110 0101 0100 0111 1010 1011 1101 0011 1110 1000 1000 0110 0
    1001 0000 0101 0011 0100 0110 1010 0010 1110 0101 1111 1010 1101 1
    1011 0010 0110 0001 0101 1000 0100 0110 0101 1000 0010 0001 0011 1
    1011 0001 0110 0000 0001 1011 0111 1110 1001 0101 0010 1010 1010 1
    1101 1110 1000 0111 0110 0010 1100 1101 0000 1010 0100 0000 1000 0
    0110 0001 0010 1011 0011 1010 1011 0110 1001 0001 1001 0111 1101 1
    0001 0011 1000 1110 1001 0001 1111 1001 0011 1100 0110 1111 1110 0
    0000 0000 1100 0010 0001 1111 1000 1111 1000 1100 1010 1000 1010 1
    1111 1110 0100 1001 1111 0111 1010 1001 1110 0010 1101 1010 1001 0
    1000 0010 1001 0011 0000 0100 1000 1001 1000 0101 1000 1000 1100 0
    1011 1010 1111 1011 0011 0100 1111 1011 0101 1011 0110 1111 1111 0
    1011 1010 1111 1000 0000 1101 0001 0010 1101 1100 1111 1001 0100 1
    1011 1010 1111 1001 1110 1101 0111 0001 1010 1110 1100 0111 1101 1
    1000 0010 0100 1000 1101 1101 0110 1011 1110 0011 1101 1001 1101 0
    1111 1110 1111 1100 0111 0000 1000 0100 0001 1100 0001 1010 1110 0` },
];

test("the cells are those of the known pictures", async () => {
  const { qrCells } = await load("access/qr.js");
  for (const { program, text, rows } of PICTURES) {
    const known = rows.trim().split("\n").map(row => row.replaceAll(" ", ""));
    assert.deepEqual(qrCells(text).map(row => row.join("")), known, `${text.slice(0, 30)}, ${program}`);
  }
});

// From the tables of the standard, the highest bit first.
const LONGEST = [14, 26, 42, 62, 84, 106, 122, 152, 180, 213];
const FORMATS_M = ["101010000010010", "101000100100101", "101111001111100", "101101101001011", "100010111111001",
  "100000011001110", "100111110010111", "100101010100000"];
const VERSION_BITS = { 7: "000111110010010100", 8: "001000010110111100", 9: "001001101010011001", 10: "001010010011010011" };

test("each version holds its longest text, says its format and version twice, and one more byte needs the next", async () => {
  const { qrCells } = await load("access/qr.js");
  for (const [index, longest] of LONGEST.entries()) {
    const version = index + 1;
    for (const length of [(LONGEST[index - 1] ?? 0) + 1, longest]) {
      const name = `${length} bytes`;
      const cells = qrCells("a".repeat(length));
      const size = 17 + 4 * version;
      assert.deepEqual([cells.length, ...new Set(cells.map(row => row.length))], [size, size], name);
      const read = places => places.map(([row, column]) => cells[row][column]).join("");
      const count = (from, to) => Array.from({ length: Math.abs(to - from) + 1 }, (_, step) => from + Math.sign(to - from) * step);
      const near = read([...[...count(0, 5), 7, 8].map(column => [8, column]), ...[7, ...count(5, 0)].map(row => [row, 8])]);
      const far = read([...count(size - 1, size - 7).map(row => [row, 8]), ...count(size - 8, size - 1).map(column => [8, column])]);
      assert.ok(FORMATS_M.includes(near), `${name}: ${near} is a format of level M`);
      assert.equal(far, near, name);
      if (version < 7) continue;
      const places = count(17, 0).map(bit => [Math.floor(bit / 3), size - 11 + bit % 3]);
      assert.equal(read(places), VERSION_BITS[version], name);
      assert.equal(read(places.map(([row, column]) => [column, row])), VERSION_BITS[version], name);
    }
  }
  assert.equal(qrCells("a".repeat(LONGEST.at(-1) + 1)), null, "a longer text has no code");
  assert.equal(qrCells("é".repeat(107)), null, "the bytes count, not the letters");
  // The mark for UTF-8 has 12 bits: 12 bytes still fit in version 1, and 14 do not.
  assert.deepEqual([6, 7].map(count => qrCells("é".repeat(count)).length), [21, 25], "text that is not ASCII says so");
});

test("Settings draws the code of the link, dark on white with four light cells around it, or the text alone", async () => {
  const doc = fakeDocument([["div", "host"]]);
  doc.createElementNS = (space, tag) => doc.createElement(tag);
  doc.removeEventListener = () => {};
  let link;
  Object.assign(globalThis, {
    document: doc, localStorage: memoryStorage(),
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ link, seconds: 600 }) }),
  });
  const { qrCells } = await load("access/qr.js");
  const { setMe } = await load("core/me.js");
  const { html, render } = await load("vendor/preact-htm.js");
  const { DevicesSetting } = await load("access/devices.js");
  setMe({ account: "kite", label: "Kite", role: "viewer", revision: 1, capabilities: ["read"], mail: [], mode: "passkey", passkeys: [],
    devices: [{ id: "here", issued: 1764763200, last_used_day: "2025-12-20", this_device: true }] });
  const host = doc.getElementById("host");
  render(html`<${DevicesSetting} />`, host);
  await settle();
  const all = tag => host.all(node => node instanceof FakeNode && node.localName === tag);
  try {
    assert.equal(all("svg").length, 0);
    for (const [secret, drawn] of [[43, true], [300, false]]) {
      link = `https://parlor.example:8447/#passkey=${"x".repeat(secret)}`;
      const [button] = all("button");
      for (const callback of button.listeners.click) callback.call(button, { type: "click", target: button, detail: 1 });
      await settle();
      assert.deepEqual(all("code").map(node => node.textContent), [link]);
      assert.equal(all("svg").length, drawn ? 1 : 0, `${link.length} characters`);
      if (!drawn) continue;

      const [svg] = all("svg");
      assert.ok(svg.getAttribute("role") === "img" && svg.getAttribute("aria-label"), "a screen reader has words for it");
      const cells = qrCells(link);
      const side = cells.length + 8;
      assert.equal(svg.getAttribute("viewBox"), `0 0 ${side} ${side}`);
      const [ground] = all("rect");
      const [dark] = all("path");
      assert.deepEqual(["width", "height", "fill"].map(name => ground.getAttribute(name)), [String(side), String(side), "white"]);
      assert.equal(dark.getAttribute("fill"), "black");
      const seen = cells.map(row => row.map(() => 0));
      for (const [, x, y, width] of dark.getAttribute("d").matchAll(/M(\d+) (\d+)h(\d+)v1h-\d+z/g)) {
        for (let step = 0; step < Number(width); step += 1) seen[y - 4][x - 4 + step] += 1;
      }
      assert.deepEqual(seen, cells, "each dark cell is drawn once");
    }
  } finally {
    render(null, host);
    await settle();
  }
});
