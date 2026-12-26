"""How the owner made an assistant look: a picture and a colour, set on the 갈피 screen and kept beside the records, never in the code.

A setting is kept with the name and with the registration the name stood for when it was saved. The same name under a new token, a new
consent or a new registration, and a new name, show the default until the owner saves one again; so does a connection with no token left. Only the owner's web session reads or
writes here (web.py): there is no MCP tool. Nothing here changes who did what in the records. Standard library only.
"""

import base64
import binascii
from contextlib import closing
import hashlib
import os
import re
import secrets
import sqlite3
import struct
import sys
import zlib

from store import Refused

SCHEMA = "CREATE TABLE IF NOT EXISTS looks(who TEXT PRIMARY KEY, registration TEXT NOT NULL, color TEXT, picture BLOB, ident TEXT UNIQUE)"
SIDE = 96  # the screen draws it at most 64 wide
PNG = b"\x89PNG\r\n\x1a\n"
LARGEST = 48 * 1024  # the pixels of SIDE x SIDE unpack to less than 37,000 bytes, so no honest picture is larger
COLOR = re.compile(r"#[0-9a-f]{6}")
IDENT = re.compile(r"[0-9a-f]{32}")
LINE = (0.15, 0.23)  # relative luminance that stands 3:1 or more off both the light and the dark screens


def look_registration(kind, value):
    """What one registration is known by here. Not the token, its digest or the app, and not to be turned back into them."""
    return hashlib.sha256(f"galpi-look\0{kind}\0{value}".encode()).hexdigest()


def look_registrations(tokens, oauth=None):
    """() -> {name: the registration it stands for now}. A token: until it is replaced or taken away. A connection: the random mark of its
    consent (grants.py), only while some token of it is alive; a refresh keeps the mark, every consent makes another, also in the same
    second. A name with both is not clearly either, so it has none. The same rule as the attached-files branch."""
    def current(include_dual=False):
        given = {who: look_registration("token", digest) for who, digest in tokens.load().items()}
        for who, made in (oauth.generations() if oauth else {}).items():
            if given.pop(who, None) is None:
                given[who] = look_registration("oauth", made)
            elif include_dual:
                given[who] = None  # only the owner's settings list needs the reason
        return given
    return current


def picture(data):
    """A PNG of SIDE x SIDE, written anew from its pixels alone: no text, EXIF, colour profile or second frame. Raises ValueError for
    anything else. The screen draws whatever was chosen into such a PNG before sending, so no other format has to be read here."""
    if len(data) > LARGEST or not data.startswith(PNG):
        raise ValueError("not a small PNG")
    at, header, packed, last = len(PNG), None, [], b""
    try:
        while True:
            length, kind = struct.unpack_from(">I4s", data, at)
            end = at + 12 + length
            if end > len(data) or zlib.crc32(data[at + 4:end - 4]) != int.from_bytes(data[end - 4:end], "big"):
                raise ValueError("broken chunk")
            body, at = data[at + 8:end - 4], end
            if header is None:
                if kind != b"IHDR" or length != 13:
                    raise ValueError("no header")
                header = body
                width, height, depth, colour, packing, filtering, interlaced = struct.unpack(">IIBBBBB", body)
                if (width, height, depth, packing, filtering, interlaced) != (SIDE, SIDE, 8, 0, 0, 0) or colour not in (2, 6):
                    raise ValueError("another shape")
            elif kind == b"IDAT":
                if packed and last != b"IDAT":
                    raise ValueError("pixels in pieces")
                packed.append(body)
            elif kind == b"IEND":
                break
            elif kind == b"IHDR" or not kind[0] & 0x20:  # a second header, or a part that may not be left out
                raise ValueError("unknown chunk")
            last = kind
        if length or at != len(data):
            raise ValueError("something after the end")
        stride = 1 + SIDE * (3 if colour == 2 else 4)
        unpack = zlib.decompressobj()
        pixels = unpack.decompress(b"".join(packed), SIDE * stride + 1)  # never further than the header says
    except (struct.error, zlib.error) as error:
        raise ValueError("unreadable") from error
    if len(pixels) != SIDE * stride or not unpack.eof or unpack.unused_data or max(pixels[::stride]) > 4:  # first of a row: its filter
        raise ValueError("wrong pixels")

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return PNG + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels, 9)) + chunk(b"IEND", b"")


def luminance(rgb):
    r, g, b = (v / 3294.6 if v <= 10 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def shades(color):
    """(the colour of the initial on it, the colour for its ring and lines). The first stands at 4.5:1 or more on the colour itself,
    the second is the colour made as much darker or lighter as it takes to be seen on both screens."""
    rgb = bytes.fromhex(color[1:])
    y = luminance(rgb)
    ink = "#000000" if (y + 0.05) / 0.05 >= 1.05 / (y + 0.05) else "#ffffff"
    line, towards, low, high = rgb, 0 if y > LINE[1] else 255, 0.0, 1.0
    for _ in range(24):
        now = luminance(line)
        if LINE[0] <= now <= LINE[1]:
            break
        mix = (low + high) / 2
        line = bytes(round(v + (towards - v) * mix) for v in rgb)
        if (luminance(line) > LINE[1]) == (towards == 0):  # not far enough yet
            low = mix
        else:
            high = mix
    return ink, "#" + line.hex()


class Looks:
    """One file of its own: taking it away resets every look and touches no record, and the version before does not see it."""

    def __init__(self, path, registrations):
        self.path, self.registrations = path, registrations

    def _current(self, include_dual=False):
        try:
            return self.registrations(include_dual=True) if include_dual else self.registrations()
        except (OSError, RuntimeError, sqlite3.Error) as error:  # who is registered is not known: nobody has a look of their own
            print(f"looks are not used: {type(error).__name__}", file=sys.stderr)
            return {}

    def _connect(self):
        os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600))
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA secure_delete=ON")  # a picture that was taken away does not stay in the file
            db.execute(SCHEMA)
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _rows(self):
        if not self.path.exists():
            return {}
        try:
            with closing(self._connect()) as db:
                return {r["who"]: r for r in db.execute("SELECT who,registration,color,ident FROM looks")}
        except (OSError, sqlite3.Error) as error:  # it must not take the screens down
            print(f"{self.path.name} is not used: {type(error).__name__}", file=sys.stderr)
            return {}

    @staticmethod
    def _view(row):
        out = {"color": row["color"], "ink": None, "line": None, "picture": f"/look/{row['ident']}" if row["ident"] else None}
        if row["color"]:
            out["ink"], out["line"] = shades(row["color"])
        return out

    def shown(self):
        """{name: its look} for those whose setting belongs to the registration the name has now."""
        rows = self._rows()
        current = self._current() if rows else {}
        return {who: self._view(r) for who, r in rows.items() if current.get(who) == r["registration"]}

    def settings(self):
        """For the settings screen: everyone registered, then names that only have a setting left. `old`: something is kept that belongs
        to an earlier registration and is not used; it can only be taken away."""
        current, rows, out = self._current(include_dual=True), self._rows(), []
        for who in sorted(current) + sorted(set(rows) - set(current)):
            row, mine = rows.get(who), current.get(who)
            used = bool(row) and row["registration"] == mine
            out.append({"who": who, "registration": mine, "look": self._view(row) if used else None, "old": bool(row) and not used})
            if who in current and not mine:
                out[-1]["dual"] = True
        return out

    def _expect(self, who, seen):
        """The registration `who` has now, if it is the one the screen was drawn for."""
        mine = self._current().get(who)
        if not mine:
            raise Refused("연결돼 있지 않은 비서예요.")
        if seen != mine:
            raise Refused("이 비서의 등록이 바뀌었어요. 창을 닫고 다시 열어 주세요.")
        return mine

    def save(self, who, seen, changes):
        """`seen`: the registration the screen was drawn for. `changes`: "color" and "picture" (base64 of a PNG), each left out to keep
        what there is and None to take it away."""
        self._expect(who, seen)  # before anything is read or made
        given = {}
        if "color" in changes:
            color = changes["color"]
            if color is not None and not (isinstance(color, str) and COLOR.fullmatch(color.lower())):
                raise Refused("색은 #1f6fd6 같은 여섯 자리 값이어야 해요.")
            given["color"] = color and color.lower()
        if "picture" in changes:
            sent = changes["picture"]
            try:
                given["picture"] = None if sent is None else picture(base64.b64decode(sent, validate=True))
            except (TypeError, ValueError, binascii.Error):
                raise Refused("그림을 쓸 수 없어요. PNG나 JPEG 파일을 다시 골라 주세요.")
            given["ident"] = None if sent is None else secrets.token_hex(16)  # another picture, another address
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            mine = self._expect(who, seen)  # again, holding the file: a save drawn before a new consent cannot replace one made after it
            row = db.execute("SELECT * FROM looks WHERE who=?", (who,)).fetchone()
            kept = dict(row) if row and row["registration"] == mine else {}  # nothing of an earlier registration is carried over
            new = {key: given.get(key, kept.get(key)) for key in ("color", "picture", "ident")}
            if new["color"] or new["picture"]:
                db.execute("INSERT OR REPLACE INTO looks(who,registration,color,picture,ident) VALUES(?,?,?,?,?)",
                           (who, mine, new["color"], new["picture"], new["ident"]))
            else:
                db.execute("DELETE FROM looks WHERE who=?", (who,))
            db.execute("COMMIT")

    def reset(self, who):
        """Takes away whatever is kept under the name, of any registration."""
        if self.path.exists():
            with closing(self._connect()) as db:
                db.execute("DELETE FROM looks WHERE who=?", (who,))

    def image(self, ident):
        """The PNG at that address, while it belongs to the registration its name has now; else None."""
        if not IDENT.fullmatch(ident) or not self.path.exists():
            return None
        try:
            with closing(self._connect()) as db:
                row = db.execute("SELECT who,registration,picture FROM looks WHERE ident=?", (ident,)).fetchone()
        except (OSError, sqlite3.Error):
            return None
        return row["picture"] if row and self._current().get(row["who"]) == row["registration"] else None
