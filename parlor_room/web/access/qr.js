// A QR code from a text, written from the standard (ISO/IEC 18004): byte mode, error correction level M, versions 1 to 10.
// It knows nothing of the page. devices.js draws the cells.

// For each version from 1: the correction bytes of one block, the number of blocks, and the data bytes of all blocks.
const VERSIONS = [
  [10, 1, 16], [16, 1, 28], [26, 1, 44], [18, 2, 64], [24, 2, 86],
  [16, 4, 108], [18, 4, 124], [22, 4, 154], [22, 5, 182], [26, 5, 216],
];
// Each one says which data cells change their color.
const MASKS = [
  (row, column) => (row + column) % 2 === 0,
  row => row % 2 === 0,
  (row, column) => column % 3 === 0,
  (row, column) => (row + column) % 3 === 0,
  (row, column) => (Math.floor(row / 2) + Math.floor(column / 3)) % 2 === 0,
  (row, column) => (row * column) % 2 + (row * column) % 3 === 0,
  (row, column) => ((row * column) % 2 + (row * column) % 3) % 2 === 0,
  (row, column) => ((row + column) % 2 + (row * column) % 3) % 2 === 0,
];

// --- The bytes ---

// The count of the bytes has 8 bits up to version 9, and 16 bits from version 10.
const countBits = version => (version < 10 ? 8 : 16);

// Bytes alone are Latin-1 in the standard. Other text than ASCII says first that it is UTF-8: the mode ECI and number 26.
const utf8Mark = text => (text.some(byte => byte > 127) ? "011100011010" : "");

// Data bytes: that mark, the mode, the count, the text, four zero bits, and then two bytes in turn up to the end.
function dataBytes(text, version, total) {
  let bits = `${utf8Mark(text)}0100${text.length.toString(2).padStart(countBits(version), "0")}`;
  for (const byte of text) bits += byte.toString(2).padStart(8, "0");
  bits += "0".repeat(Math.min(4, total * 8 - bits.length));
  bits = bits.padEnd(Math.ceil(bits.length / 8) * 8, "0");
  const bytes = bits.match(/.{8}/g).map(byte => parseInt(byte, 2));
  for (let pad = 0xec; bytes.length < total; pad ^= 0xec ^ 0x11) bytes.push(pad);
  return bytes;
}

// The product of two bytes in the field of the standard, GF(256) with the polynomial 0x11d.
function times(a, b) {
  let product = 0;
  for (; b; b >>= 1) {
    if (b & 1) product ^= a;
    a = (a << 1) ^ (a & 0x80 ? 0x11d : 0);
  }
  return product;
}

// Reed-Solomon: the rest of the division by (x - 1)(x - 2)(x - 4)…, one factor for each correction byte.
function correction(block, count) {
  let divisor = [1];
  for (let index = 0, root = 1; index < count; index += 1, root = times(root, 2)) {
    divisor = [...divisor, 0].map((value, at) => value ^ (at ? times(divisor[at - 1], root) : 0));
  }
  let rest = Array(count).fill(0);
  for (const byte of block) {
    const factor = byte ^ rest[0];
    rest = [...rest.slice(1), 0].map((value, at) => value ^ times(divisor[at + 1], factor));
  }
  return rest;
}

// The first byte of each block, then the second of each, and so on. The later blocks can be one byte longer.
function inTurn(blocks) {
  const longest = Math.max(...blocks.map(block => block.length));
  return Array.from({ length: longest }, (_, at) => blocks.filter(block => at < block.length).map(block => block[at])).flat();
}

function allBytes(text, version) {
  const [count, number, total] = VERSIONS[version - 1];
  const data = dataBytes(text, version, total);
  const short = Math.floor(total / number);
  const blocks = [];
  for (let index = 0, at = 0; index < number; index += 1) {
    const end = at + short + (index >= number - total % number ? 1 : 0);
    blocks.push(data.slice(at, end));
    at = end;
  }
  return [...inTurn(blocks), ...inTurn(blocks.map(block => correction(block, count)))];
}

// --- The cells ---

// A value with its check bits behind it, for the format and the version.
function withCheck(value, divisor) {
  let rest = value << (31 - Math.clz32(divisor));
  const bits = rest;
  while (Math.clz32(rest) <= Math.clz32(divisor)) rest ^= divisor << (Math.clz32(divisor) - Math.clz32(rest));
  return bits | rest;
}

// The format stands there twice. Bit 0 is the lowest one. Level M is 00, so the mask is the whole value.
function drawFormat(cells, mask) {
  const size = cells.length;
  const format = withCheck(mask, 0x537) ^ 0x5412;
  for (let index = 0; index < 15; index += 1) {
    const bit = (format >> index) & 1;
    if (index < 8) {
      cells[index < 6 ? index : index + 1][8] = bit;
      cells[8][size - 1 - index] = bit;
    } else {
      cells[8][index === 8 ? 7 : 14 - index] = bit;
      cells[size - 15 + index][8] = bit;
    }
  }
}

// Everything but the data, whose cells stay null.
function frame(version) {
  const size = 17 + 4 * version;
  const cells = Array.from({ length: size }, () => Array(size).fill(null));
  // Rings around a center: `light` has the numbers of the light ones.
  const rings = (row, column, reach, light) => {
    for (let y = Math.max(0, row - reach); y <= Math.min(size - 1, row + reach); y += 1) {
      for (let x = Math.max(0, column - reach); x <= Math.min(size - 1, column + reach); x += 1) {
        cells[y][x] = light.includes(Math.max(Math.abs(y - row), Math.abs(x - column))) ? 0 : 1;
      }
    }
  };
  for (let at = 8; at < size - 8; at += 1) cells[6][at] = cells[at][6] = 1 - at % 2;
  for (const [row, column] of [[3, 3], [3, size - 4], [size - 4, 3]]) rings(row, column, 4, [2, 4]);

  const end = size - 7;
  const centers = version === 1 ? [] : version < 7 ? [6, end] : [6, (6 + end) / 2, end];
  const large = ["6,6", `6,${end}`, `${end},6`];
  for (const row of centers) {
    for (const column of centers) {
      // Three corners have the large squares.
      if (!large.includes(`${row},${column}`)) rings(row, column, 2, [1]);
    }
  }

  if (version >= 7) {
    const bits = withCheck(version, 0x1f25);
    for (let index = 0; index < 18; index += 1) {
      const near = Math.floor(index / 3);
      const far = size - 11 + index % 3;
      cells[near][far] = cells[far][near] = (bits >> index) & 1;
    }
  }
  // Holds the place of the format. Each mask writes its own.
  drawFormat(cells, 0);
  cells[size - 8][8] = 1;
  return cells;
}

// The data cells as [row, column, bit]: two columns at a time from the right, up and down in turn. The upright timing
// line belongs to no pair. The few cells after the last byte are 0.
function dataCells(cells, bytes) {
  const size = cells.length;
  const places = [];
  let up = true;
  for (let right = size - 1; right > 0; right -= 2) {
    if (right === 6) right = 5;
    for (let step = 0; step < size; step += 1) {
      const row = up ? size - 1 - step : step;
      for (const column of [right, right - 1]) {
        if (cells[row][column] !== null) continue;
        const at = places.length;
        places.push([row, column, ((bytes[at >> 3] ?? 0) >> (7 - at % 8)) & 1]);
      }
    }
    up = !up;
  }
  return places;
}

// The four rules of the standard for what is hard to read.
function penalty(cells) {
  const size = cells.length;
  const lines = [...cells, ...cells.map((_, column) => cells.map(row => row[column]))].map(line => line.join(""));
  let points = 0;
  for (const line of lines) {
    // Five or more of one color in a line: 3, and 1 for each one after the fifth.
    for (const [run] of line.matchAll(/0{5,}|1{5,}/g)) points += run.length - 2;
    // What looks like a corner square, with four light cells of the code itself before or after it. One with light cells
    // on both sides is still one pattern and counts once, as in ZXing, which made the pictures of the test.
    for (let at = line.indexOf("1011101"); at >= 0; at = line.indexOf("1011101", at + 1)) {
      if (line.slice(Math.max(0, at - 4), at) === "0000" || line.slice(at + 7, at + 11) === "0000") points += 40;
    }
  }
  let dark = 0;
  for (let row = 0; row < size; row += 1) {
    for (let column = 0; column < size; column += 1) {
      const cell = cells[row][column];
      dark += cell;
      if (row && column && cell === cells[row - 1][column] && cell === cells[row][column - 1] && cell === cells[row - 1][column - 1]) {
        points += 3;
      }
    }
  }
  // 10 for each whole 5 % away from one half.
  return points + 10 * Math.floor(Math.abs(dark * 2 - size * size) * 10 / (size * size));
}

// Rows of 1 (dark) and 0 (light) with no quiet zone, or null when the text is too long for version 10.
export function qrCells(text) {
  const bytes = new TextEncoder().encode(text);
  const fixed = utf8Mark(bytes).length + 4 + bytes.length * 8;
  const version = VERSIONS.findIndex(([, , total], index) => fixed + countBits(index + 1) <= total * 8) + 1;
  if (!version) return null;
  const empty = frame(version);
  const places = dataCells(empty, allBytes(bytes, version));
  let best = null;
  let least = Infinity;
  for (const [mask, changes] of MASKS.entries()) {
    const cells = empty.map(row => [...row]);
    drawFormat(cells, mask);
    for (const [row, column, bit] of places) cells[row][column] = bit ^ (changes(row, column) ? 1 : 0);
    const points = penalty(cells);
    if (points < least) {
      best = cells;
      least = points;
    }
  }
  return best;
}
