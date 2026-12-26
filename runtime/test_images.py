"""Which pictures may be drawn: still PNG and JPEG that can be read through, within bounds. Every picture here is made up."""

import base64
from pathlib import Path
import struct
import tempfile
import time
import tracemalloc
import unittest
import zlib

import files
import images

# 8x8 pictures of one colour, written by libjpeg (Pillow): baseline, progressive, and four-colour (CMYK)
BASE = base64.b64decode("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDLoooriPpj/9k=")
PROG = base64.b64decode("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wgARCAAIAAgDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAT/xAAVAQEBAAAAAAAAAAAAAAAAAAADBf/aAAwDAQACEAMQAAABlAU//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABBQJ//8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAwEBPwF//8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAgEBPwF//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQAGPwJ//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPyF//9oADAMBAAIAAwAAABAL/8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAwEBPxB//8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAgBAgEBPxB//8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxB//9k=")
CMYK = base64.b64decode("/9j/7gAOQWRvYmUAZAAAAAAA/9sAQwAoHB4jHhkoIyEjLSsoMDxkQTw3Nzx7WF1JZJGAmZaPgIyKoLTmw6Cq2q2KjMj/y9ru9f///5vB////+v/m/f/4/8AAFAgACAAIBEMRAE0RAFkRAEsRAP/EAB8AAAEFAQEBAQEBAAAAAAAAAAABAgMEBQYHCAkKC//EALUQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+v/aAA4EQwBNAFkASwAAPwDZrZrZrZr/2Q==")
NOT_DRAWN = ("file", "application/octet-stream")


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(width=3, height=2, depth=8, colour=2, interlaced=0, rows=None, before=(), pixels=None, after=()):
    """A picture built chunk by chunk, so that each thing can be got wrong on its own. rows: the unpacked pixel data; pixels: the IDAT chunks."""
    if rows is None:
        rows = (b"\0" + b"\x40" * ((width * depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[colour] + 7) // 8)) * height
    head = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, interlaced))
    body = [chunk(b"IDAT", zlib.compress(rows))] if pixels is None else pixels
    return images.PNG + head + b"".join(before) + b"".join(body) + b"".join(after) + chunk(b"IEND", b"")


def jpeg_part(data, mark):
    """(start, end) of the first segment with that marker."""
    at = data.index(bytes((0xFF, mark)))
    return at, at + 2 + int.from_bytes(data[at + 2:at + 4], "big")


class Still(unittest.TestCase):
    def drawn(self, name, data):
        return files.inspect(name, data)[0] == "image"

    def assert_not_drawn(self, name, cases):
        for label, data in cases.items():
            with self.subTest(label):
                self.assertEqual(files.inspect(name, data), NOT_DRAWN)

    def test_png_as_encoders_write_it_is_drawn(self):
        packed = zlib.compress((b"\x04" + b"\x40" * 9) * 2)
        for label, data in {
            "colour": png(), "with alpha": png(colour=6), "grey": png(colour=0), "one bit": png(colour=0, depth=1), "palette": png(colour=3, before=[chunk(b"PLTE", b"\0\0\0" * 256)]),
            "pixels in pieces": png(pixels=[chunk(b"IDAT", packed[:3]), chunk(b"IDAT", b""), chunk(b"IDAT", packed[3:])]),
            "what a screenshot carries": png(before=[chunk(b"iCCP", b"profile\0\0" + zlib.compress(b"c" * 3000)), chunk(b"eXIf", b"MM\0*"), chunk(b"pHYs", bytes(9)),
                                                    chunk(b"iTXt", b"XML:com.adobe.xmp\0\0\0\0\0<x/>"), chunk(b"iTXt", b"k\0\x01\0\0\0" + zlib.compress(b"t" * 100)),
                                                    chunk(b"zTXt", b"k\0\0" + zlib.compress(b"t")), chunk(b"iELM", bytes(28))]),
        }.items():
            with self.subTest(label):
                self.assertEqual(files.inspect("a.png", data), ("image", "image/png"))

    def test_png_that_moves_is_cut_changed_or_hides_something_is_only_kept(self):
        good = png()
        packed = zlib.compress((b"\0" + b"\x40" * 9) * 2)
        crc = bytearray(good)
        crc[-20] ^= 1
        huge = png(1, 1, rows=bytes(200_000_000))
        self.assertLess(len(huge), 300_000)
        self.assert_not_drawn("a.png", {
            "animated": png(before=[chunk(b"acTL", struct.pack(">II", 2, 0))]),
            "a later frame": png(after=[chunk(b"fdAT", bytes(8))]),
            "interlaced": png(interlaced=1),
            "sixteen bits": png(depth=16),
            "a chunk that must be understood": png(before=[chunk(b"ABCD", b"x")]),
            "a second header": png(before=[chunk(b"IHDR", struct.pack(">IIBBBBB", 9000, 9000, 8, 2, 0, 0, 0))]),
            "a changed byte": bytes(crc),
            "cut": good[:-13],
            "no end": good[:-12],
            "something after the end": good + b"PK\3\4hidden",
            "another picture after the end": good + good,
            "too few rows": png(rows=b"\0" + b"\x40" * 9),
            "too many rows": png(rows=(b"\0" + b"\x40" * 9) * 3),
            "packed far beyond its size": huge,
            "a row filtered in an unknown way": png(rows=b"\x05" + b"\x40" * 9 + b"\0" + b"\x40" * 9),
            "pixels cut": png(pixels=[chunk(b"IDAT", packed[:-5])]),
            "more after the pixels": png(pixels=[chunk(b"IDAT", packed + b"more")]),
            "pixels broken": png(pixels=[chunk(b"IDAT", b"not packed")]),
            "pixels apart": png(pixels=[chunk(b"IDAT", packed[:3]), chunk(b"tEXt", b"k\0v"), chunk(b"IDAT", packed[3:])]),
            "a palette picture without one": png(colour=3),
            "a colour profile that unpacks without end": png(before=[chunk(b"iCCP", b"p\0\0" + zlib.compress(bytes(50_000_000)))]),
            "texts that together unpack too far": png(before=[chunk(b"zTXt", b"k\0\0" + zlib.compress(bytes(3_000_000)))] * 2),
            "too many pieces": png(before=[chunk(b"tEXt", b"k\0v")] * images.PARTS),
            "too many pixels": png(5001, 5000, colour=0),
            "too wide": png(images.SIDE + 1, 1),
            "no size": png(0, 5),
        })

    def test_unpacking_stays_small_however_far_it_would_go(self):
        data = png(1, 1, rows=bytes(200_000_000))
        tracemalloc.start()
        try:
            self.assertFalse(images.still("image/png", data))
            self.assertLess(tracemalloc.get_traced_memory()[1], 1_000_000)
        finally:
            tracemalloc.stop()

    def test_jpeg_as_encoders_write_it_is_drawn(self):
        for label, data in {"baseline": BASE, "progressive": PROG, "fill bytes": BASE.replace(b"\xff\xdb", b"\xff\xff\xff\xdb", 1),
                            "a comment": BASE[:2] + b"\xff\xfe\0\x04hi" + BASE[2:]}.items():
            with self.subTest(label):
                self.assertEqual(files.inspect("a.jpg", data), ("image", "image/jpeg"))

    def test_a_small_picture_keeps_its_pixels_and_nothing_said_about_them(self):
        part = lambda mark, body: bytes((0xFF, mark)) + (len(body) + 2).to_bytes(2, "big") + body
        said = part(0xE1, b"Exif\0\0GPS-SECRET") + part(0xE0, b"JFXX\0\x10ANOTHER-PICTURE") + part(0xED, b"IPTC-SECRET") + part(0xFE, b"COMMENT-SECRET")
        for label, data in {"baseline": BASE, "progressive": PROG}.items():
            with self.subTest(label):
                loud = data[:2] + said + data[2:]
                small = images.bare_jpeg(loud, 8)
                self.assertTrue(images.still("image/jpeg", small))
                for trace in (b"SECRET", b"ANOTHER", b"Exif", b"JFIF"):
                    self.assertNotIn(trace, small)
                self.assertEqual(small[small.index(b"\xff\xda"):], data[data.index(b"\xff\xda"):])  # the pixels as they were
        for label, data, side in (("too large", BASE, 7), ("not a JPEG", png(), 400), ("cut", BASE[:-5], 400), ("something after it", BASE + b"<script>", 400)):
            with self.subTest(label):
                self.assertIsNone(images.bare_jpeg(data, side))

    def test_the_bounds_themselves_are_taken(self):
        scan = BASE[BASE.index(b"\xff\xda"):-2]
        for name, data in (("a.png", png(5000, 5000, colour=0)), ("a.png", png(images.SIDE, 1)), ("a.jpg", BASE[:-2] + scan * (images.SCANS - 1) + b"\xff\xd9")):
            self.assertTrue(self.drawn(name, data), name)

    def test_jpeg_that_holds_more_than_one_still_picture_is_only_kept(self):
        start, end = jpeg_part(BASE, 0xC0)
        sized = lambda width, height: BASE[:start + 5] + struct.pack(">HH", height, width) + BASE[start + 9:]
        scan = BASE[BASE.index(b"\xff\xda"):-2]
        tables = BASE.index(b"\xff\xc4")
        self.assert_not_drawn("a.jpg", {
            "a second picture after it": BASE + BASE,
            "something after the end": BASE + b"trailer\xff\xd9",
            "no end": BASE[:-2],
            "cut": BASE[:len(BASE) // 2],
            "two frames": BASE[:end] + BASE[start:end] + BASE[end:],
            "no frame": BASE[:start] + BASE[end:],
            "another kind of frame": BASE[:start] + b"\xff\xc3" + BASE[start + 2:],
            "arithmetic": BASE[:start] + b"\xff\xc9" + BASE[start + 2:],
            "four colours": CMYK,
            "twelve bits": BASE[:start + 4] + b"\x0c" + BASE[start + 5:],
            "too many pixels": sized(5001, 5000), "too wide": sized(images.SIDE + 1, 1), "no size": sized(0, 8),
            "too many scans": BASE[:-2] + scan * images.SCANS + b"\xff\xd9",
            "no pixel data": BASE[:jpeg_part(BASE, 0xDA)[1]] + b"\xff\xd9",
            "no scan": BASE[:BASE.index(b"\xff\xda")] + b"\xff\xd9",
            "no tables": BASE[:tables] + BASE[BASE.index(b"\xff\xda"):],
            "too many segments": BASE[:2] + b"\xff\xfe\0\x02" * images.PARTS + BASE[2:],
            "a segment longer than the file": BASE[:2] + b"\xff\xfe\xff\xff" + BASE[2:],
        })

    def test_damage_inside_the_pixel_data_of_a_jpeg_is_not_seen(self):
        """What is promised and what is not: the structure is walked, the compressed pixels are not decoded."""
        data = BASE[:jpeg_part(BASE, 0xDA)[1]] + b"\x00" * 40 + b"\xff\xd9"
        self.assertTrue(self.drawn("a.jpg", data))

    def test_gif_and_webp_are_never_drawn(self):
        gif = base64.b64decode("R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw==")
        webp = b"RIFF\x1a\0\0\0WEBPVP8L\x0d\0\0\0\x2f\0\0\0\x10\x07\x10\x11\x11\x88\x88\xfe\x07\0"
        for name, data in (("a.gif", gif), ("a.webp", webp)):
            self.assertEqual(files.inspect(name, data), NOT_DRAWN, name)

    def test_the_name_and_the_first_bytes_have_to_agree(self):
        for name, data in (("a.png", b"<svg onload=alert(1)>"), ("a.png", BASE), ("a.jpg", png()), ("a.gif", b"MZ\0\0")):
            with self.assertRaises(files.Refused):
                files.inspect(name, data)
        for data in (png(), BASE):  # a picture under another name is not drawn
            self.assertEqual(files.inspect("a.dat", data), NOT_DRAWN)

    def test_whatever_follows_a_first_few_bytes_is_only_kept(self):
        for head, name in ((images.PNG, ".png"), (b"\xff\xd8\xff", ".jpg"), (b"GIF89a", ".gif"), (b"RIFF\0\0\0\0WEBP", ".webp")):
            for n in range(0, 60):
                for tail in (b"\0" * n, b"\xff" * n, bytes(range(n)), bytes(range(n)) + b"\xff\xd9"):
                    self.assertEqual(files.inspect("a" + name, head + tail), NOT_DRAWN, (name, n))
        for n in range(len(png())):
            self.assertFalse(images.still("image/png", png()[:n]))
        for data in (BASE, PROG):
            for n in range(len(data)):
                self.assertFalse(images.still("image/jpeg", data[:n]))

    def test_the_largest_files_are_looked_through_quickly(self):
        start = jpeg_part(BASE, 0xDA)[1]
        worst = BASE[:start] + b"\xff\x00" * (files.ONE // 2) + b"\xff\xd9"
        began = time.monotonic()
        self.assertTrue(images.still("image/jpeg", worst))
        self.assertTrue(images.still("image/png", png(5000, 5000, colour=6)))  # the most pixels taken: 100MB unpacked
        self.assertLess(time.monotonic() - began, 10)

    def test_what_another_encoder_writes_is_drawn(self):
        with tempfile.TemporaryDirectory() as folder:
            source, out = Path(folder) / "a.png", Path(folder) / "a.jpg"
            source.write_bytes(png(64, 48))
            from PIL import Image
            with Image.open(source) as image:
                image.convert("RGB").save(out)
            self.assertTrue(self.drawn("a.jpg", out.read_bytes()))
            again = Path(folder) / "b.png"
            with Image.open(out) as image:
                image.convert("RGB").save(again)
            self.assertTrue(self.drawn("b.png", again.read_bytes()))


if __name__ == "__main__":
    unittest.main()
