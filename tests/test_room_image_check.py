"""The image checks, over small files that each test builds from bytes. All pictures and metadata are invented."""

import struct
import unittest
import zlib
from unittest.mock import patch

from parlor_room.room import image_check
from parlor_room.room.image_check import Image, clean, inspect

WORDS = ("type", "invalid", "too_large")
SECRET = b"Taken by Invented Person at the harbor"


# PNG

SIGNATURE = b"\x89PNG\r\n\x1a\n"


def chunk(name, body=b""):
    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


def ihdr(width=2, height=2, depth=8, color=0):
    return chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, 0))


IDAT = chunk(b"IDAT", zlib.compress(b"\0\x10\x20\0\x30\x40"))
IEND = chunk(b"IEND")


def png(*before, header=None, after=()):
    return b"".join((SIGNATURE, header or ihdr(), *before, IDAT, *after, IEND))


# JPEG

def segment(marker, body):
    return bytes((0xFF, marker)) + struct.pack(">H", len(body) + 2) + body


def frame(width=2, height=2, marker=0xC0):
    return segment(marker, b"\x08" + struct.pack(">HH", height, width) + b"\x01\x01\x11\x00")


JFIF = segment(0xE0, b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0")
TABLES = segment(0xDB, b"\0" + b"\x01" * 64) + segment(0xC4, b"\0\x01" + b"\0" * 15 + b"\0")
# The scan data holds a stuffed byte and a restart marker, which do not end it.
SCAN = segment(0xDA, b"\x01\x01\0\0\x3f\0") + b"\x12\xff\x00\x34\xff\xd0\x56"


def jpeg(*before, header=None, scan=SCAN, end=b"\xff\xd9"):
    return b"".join((b"\xff\xd8", JFIF, *before, TABLES, frame() if header is None else header, scan, end))


def exif(orientation=6, order="<"):
    """An EXIF block with a camera text, an orientation and a GPS directory with an invented latitude."""
    entries = 2 + (orientation is not None)
    text_at = 8 + 2 + 12 * entries + 4
    gps_at = text_at + len(SECRET)
    tiff = (b"II*\0" if order == "<" else b"MM\0*") + struct.pack(order + "IH", 8, entries)
    tiff += struct.pack(order + "HHII", 0x010E, 2, len(SECRET), text_at)
    if orientation is not None:
        tiff += struct.pack(order + "HHIHH", 0x0112, 3, 1, orientation, 0)
    tiff += struct.pack(order + "HHII", 0x8825, 4, 1, gps_at) + b"\0" * 4 + SECRET
    tiff += struct.pack(order + "HHHI4s", 1, 1, 2, 2, b"N\0\0\0") + b"\0" * 4
    return segment(0xE1, b"Exif\0\0" + tiff)


def only_orientation(value):
    return segment(0xE1, b"Exif\0\0MM\0*\0\0\0\x08\0\x01\x01\x12\0\x03\0\0\0\x01\0" + bytes((value,)) + b"\0" * 6)


# WebP

def riff(*chunks, size=None):
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body) if size is None else size) + body


def part(name, body):
    return name + struct.pack("<I", len(body)) + body + b"\0" * (len(body) % 2)


def vp8(width=2, height=2, tag=0x10):
    return part(b"VP8 ", tag.to_bytes(3, "little") + b"\x9d\x01\x2a" + struct.pack("<HH", width, height) + b"\x55" * 3)


def vp8l(width=2, height=2, version=0):
    return part(b"VP8L", b"\x2f" + struct.pack("<I", width - 1 | height - 1 << 14 | version << 29) + b"\x55" * 4)


def vp8x(width=2, height=2, flags=0):
    return part(b"VP8X", bytes((flags, 0, 0, 0)) + (width - 1).to_bytes(3, "little")
                + (height - 1).to_bytes(3, "little"))


GOOD = {
    "png": png(chunk(b"gAMA", b"\0\0\xb1\x8f"), chunk(b"tEXt", b"Comment\0" + SECRET)),
    "palette": png(chunk(b"PLTE", b"\x10" * 6), chunk(b"tRNS", b"\x80"), header=ihdr(color=3)),
    "jpeg": jpeg(exif(), segment(0xFE, SECRET)),
    "progressive": jpeg(header=frame(marker=0xC2), scan=SCAN + SCAN),
    "lossy": riff(vp8()),
    "lossless": riff(vp8l()),
    "extended": riff(vp8x(flags=0x3C), part(b"ICCP", b"profile"), part(b"ALPH", b"\0\x01\x02"), vp8(),
                     part(b"EXIF", SECRET), part(b"XMP ", SECRET)),
}
TYPES = {"png": "image/png", "palette": "image/png", "jpeg": "image/jpeg", "progressive": "image/jpeg",
         "lossy": "image/webp", "lossless": "image/webp", "extended": "image/webp"}


class ImageCase(unittest.TestCase):
    def refused(self, word, data):
        """Both calls refuse the bytes with this one word."""
        for call in (inspect, clean):
            with self.assertRaises(ValueError) as caught:
                call(data)
            self.assertEqual(str(caught.exception), word)

    def refused_each(self, word, files):
        for name, data in files.items():
            with self.subTest(name):
                self.refused(word, data)


class TypeTests(ImageCase):
    def test_each_type_passes_with_its_size(self):
        for name, data in GOOD.items():
            with self.subTest(name):
                self.assertEqual(inspect(data), Image(TYPES[name], 2, 2))

    def test_width_and_height_are_not_exchanged(self):
        for data in (png(header=ihdr(300, 7)), jpeg(header=frame(300, 7)), riff(vp8(300, 7)), riff(vp8l(300, 7)),
                     riff(vp8x(300, 7), vp8(300, 7))):
            with self.subTest(data[:12]):
                image = inspect(data)
                self.assertEqual((image.width, image.height), (300, 7))

    def test_another_type_is_refused(self):
        self.refused_each("type", {
            "svg": b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"/>',
            "gif": b"GIF89a\x02\0\x02\0\0\0\0;",
            "text": b"Reviewed. Two notes follow.\n",
            "empty": b"",
            "wave": b"RIFF\x04\0\0\0WAVE",
        })

    def test_all_eight_bytes_of_a_png_are_checked(self):
        for at in range(8):
            data = bytearray(GOOD["png"])
            data[at] ^= 1
            with self.subTest(at=at):
                self.refused("type", bytes(data))

    def test_a_png_named_as_jpeg_is_refused(self):
        # No name and no declared type reaches this module. It says PNG, so the caller's comparison refuses it.
        self.assertNotEqual(inspect(GOOD["png"]).type, "image/jpeg")
        # A PNG behind the first bytes of a JPEG is no JPEG either.
        self.refused("invalid", b"\xff\xd8\xff" + GOOD["png"])


class ContainerTests(ImageCase):
    def test_a_broken_png_is_refused(self):
        wrong_crc = bytearray(png())
        wrong_crc[-1] ^= 1
        text = chunk(b"tEXt", SECRET)
        self.refused_each("invalid", {
            "wrong crc": bytes(wrong_crc),
            "wrong crc in a dropped chunk": png(text[:-1] + bytes((text[-1] ^ 1,))),
            "chunk past the end": SIGNATURE + ihdr() + struct.pack(">I", 5000) + b"IDAT" + b"\0" * 40,
            "bytes after IEND": png() + b"\0",
            "archive after IEND": png() + b"PK\x03\x04",
            "no IHDR": SIGNATURE + IDAT + IEND,
            "IHDR not first": SIGNATURE + text + ihdr() + IDAT + IEND,
            "two IHDR": png(ihdr()),
            "no IDAT": SIGNATURE + ihdr() + IEND,
            "empty IDAT": SIGNATURE + ihdr() + chunk(b"IDAT") + IEND,
            "IDAT not in one run": SIGNATURE + ihdr() + IDAT + text + IDAT + IEND,
            "no IEND": SIGNATURE + ihdr() + IDAT,
            "unknown critical chunk": png(chunk(b"ABCD")),
            "name not of letters": png(chunk(b"a1cd")),
            "no palette": png(header=ihdr(color=3)),
            "zero width": png(header=ihdr(width=0)),
            "bad depth": png(header=ihdr(depth=3)),
        })

    def test_a_kept_png_chunk_cannot_carry_a_text(self):
        gamma = chunk(b"gAMA", b"\0\0\xb1\x8f")
        self.refused_each("invalid", {
            "gAMA": png(chunk(b"gAMA", SECRET)), "sRGB": png(chunk(b"sRGB", SECRET)),
            "pHYs": png(chunk(b"pHYs", SECRET)), "tRNS": png(chunk(b"tRNS", SECRET)),
            "PLTE": png(chunk(b"PLTE", b"abc" * 257), header=ihdr(color=2)),
            "IEND": SIGNATURE + ihdr() + IDAT + chunk(b"IEND", SECRET),
            "twice": png(gamma, gamma), "after the picture": png(after=(gamma,)),
        })

    def test_a_broken_jpeg_is_refused(self):
        self.refused_each("invalid", {
            "no frame header": jpeg(header=b""),
            "no frame header and no scan": jpeg(header=b"", scan=b""),
            "two frame headers": jpeg(header=frame() + frame()),
            "no scan": jpeg(scan=b""),
            "no EOI": jpeg(end=b""),
            "segment past the end": b"\xff\xd8" + b"\xff\xe0\xff\xff" + b"\0" * 40,
            "segment length of one": b"\xff\xd8\xff\xe0\x00\x01" + jpeg()[2:],
            "bytes between segments": jpeg(b"\0"),
            "height stated again": jpeg(scan=SCAN + segment(0xDC, b"\0\x09")),
            "lossless frame": jpeg(header=frame(marker=0xC3)),
            "zero height": jpeg(header=frame(height=0)),
            "frame header with a tail": jpeg(header=segment(0xC0, b"\x08\0\x02\0\x02\x01\x01\x11\0" + SECRET)),
        })

    def test_a_broken_webp_is_refused(self):
        good = GOOD["lossy"]
        profile = part(b"ICCP", b"profile")
        self.refused_each("invalid", {
            "riff size too small": riff(vp8(), size=len(good) - 10),
            "riff size too large": riff(vp8(), size=len(good)),
            "bytes after the file": good + b"PK\x03\x04",
            "chunk past the end": riff(b"VP8 " + struct.pack("<I", 5000) + b"\0" * 40),
            "missing padding": riff(vp8() + b"XMP \x01\0\0\0x"),
            "no chunk": riff(),
            "no image": riff(vp8x()),
            "metadata first": riff(part(b"EXIF", SECRET), vp8()),
            "two profiles": riff(vp8x(flags=0x20), profile, profile, vp8()),
            "profile after image": riff(vp8x(flags=0x20), vp8(), profile),
            "two images": riff(vp8x(), vp8(), vp8l()),
            "alpha first": riff(part(b"ALPH", b"\0\x01"), vp8()),
            "alpha beside a lossless image": riff(vp8x(), part(b"ALPH", b"\0\x01"), vp8l()),
            "no start code": riff(part(b"VP8 ", b"\x10\0\0" + b"\0" * 12)),
            "no key frame": riff(vp8(tag=0x11)),
            "partition past the chunk": riff(vp8(tag=0x10 | 4 << 5)),
            "lossless version": riff(vp8l(version=1)),
            "zero width": riff(vp8(width=0)),
        })

    def test_an_animated_webp_is_refused(self):
        self.refused_each("invalid", {
            "flag": riff(vp8x(flags=0x02), vp8()),
            "flag and chunks": riff(vp8x(flags=0x02), part(b"ANIM", b"\0" * 6), part(b"ANMF", b"\0" * 16 + vp8())),
            "chunks without the flag": riff(vp8x(), part(b"ANIM", b"\0" * 6), vp8()),
        })

    def test_no_cut_file_passes(self):
        for name, data in GOOD.items():
            for length in range(len(data)):
                with self.subTest(name, length=length), self.assertRaises(ValueError) as caught:
                    inspect(data[:length])
                self.assertIn(str(caught.exception), WORDS)

    def test_a_changed_byte_gives_an_image_or_one_of_the_words(self):
        for name, data in GOOD.items():
            for at in range(len(data)):
                for value in (0x00, 0x7F, 0xFF):
                    changed = data[:at] + bytes((value,)) + data[at + 1:]
                    with self.subTest(name, at=at, value=value):
                        try:
                            once = clean(changed)
                        except ValueError as refusal:
                            self.assertIn(str(refusal), WORDS)
                        else:
                            self.assertEqual(clean(once), once)
                            self.assertEqual(inspect(once), inspect(changed))


class PixelTests(ImageCase):
    @staticmethod
    def headers(width, height):
        """Files that end after the header with the size, so nothing but the header can be the reason."""
        return {"png": SIGNATURE + ihdr(width, height), "jpeg": b"\xff\xd8" + frame(width, height),
                "lossy": riff(vp8(width, height)), "lossless": riff(vp8l(width, height)),
                "canvas": riff(vp8x(width, height))}

    def test_a_side_of_8193_pixels_is_refused_from_the_header(self):
        self.refused_each("too_large", self.headers(8193, 1))
        self.refused_each("too_large", self.headers(1, 8193))

    def test_too_many_pixels_are_refused_from_the_header(self):
        self.assertEqual(4993 * 6409, 32_000_137)
        self.refused_each("too_large", self.headers(4993, 6409))

    def test_32000001_pixels_are_refused(self):
        # No two sides inside the limit give exactly this number: 32,000,001 is 3 x 11 x 17 x 57,041.
        with patch.object(image_check, "MAX_SIDE", 60_000):
            self.assertEqual(561 * 57_041, 32_000_001)
            self.refused("too_large", SIGNATURE + ihdr(561, 57_041))

    def test_the_limits_themselves_pass(self):
        for width, height in ((8192, 3906), (1, 8192), (8000, 4000)):
            for data in (png(header=ihdr(width, height)), jpeg(header=frame(width, height)),
                         riff(vp8(width, height)), riff(vp8l(width, height)),
                         riff(vp8x(width, height), vp8(width, height))):
                with self.subTest(data[:12], width=width, height=height):
                    image = inspect(data)
                    self.assertEqual((image.width, image.height), (width, height))

    def test_a_small_canvas_does_not_hide_a_large_frame(self):
        for image in (vp8(16_383, 16_383), vp8l(16_383, 16_383)):
            with self.subTest(image[:4]):
                self.refused("too_large", riff(vp8x(2, 2), image))

    def test_a_large_canvas_around_a_small_frame_is_refused(self):
        self.refused("too_large", riff(vp8x(16_777_216, 1), vp8()))

    def test_a_canvas_and_a_frame_that_differ_are_refused(self):
        for image in (vp8(2, 3), vp8(3, 2), vp8l(2, 3), vp8l(3, 2)):
            with self.subTest(image[:4]):
                self.refused("invalid", riff(vp8x(2, 2), image))


class CleanTests(ImageCase):
    def test_a_clean_file_stays_the_same(self):
        for name, data in GOOD.items():
            with self.subTest(name):
                once = clean(data)
                self.assertEqual(clean(once), once)
                self.assertEqual(inspect(once), inspect(data))
                self.assertNotIn(SECRET, once)

    def test_a_png_keeps_the_chunks_of_the_list_only(self):
        kept = (chunk(b"gAMA", b"\0\0\xb1\x8f"), chunk(b"sRGB", b"\0"), chunk(b"pHYs", b"\0" * 9),
                chunk(b"PLTE", b"\x10" * 6), chunk(b"tRNS", b"\x80"))
        dropped = [chunk(name, SECRET) for name in (b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME", b"iCCP", b"prVt")]
        header = ihdr(color=3)
        self.assertEqual(clean(png(*dropped, *kept, header=header, after=dropped)), png(*kept, header=header))

    def test_an_animated_png_becomes_its_still_image(self):
        control = struct.pack(">IIIIIHHBB", 0, 2, 2, 0, 0, 1, 10, 0, 0)
        animated = png(chunk(b"acTL", struct.pack(">II", 2, 0)), chunk(b"fcTL", control),
                       after=(chunk(b"fcTL", b"\0\0\0\x01" + control[4:]), chunk(b"fdAT", b"\0\0\0\x02" + SECRET)))
        self.assertEqual(clean(animated), png())

    def test_a_jpeg_keeps_its_orientation_and_nothing_else_of_the_exif_block(self):
        for order in "<>":
            for value in range(1, 9):
                with self.subTest(order=order, value=value):
                    self.assertEqual(clean(jpeg(exif(value, order))), jpeg(only_orientation(value)))

    def test_an_exif_block_without_a_usable_orientation_goes(self):
        for name, block in {"none": exif(None), "zero": exif(0), "nine": exif(9),
                            "broken": segment(0xE1, b"Exif\0\0" + SECRET),
                            "short": segment(0xE1, b"Exif\0\0II*\0"),
                            "far": segment(0xE1, b"Exif\0\0II*\0\xff\xff\xff\xff")}.items():
            with self.subTest(name):
                self.assertEqual(clean(jpeg(block)), jpeg())

    def test_a_second_orientation_is_not_written(self):
        self.assertEqual(clean(jpeg(exif(6), exif(3))), jpeg(only_orientation(6)))

    def test_a_jpeg_loses_its_other_metadata(self):
        xmp = segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0<x:xmpmeta>" + SECRET)
        others = [segment(marker, SECRET) for marker in (*range(0xE0, 0xF0), 0xFE)]
        self.assertEqual(clean(jpeg(xmp, *others, scan=SCAN + segment(0xFE, SECRET) + SCAN)),
                         jpeg(scan=SCAN + SCAN))

    def test_no_type_keeps_a_color_profile(self):
        parts = [segment(0xE2, b"ICC_PROFILE\0" + bytes((number, 2)) + SECRET) for number in (1, 2)]
        profile = part(b"ICCP", SECRET)
        for name, data, expected in (
                ("png", png(chunk(b"iCCP", b"name\0\0" + zlib.compress(SECRET))), png()),
                ("jpeg", jpeg(*parts), jpeg()),
                ("lossy", riff(vp8x(flags=0x20), profile, vp8()), riff(vp8x(), vp8())),
                ("lossless", riff(vp8x(flags=0x30), profile, vp8l()), riff(vp8x(flags=0x10), vp8l()))):
            with self.subTest(name):
                self.assertEqual(clean(data), expected)

    def test_a_jpeg_keeps_its_adobe_segment_without_a_tail(self):
        adobe = b"Adobe\0\x64\0\0\0\0\x01"
        kept = jpeg(segment(0xEE, adobe))
        self.assertEqual(clean(kept), kept)
        self.assertEqual(clean(jpeg(segment(0xEE, adobe + SECRET))), kept)

    def test_the_thumbnail_of_a_jpeg_goes(self):
        thumbnail = segment(0xE0, b"JFIF\0\x01\x01\0\0\x01\0\x01\x04\x03" + b"\x77" * 36)
        self.assertEqual(clean(b"\xff\xd8" + thumbnail + jpeg()[2 + len(JFIF):]), jpeg())
        self.assertEqual(clean(jpeg(segment(0xE0, b"JFXX\0\x10" + SECRET))), jpeg())

    def test_bytes_after_eoi_are_cut(self):
        for tail in (SECRET, b"PK\x03\x04", jpeg(), b"\xff\xd9"):
            with self.subTest(tail[:4]):
                self.assertEqual(clean(jpeg() + tail), jpeg())

    def test_fill_bytes_before_a_marker_are_allowed(self):
        self.assertEqual(clean(jpeg(b"\xff\xff")), jpeg())
        self.assertEqual(inspect(jpeg(end=b"\xff\xff\xff\xd9")), Image("image/jpeg", 2, 2))

    def test_a_webp_loses_its_metadata_and_the_flags_for_it(self):
        self.assertEqual(clean(GOOD["extended"]),
                         riff(vp8x(flags=0x10), part(b"ALPH", b"\0\x01\x02"), vp8()))
        self.assertEqual(clean(riff(vp8x(flags=0x2C), part(b"note", SECRET), vp8l(), part(b"XMP ", SECRET))),
                         riff(vp8x(), vp8l()))
        self.assertEqual(clean(riff(vp8(), part(b"EXIF", SECRET))), riff(vp8()))


if __name__ == "__main__":
    unittest.main()
