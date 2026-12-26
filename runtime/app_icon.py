"""Draw a plain bookmark for the web manifest using only the standard library."""

import struct
import zlib


def app_icon():
    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload)))

    ink, paper = bytes.fromhex("245645"), bytes.fromhex("fff5d8")
    rows = bytearray()
    for y in range(512):
        rows.append(0)
        if 112 <= y < 400:
            inset = max(0, y - 320)
            rows += ink * 160 + paper * (96 - inset) + ink * (2 * inset) + paper * (96 - inset) + ink * 160
        else:
            rows += ink * 512
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">2I5B", 512, 512, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
