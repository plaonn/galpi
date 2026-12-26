"""Which pictures are drawn on the screen and handed to an assistant as pictures: still PNG and JPEG of a bounded size, and nothing else.

Everything else is kept as it was put in and can only be downloaded. No picture is converted and no image library is used.
  PNG  every chunk is checked, and the compressed pixels are unpacked, in pieces and no further than the size says, to see that they are all there.
  JPEG the structure is walked: one frame, a few scans, nothing after the end. The compressed pixels themselves are not decoded here, so damage
       inside them is not seen. What it can cost whoever draws it is still bounded by the size and the number of scans.
GIF and WebP are never drawn: they can move, and their pixels cannot be checked without a decoder.
"""

import re
import struct
import zlib

PIXELS, SIDE = 25_000_000, 16_384  # about 100MB once drawn
SCANS = 32  # a progressive JPEG usually has about ten; each one is a pass over the whole picture
PARTS = 20_000  # chunks of a PNG, segments of a JPEG
UNPACKED = 4 * 1024 * 1024  # bytes that the compressed text and colour chunks of a PNG may unpack to, together

PNG = b"\x89PNG\r\n\x1a\n"
_DEPTHS = {0: (1, 2, 4, 8), 2: (8,), 3: (1, 2, 4, 8), 4: (8,), 6: (8,)}  # colour type -> bit depths taken
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_MOVING = (b"acTL", b"fcTL", b"fdAT")  # an animated PNG
_MARKER = re.compile(rb"\xff(?![\x00\xd0-\xd7\xff])")  # inside a scan: the next thing that is not pixel data


def _fits(width, height):
    return 0 < width <= SIDE and 0 < height <= SIDE and width * height <= PIXELS


def _unpack(stream, limit):
    """Bytes it unpacks to, or None when it is broken, cut, followed by something else or longer than the limit."""
    z = zlib.decompressobj()
    out = z.decompress(stream, limit + 1)
    return len(out) if len(out) <= limit and z.eof and not z.unused_data else None


def _packed_text(kind, body):
    """The compressed part of a chunk that has one, else None."""
    name, nul, rest = bytes(body).partition(b"\0")
    if not nul:
        raise ValueError
    if kind in (b"iCCP", b"zTXt"):
        return rest[1:]
    if rest[:1] == b"\x01":  # a compressed iTXt
        return rest[2:].split(b"\0", 2)[2]
    return None


def _png(data):
    view, at, parts, unpacked = memoryview(data), len(PNG), 0, 0
    header = z = None
    seen, got, stride, expected, last = set(), 0, 0, 0, b""
    while at + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, at)
        end = at + 12 + length
        parts += 1
        if parts > PARTS or end > len(data) or zlib.crc32(view[at + 4:end - 4]) != int.from_bytes(view[end - 4:end], "big"):
            return False
        body, at = view[at + 8:end - 4], end
        if header is None:
            if kind != b"IHDR" or length != 13:
                return False
            width, height, depth, colour, packing, filtering, interlaced = header = struct.unpack(">IIBBBBB", body)
            if not _fits(width, height) or depth not in _DEPTHS.get(colour, ()) or packing or filtering or interlaced:
                return False
            stride = 1 + (width * depth * _CHANNELS[colour] + 7) // 8
            expected, z = height * stride, zlib.decompressobj()
        elif kind == b"IDAT":
            if b"IDAT" in seen and last != b"IDAT":
                return False
            buffer = body
            while True:
                out = z.decompress(buffer, 65536)
                rows = out[-got % stride::stride]  # the first byte of each row says how it was filtered
                got += len(out)
                if got > expected or (rows and max(rows) > 4) or z.unused_data:
                    return False
                buffer = z.unconsumed_tail
                if not buffer and len(out) < 65536:
                    break
        elif kind == b"IEND":
            return not length and at == len(data) and z.eof and got == expected and (header[3] != 3 or b"PLTE" in seen)
        elif kind == b"IHDR" or kind in _MOVING or (not kind[0] & 0x20 and kind != b"PLTE"):  # an unknown chunk that must be understood
            return False
        elif kind in (b"iCCP", b"zTXt", b"iTXt"):
            packed = _packed_text(kind, body)
            if packed is not None:
                size = _unpack(packed, UNPACKED - unpacked)
                if size is None:
                    return False
                unpacked += size
        seen.add(kind)
        last = kind
    return False


def _jpeg(data):
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        return False
    at, parts, scans, frame, tables = 2, 0, 0, None, set()
    while at + 2 <= len(data):
        if data[at] != 0xFF:
            return False
        mark = data[at + 1]
        if mark == 0xFF:  # fill
            at += 1
            continue
        at += 2
        if mark == 0xD9:  # the end, and nothing after it: a second picture there would be another frame
            return bool(scans) and at == len(data)
        parts += 1
        length = int.from_bytes(data[at:at + 2], "big")
        if parts > PARTS or length < 2 or at + length > len(data):
            return False
        body, at = data[at + 2:at + length], at + length
        if mark in (0xC0, 0xC1, 0xC2):  # baseline, extended, progressive
            if frame or len(body) < 6:
                return False
            precision, height, width, count = struct.unpack_from(">BHHB", body)
            sampling = body[7::3][:count]
            if precision != 8 or count not in (1, 3) or len(body) != 6 + 3 * count or not _fits(width, height) \
                    or not all(1 <= s >> 4 <= 4 and 1 <= s & 15 <= 4 for s in sampling):
                return False
            frame = count
        elif mark in (0xDB, 0xC4):
            tables.add(mark)
        elif mark == 0xDA:
            scans += 1
            if not frame or tables != {0xDB, 0xC4} or scans > SCANS or not body or not 1 <= body[0] <= frame or len(body) != 4 + 2 * body[0]:
                return False
            found = _MARKER.search(data, at)
            if not found or found.start() == at:  # no pixel data at all, or no end to it
                return False
            at = found.start()
        elif not (mark == 0xDD or mark == 0xFE or 0xE0 <= mark <= 0xEF):  # restart interval, comment, application data; all else is not taken
            return False
    return False


def still(mime, data):
    """Whether these bytes are a still picture of that type that may be drawn. Anything that cannot be read through is not."""
    check = {"image/png": _png, "image/jpeg": _jpeg}.get(mime)
    try:
        return bool(check and data.startswith(PNG if mime == "image/png" else b"\xff\xd8") and check(data))
    except (IndexError, ValueError, struct.error, zlib.error):
        return False


def bare_jpeg(data, side):
    """A still JPEG no larger than side, with its application and comment segments (EXIF, place, colour profile) taken out; else None."""
    if not still("image/jpeg", data):
        return None
    out, at = bytearray(data[:2]), 2
    while data[at + 1] != 0xD9:
        mark = data[at + 1]
        if mark == 0xFF:
            at += 1
            continue
        end = at + 2 + int.from_bytes(data[at + 2:at + 4], "big")
        if mark in (0xC0, 0xC1, 0xC2) and max(struct.unpack_from(">HH", data, at + 5)) > side:
            return None
        if mark == 0xDA:
            end = _MARKER.search(data, end).start()
        if not (0xE0 <= mark <= 0xEF or mark == 0xFE):
            out += data[at:end]
        at = end
    return bytes(out + data[at:])


DRAWN = ("image/png", "image/jpeg")
