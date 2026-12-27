// A text as a square code to scan (QR code), written from the standard ISO/IEC 18004: byte mode, error correction level M,
// versions 1 to 10. Its one use is a sign-in link, so only printable ASCII is taken.
//
// `qrCells(text)` gives the rows of the square, each a list of 1 (dark) and 0 (light), without the quiet zone around it.
// It gives null for a text that is empty, too long, or not ASCII.

// For each version from 1: the check words of a block, how many blocks there are of the short length, that length in data
// words, and how many blocks have one word more.
const BLOCKS = [
  [10, 1, 16, 0], [16, 1, 28, 0], [26, 1, 44, 0], [18, 2, 32, 0], [24, 2, 43, 0],
  [16, 4, 27, 0], [18, 4, 31, 0], [22, 2, 38, 2], [22, 3, 36, 2], [26, 4, 43, 1],
];

// Which cells a mask turns over, by column and row.
const MASKS = [
  (x, y) => (x + y) % 2 === 0,
  (x, y) => y % 2 === 0,
  x => x % 3 === 0,
  (x, y) => (x + y) % 3 === 0,
  (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0,
  (x, y) => (x * y) % 2 + (x * y) % 3 === 0,
  (x, y) => ((x * y) % 2 + (x * y) % 3) % 2 === 0,
  (x, y) => ((x + y) % 2 + (x * y) % 3) % 2 === 0,
];

// --- The words: data, then check words ---

// The powers of 2 in the field of 256 numbers that the standard names (polynomial 0x11d), and the way back.
const POWERS = [];
const LOGS = [];
for (let power = 0, value = 1; power < 255; power += 1) {
  POWERS[power] = value;
  LOGS[value] = power;
  value <<= 1;
  if (value > 255) value ^= 0x11d;
}
const times = (a, b) => (a && b ? POWERS[(LOGS[a] + LOGS[b]) % 255] : 0);

// The Reed-Solomon check words of one block: the rest of a division.
function checkWords(data, count) {
  let divisor = [1];
  for (let power = 0; power < count; power += 1) {
    divisor = [...divisor, 0].map((value, at, all) => value ^ (at ? times(all[at - 1], POWERS[power]) : 0));
  }
  const rest = [...data, ...Array(count).fill(0)];
  for (let at = 0; at < data.length; at += 1) {
    const factor = rest[at];
    divisor.forEach((value, place) => { rest[at + place] ^= times(value, factor); });
  }
  return rest.slice(data.length);
}

const dataSize = ([, short, length, long]) => short * length + long * (length + 1);
const lengthBits = version => (version < 10 ? 8 : 16);
const bits = (value, count) => value.toString(2).padStart(count, "0");

function dataWords(text, version) {
  const letters = Array.from(text, letter => bits(letter.charCodeAt(0), 8)).join("");
  // The byte mode is 0100, and 0000 ends the text. Together with the length they always fill whole words.
  const stream = `0100${bits(text.length, lengthBits(version))}${letters}0000`;
  const words = stream.match(/.{8}/g).map(word => parseInt(word, 2));
  const size = dataSize(BLOCKS[version - 1]);
  for (let filler = 0xec; words.length < size; filler ^= 0xec ^ 0x11) words.push(filler);
  return words;
}

// The first word of each block, then the second of each, and so on: a stain then hurts each block only a little.
const mixed = blocks => Array.from({ length: Math.max(...blocks.map(block => block.length)) }, (_, at) =>
  blocks.filter(block => at < block.length).map(block => block[at])).flat();

function allWords(text, version) {
  const [checks, short, length, long] = BLOCKS[version - 1];
  const data = dataWords(text, version);
  const blocks = [];
  for (let block = 0, from = 0; block < short + long; block += 1) {
    const to = from + length + (block < short ? 0 : 1);
    blocks.push(data.slice(from, to));
    from = to;
  }
  return [...mixed(blocks), ...mixed(blocks.map(block => checkWords(block, checks)))];
}

// --- The square ---

// The value with the rest of its division behind it, which protects the format and the version.
function guarded(value, divisor) {
  const top = number => 31 - Math.clz32(number);
  const degree = top(divisor);
  let rest = value << degree;
  while (top(rest) >= degree) rest ^= divisor << (top(rest) - degree);
  return (value << degree) | rest;
}

// The parts that are the same for each text. `fixed` says which cells belong to them.
function emptySquare(version) {
  const size = 17 + 4 * version;
  const cells = Array.from({ length: size }, () => Array(size).fill(0));
  const fixed = cells.map(row => row.map(() => false));
  const set = (x, y, dark) => {
    cells[y][x] = Number(dark);
    fixed[y][x] = true;
  };
  // A pattern of rings around a middle. `light` holds the rings that are light.
  const rings = (middleX, middleY, radius, light) => {
    for (let y = Math.max(0, middleY - radius); y <= Math.min(size - 1, middleY + radius); y += 1) {
      for (let x = Math.max(0, middleX - radius); x <= Math.min(size - 1, middleX + radius); x += 1) {
        set(x, y, !light.includes(Math.max(Math.abs(x - middleX), Math.abs(y - middleY))));
      }
    }
  };

  for (const [x, y] of [[3, 3], [size - 4, 3], [3, size - 4]]) rings(x, y, 4, [2, 4]);
  const last = size - 7;
  const middles = version === 1 ? [] : version < 7 ? [6, last] : [6, (6 + last) / 2, last];
  for (const y of middles) {
    // Three of them would stand on the corners.
    for (const x of middles) if (!fixed[y][x]) rings(x, y, 2, [1]);
  }
  for (let at = 8; at < size - 8; at += 1) {
    set(at, 6, at % 2 === 0);
    set(6, at, at % 2 === 0);
  }
  if (version >= 7) {
    const word = guarded(version, 0x1f25);
    for (let bit = 0; bit < 18; bit += 1) {
      const [near, far] = [Math.floor(bit / 3), size - 11 + (bit % 3)];
      set(near, far, (word >> bit) & 1);
      set(far, near, (word >> bit) & 1);
    }
  }
  return { size, cells, fixed, set };
}

// The level (M is 00) and the mask, two times, and the one cell beside them that is always dark.
function setFormat({ size, set }, mask) {
  const word = guarded(mask, 0x537) ^ 0x5412;
  for (let bit = 0; bit < 15; bit += 1) {
    const dark = (word >> bit) & 1;
    // Around the corner at the top left, past the lines of the timing.
    if (bit < 8) set(8, bit < 6 ? bit : bit + 1, dark);
    else set(bit === 8 ? 7 : 14 - bit, 8, dark);
    // Beside the two other corners.
    if (bit < 8) set(size - 1 - bit, 8, dark);
    else set(8, size - 15 + bit, dark);
  }
  set(8, size - 8, 1);
}

// The words fill pairs of columns from the right, up and down in turn. The few cells after the last word stay light.
function setWords({ size, cells, fixed }, words) {
  let bit = 0;
  let up = true;
  for (let right = size - 1; right > 0; right -= 2) {
    if (right === 6) right = 5;
    for (let step = 0; step < size; step += 1) {
      const y = up ? size - 1 - step : step;
      for (const x of [right, right - 1]) {
        if (fixed[y][x]) continue;
        cells[y][x] = (words[bit >> 3] >> (7 - (bit & 7))) & 1;
        bit += 1;
      }
    }
    up = !up;
  }
}

// How hard a square is to read: long runs, blocks of one color, shapes like a corner, and too much of one color.
function penalty(cells) {
  const size = cells.length;
  let points = 0;
  for (const line of [...cells, ...cells.map((_, x) => cells.map(row => row[x]))].map(cellsOf => cellsOf.join(""))) {
    for (const run of line.match(/0{5,}|1{5,}/g) ?? []) points += run.length - 2;
    points += 40 * (line.match(/(?=10111010000|00001011101)/g) ?? []).length;
  }
  for (let y = 1; y < size; y += 1) {
    for (let x = 1; x < size; x += 1) {
      const dark = cells[y][x];
      if (dark === cells[y][x - 1] && dark === cells[y - 1][x] && dark === cells[y - 1][x - 1]) points += 3;
    }
  }
  const share = cells.flat().filter(Boolean).length / size ** 2;
  return points + 10 * Math.floor(Math.abs(share * 100 - 50) / 5);
}

// `mask` (0 to 7) takes that mask and not the best one: a test compares with the picture of another program that way.
export function qrCells(text, mask) {
  if (!/^[ -~]+$/.test(text)) return null;
  const version = 1 + BLOCKS.findIndex((blocks, at) => 4 + lengthBits(at + 1) + 8 * text.length <= 8 * dataSize(blocks));
  if (!version) return null;
  const square = emptySquare(version);
  // Keeps the cells of the format free of words.
  setFormat(square, 0);
  setWords(square, allWords(text, version));
  let best = null;
  for (const number of mask === undefined ? MASKS.keys() : [mask]) {
    setFormat(square, number);
    const cells = square.cells.map((row, y) =>
      row.map((dark, x) => (!square.fixed[y][x] && MASKS[number](x, y) ? 1 - dark : dark)));
    const points = penalty(cells);
    if (!best || points < best.points) best = { cells, points };
  }
  return best.cells;
}
