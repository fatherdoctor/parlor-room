"""The type of an image from its bytes, its pixels from its header, and the clean copy. Pure functions.

Both calls walk the whole container and raise `ValueError` with one of the words `type`, `invalid` and `too_large`.
Nothing here decodes pixels: compressed picture data is copied as it is and never expanded, so a small file cannot
fill the memory. What the compressed data itself holds is therefore not checked.
"""

# The three signature checks in `Container.__init__` are adapted from filetype.py, filetype/types/image.py.
# Source: https://github.com/h2non/filetype.py/blob/3eae5cedad2d/filetype/types/image.py
# License: MIT. Copyright line, license text and the list of changes: notices/room-images.txt.

import re
import struct
from dataclasses import dataclass
from zlib import crc32


BUILT = True

MAX_SIDE = 8192
MAX_PIXELS = 32_000_000

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_KEEP = (b"IHDR", b"PLTE", b"tRNS", b"gAMA", b"sRGB", b"pHYs", b"IDAT", b"IEND")
# The kept chunks of one fixed length. Without this check a text could travel in a chunk with an allowed name.
PNG_LENGTHS = {b"IHDR": 13, b"gAMA": 4, b"sRGB": 1, b"pHYs": 9, b"IEND": 0}
PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}  # color type -> bit depths

SOI, EOI = b"\xff\xd8", b"\xff\xd9"
# Baseline, extended and progressive frames. The page cannot show the lossless, hierarchical and arithmetic ones.
JPEG_FRAMES = (0xC0, 0xC1, 0xC2)
DHT, SOS, DQT, DRI, COMMENT = 0xC4, 0xDA, 0xDB, 0xDD, 0xFE
APP0, APP1, APP2, APP14 = 0xE0, 0xE1, 0xE2, 0xEE
# Every other marker is refused. One of them, DNL, would state the height a second time.
JPEG_SEGMENTS = {*JPEG_FRAMES, DHT, SOS, DQT, DRI, COMMENT, *range(0xE0, 0xF0)}
MARKER = re.compile(rb"\xff+([^\x00\xff])")
# In scan data FF 00 is a stuffed byte and FF D0 to FF D7 are restarts; any other marker ends the scan.
SCAN_END = re.compile(rb"\xff[\x01-\xcf\xd8-\xfe]")

# The kept chunks in the order the format fixes. Each stands at most once, and one of the last two is the image.
WEBP_ORDER = {b"VP8X": 0, b"ICCP": 1, b"ALPH": 2, b"VP8 ": 3, b"VP8L": 3}
WEBP_ICC, WEBP_ALPHA, WEBP_ANIMATION = 0x20, 0x10, 0x02


@dataclass(frozen=True)
class Image:
    type: str
    width: int
    height: int


def inspect(data):
    """The `Image` of these bytes, after a walk through the whole container."""
    return Container(data).image


def clean(data):
    """The same image as bytes without its metadata: a new file from an allow-list. A clean file stays the same."""
    return b"".join(Container(data).parts)


def need(condition):
    """Refuse the file as `invalid` unless the condition holds."""
    if not condition:
        raise ValueError("invalid")


class Container:
    """One file, walked from its first byte to its last: the `image`, and the `parts` of its clean copy."""

    def __init__(self, data):
        self.data = data
        self.image = None
        self.parts = []
        if data[:8] == PNG_SIGNATURE:
            self.png()
        elif data[:3] == b"\xff\xd8\xff":
            self.jpeg()
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            self.webp()
        else:
            raise ValueError("type")

    def size(self, kind, width, height):
        """Hold a stated size to the limits, before anything after it is read, and to any size stated before."""
        need(width and height)
        if width > MAX_SIDE or height > MAX_SIDE or width * height > MAX_PIXELS:
            raise ValueError("too_large")
        image = Image(kind, width, height)
        need(self.image in (None, image))
        self.image = image

    # PNG

    def png(self):
        data, position, last, seen = self.data, 8, None, {}
        self.parts.append(PNG_SIGNATURE)
        while last != b"IEND":
            head = data[position:position + 8]
            need(len(head) == 8)
            length, name = struct.unpack(">I4s", head)
            end = position + 12 + length
            need(end <= len(data) and name.isalpha())
            body = data[position + 8:end - 4]
            need(crc32(body, crc32(name)) == int.from_bytes(data[end - 4:end], "big"))
            need((name == b"IHDR") == (last is None))
            if name in PNG_KEEP:
                self.png_chunk(name, body, last, seen)
                self.parts.append(data[position:end])
            else:
                # A capital first letter marks a chunk that a reader must know. The rest is metadata or animation.
                need(name[:1].islower())
            position, last = end, name
        need(position == len(data))

    def png_chunk(self, name, body, last, seen):
        """Check one kept chunk. `seen` holds the kept chunks before it: name -> body, for `IDAT` the byte count."""
        need(len(body) == PNG_LENGTHS.get(name, len(body)))
        if name == b"IDAT":
            need(name not in seen or last == name)
            seen[name] = seen.get(name, 0) + len(body)
            return
        need(name not in seen)
        if name == b"IHDR":
            width, height, depth, color, compression, filters, interlace = struct.unpack(">IIBBBBB", body)
            need(depth in PNG_DEPTHS.get(color, ()) and compression == filters == 0 and interlace < 2)
            self.size("image/png", width, height)
        elif name == b"IEND":
            need(seen.get(b"IDAT") and (seen[b"IHDR"][9] != 3 or b"PLTE" in seen))
        else:
            need(b"IDAT" not in seen)
            color = seen[b"IHDR"][9]
            if name == b"PLTE":
                need(color not in (0, 4) and 3 <= len(body) <= 768 and len(body) % 3 == 0)
            elif name == b"tRNS" and color == 3:
                need(1 <= len(body) <= len(seen.get(b"PLTE", b"")) // 3)
            elif name == b"tRNS":
                need(len(body) == {0: 2, 2: 6}.get(color))
        seen[name] = body

    # JPEG

    def jpeg(self):
        data, position, scanned = self.data, 2, False
        self.oriented = False
        self.parts.append(SOI)
        while True:
            found = MARKER.match(data, position)
            need(found)
            marker, position = found[1][0], found.end()
            if marker == EOI[1]:
                break
            length = int.from_bytes(data[position:position + 2], "big")
            end = position + length
            need(marker in JPEG_SEGMENTS and length >= 2 and end <= len(data))
            body, position = data[position + 2:end], end
            if marker in JPEG_FRAMES:
                need(self.image is None and len(body) >= 6 and 1 <= body[5] <= 4 and len(body) == 6 + 3 * body[5])
                height, width = struct.unpack(">HH", body[1:5])
                self.size("image/jpeg", width, height)
            elif marker == SOS:
                need(self.image and body and 1 <= body[0] <= 4 and len(body) == 4 + 2 * body[0])
            elif marker == DRI:
                need(len(body) == 2)
            elif marker not in (DHT, DQT):
                body = self.application(marker, body)
            if body is not None:
                self.parts.append(bytes((0xFF, marker)) + (len(body) + 2).to_bytes(2, "big") + body)
            if marker == SOS:
                stop = SCAN_END.search(data, position)
                need(stop)
                self.parts.append(data[position:stop.start()])
                position, scanned = stop.start(), True
        # What follows EOI is not read and not copied.
        need(scanned)
        self.parts.append(EOI)

    def application(self, marker, body):
        """What stays of an application segment or a comment, or None."""
        if marker == APP0 and body[:5] == b"JFIF\0" and len(body) >= 14:
            # Without its thumbnail, which can still show what was cut from the picture.
            return body[:12] + b"\0\0"
        if marker == APP1 and body[:6] == b"Exif\0\0" and not self.oriented:
            value = self.orientation(body[6:])
            if value:
                self.oriented = True
                return b"Exif\0\0MM\0*" + struct.pack(">IHHHIHHI", 8, 1, 0x0112, 3, 1, value, 0, 0)
        if marker == APP2 and body[:12] == b"ICC_PROFILE\0" and len(body) > 14:
            return body
        if marker == APP14 and body[:5] == b"Adobe" and len(body) >= 12:
            return body[:12]
        return None

    @staticmethod
    def orientation(tiff):
        """The orientation, 1 to 8, in the first directory of an EXIF block, or None. A broken block has none."""
        order = {b"II*\0": "little", b"MM\0*": "big"}.get(tiff[:4])
        if order is None:
            return None

        def number(at, size):
            return int.from_bytes(tiff[at:at + size], order)

        first = number(4, 4) + 2
        for entry in range(first, min(first + 12 * number(first - 2, 2), len(tiff) - 11), 12):
            if (number(entry, 2), number(entry + 2, 2), number(entry + 4, 4)) == (0x0112, 3, 1):
                value = number(entry + 8, 2)
                return value if 1 <= value <= 8 else None
        return None

    # WebP

    def webp(self):
        data, position, rank, kept = self.data, 12, -1, {}
        need(int.from_bytes(data[4:8], "little") == len(data) - 8)
        while position < len(data):
            head = data[position:position + 8]
            need(len(head) == 8)
            name, length = struct.unpack("<4sI", head)
            body = data[position + 8:position + 8 + length]
            position += 8 + length + length % 2
            need(position <= len(data) and name not in (b"ANIM", b"ANMF"))
            if name not in WEBP_ORDER:
                need(kept)  # the first chunk is VP8X or the image
                continue
            need(WEBP_ORDER[name] > rank and (kept or name in (b"VP8X", b"VP8 ", b"VP8L")))
            rank = WEBP_ORDER[name]
            kept[name] = body
            if name == b"VP8X":
                need(length == 10 and not body[0] & WEBP_ANIMATION)
                self.size("image/webp", int.from_bytes(body[4:7], "little") + 1,
                          int.from_bytes(body[7:10], "little") + 1)
            elif name == b"VP8 ":
                self.size("image/webp", *self.lossy(body))
            elif name == b"VP8L":
                need(b"ALPH" not in kept)  # a lossless image holds its own alpha
                self.size("image/webp", *self.lossless(body))
        need(rank == 3)
        if b"VP8X" in kept:
            canvas = kept[b"VP8X"]
            flags = canvas[0] & WEBP_ALPHA | (WEBP_ICC if b"ICCP" in kept else 0)
            kept[b"VP8X"] = bytes((flags, 0, 0, 0)) + canvas[4:]
        chunks = b"".join(name + struct.pack("<I", len(body)) + body + b"\0" * (len(body) % 2)
                          for name, body in kept.items())
        self.parts += (b"RIFF", struct.pack("<I", 4 + len(chunks)), b"WEBP", chunks)

    @staticmethod
    def lossy(body):
        """Width and height from the frame header of a `VP8 ` chunk: a key frame that is shown."""
        need(len(body) >= 10 and body[3:6] == b"\x9d\x01\x2a")
        tag = int.from_bytes(body[:3], "little")
        need(tag & 0x11 == 0x10 and tag >> 5 <= len(body) - 10)
        width, height = struct.unpack("<HH", body[6:10])
        return width & 0x3FFF, height & 0x3FFF  # the two high bits are a display scale

    @staticmethod
    def lossless(body):
        """Width and height from the header of a `VP8L` chunk, version 0."""
        need(len(body) >= 5 and body[0] == 0x2F)
        bits = int.from_bytes(body[1:5], "little")
        need(bits >> 29 == 0)
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
