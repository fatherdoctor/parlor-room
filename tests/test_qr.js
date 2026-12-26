// The square code of access/qr.js against pictures that other programs made, and its size, format and version at each
// limit. The links are invented. tests/test_access_devices.js has the drawing.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { pathToFileURL } = require("node:url");
const { web } = require("./web_source.js");

const load = () => import(pathToFileURL(path.join(web, "access/qr.js")).href);

// An invented link of the length that the page has: 43 letters after the "=".
const letters = Array.from({ length: 43 }, (_, at) => String.fromCharCode(97 + (at * 7) % 26)).join("");
const LINK = ["https://the-parlor-room.example.org/", "#passkey=", letters].join("");

// 1 is dark. The spaces only part the rows into tens.
const PICTURES = [
  {
    text: "QR Code Symbol",
    // Copied from segno 1.6.6, https://github.com/heuer/segno, tests/ref_matrix/iso-fig-1.txt: the first figure of the
    // standard, which segno makes too. License: BSD 3-Clause, Copyright (c) 2016 - 2025, Lars Heuer; its text is in NOTICE.
    program: "segno 1.6.6",
    rows: `
      1111111000 0110111111 1
      1000001010 0110100000 1
      1011101011 1010101110 1
      1011101010 1000101110 1
      1011101000 0010101110 1
      1000001000 1010100000 1
      1111111010 1010111111 1
      0000000011 0010000000 0
      1000001011 1101100111 0
      1000100011 1000100011 1
      0111011110 0110010001 0
      1101000010 1101010011 0
      0111111111 1000101101 1
      0000000010 0000001011 0
      1111111001 1111100011 0
      1000001000 1001101110 0
      1011101000 0011100011 1
      1011101001 0000101010 0
      1011101001 0010101001 1
      1000001000 0111011110 0
      1111111010 1100101001 0`,
  },
  {
    text: "made by another tool",
    program: "node-qrcode (the npm package qrcode), run by quickchart.io",
    rows: `
      1111111010 1100100011 11111
      1000001000 0101100010 00001
      1011101011 0001010010 11101
      1011101000 1011101010 11101
      1011101001 1000100010 11101
      1000001010 1011100010 00001
      1111111010 1010101011 11111
      0000000000 0100100000 00000
      1010001101 1110011001 00101
      0001000111 1111010011 01001
      1010111010 0101011000 11101
      0011110101 1010010010 01010
      1101001111 1101110011 01011
      0011000001 0001011011 01001
      1100011011 0100010001 10101
      0000100000 0001001110 00010
      1111111001 1111011111 11000
      0000000010 0010001000 10001
      1111111011 1011101010 11101
      1000001001 0110111000 11000
      1011101001 0001111111 11001
      1011101000 1001100100 10010
      1011101010 0100010001 11011
      1000001001 1001001101 01000
      1111111010 0111001111 00001`,
  },
  {
    // Four blocks, as for the links of the page.
    text: LINK,
    program: "node-qrcode (the npm package qrcode), run by quickchart.io",
    rows: `
      1111111000 0000100001 1001001011 0110111111 1
      1000001000 0111001010 0010000101 0010100000 1
      1011101010 0110100001 0000101001 1000101110 1
      1011101010 1001111011 0110100110 0100101110 1
      1011101010 0010110101 1001001010 1100101110 1
      1000001010 0001101100 1110000110 0010100000 1
      1111111010 1010101010 1010101010 1010111111 1
      0000000011 0110000011 0110001000 1110000000 0
      1011111000 0000110100 0011111101 0010111110 0
      1111010011 1000010111 0111101011 1111111010 1
      0111111001 0000101110 1100110101 0010110000 0
      1111000100 0011111010 1111101100 0111111101 0
      1100101100 0111111101 0010011101 1100000110 1
      0010000101 1001110000 1000110110 1000101111 1
      0100101101 0111101011 0100000000 1011011100 0
      1000110001 1110111001 1100101010 1000111100 0
      0011011001 1101010101 0010111011 0101010110 0
      0000000010 1001010101 1101010010 0110111111 1
      0101111011 0010100100 1100111110 1000101000 0
      1100000100 1100010111 0110010000 0101101100 0
      0101111100 1011110000 0100001010 1000000111 0
      0000110111 1110010011 1111100011 0111111001 1
      0000101110 0011111000 0000010110 1000110110 0
      1011110110 0110000001 1100100100 1101111101 0
      1011011100 0010101100 0011011111 0000000111 1
      0101000000 1101001001 1001010010 1100111101 1
      0100001011 0000101010 1100010111 1010000000 0
      1101010001 0010010001 1101001110 0110000100 0
      0010011011 1000010101 1011111011 0100000110 0
      1010100100 0011110100 0000000100 0111111001 1
      1000101010 0000011010 1011111111 0001101000 0
      1011000001 1000111010 0111000100 0101110101 0
      1001011000 0100100100 0011011101 0011111011 1
      0000000010 1001100011 1011000011 1010001001 1
      1111111000 1001100010 0010000101 0110101110 0
      1000001011 1010110001 1000001111 1110001101 0
      1011101011 1101110010 1111000100 0011111111 1
      1011101011 1111101001 1001011010 1101010010 0
      1011101010 1010110000 1010001100 0101111010 0
      1000001001 0010010011 1110000100 0110101101 0
      1111111010 0011100101 0010111101 1100111010 0`,
  },
];

// From the tables of the standard: the 15 bits of the format for level M and each mask, and the 18 bits of a version.
const FORMATS = [0x5412, 0x5125, 0x5e7c, 0x5b4b, 0x45f9, 0x40ce, 0x4f97, 0x4aa0];
const VERSIONS = { 7: 0x07c94, 8: 0x085bc, 9: 0x09a99, 10: 0x0a4d3 };

const wordOf = cells => parseInt(cells.join(""), 2);

// Reads both copies of the format, which must agree, and gives the mask.
function maskOf(cells) {
  const size = cells.length;
  const column = cells.map(row => row[8]);
  const corner = [...cells[8].slice(0, 6), ...cells[8].slice(7, 9), column[7], ...column.slice(0, 6).reverse()];
  const apart = [...column.slice(size - 7).reverse(), ...cells[8].slice(size - 8)];
  assert.deepEqual(apart, corner, "both copies of the format are the same");
  return FORMATS.indexOf(wordOf(corner));
}

test("the cells are those of the pictures that other programs made", async () => {
  const { qrCells } = await load();
  for (const { text, program, rows } of PICTURES) {
    const picture = rows.trim().split("\n").map(row => Array.from(row.replaceAll(" ", ""), Number));
    // Programs count the points of a mask in different ways, and a reader reads each mask.
    const cells = qrCells(text, maskOf(picture));
    assert.deepEqual(cells.map(row => row.join("")), picture.map(row => row.join("")), `${text}: ${program}`);
  }
});

test("each version holds its most letters, and one more takes the next version or gives no code", async () => {
  const { qrCells } = await load();
  // The letters in byte mode at level M, from the standard.
  for (const [index, most] of [14, 26, 42, 62, 84, 106, 122, 152, 180, 213].entries()) {
    const version = index + 1;
    const cells = qrCells("a".repeat(most));
    const size = 17 + 4 * version;
    assert.deepEqual([cells.length, ...new Set(cells.map(row => row.length))], [size, size], `version ${version}`);
    assert.notEqual(maskOf(cells), -1, `the format of version ${version}`);
    if (version >= 7) {
      const below = [];
      const beside = [];
      for (let bit = 17; bit >= 0; bit -= 1) {
        const [near, far] = [Math.floor(bit / 3), size - 11 + (bit % 3)];
        below.push(cells[far][near]);
        beside.push(cells[near][far]);
      }
      assert.deepEqual([wordOf(below), wordOf(beside)], [VERSIONS[version], VERSIONS[version]], `the bits of version ${version}`);
    }
    const next = qrCells("a".repeat(most + 1));
    if (version < 10) assert.equal(next.length, size + 4, `one letter more than version ${version}`);
    else assert.equal(next, null, "too long");
  }
  assert.equal(qrCells(""), null);
  assert.equal(qrCells("caf\u00e9"), null, "only ASCII");
});
