"""How the owner made an assistant look: a picture and a colour, set on the 갈피 screen and kept beside the records, never in the code.

A setting is kept with the name and with the registration the name stood for when it was saved. The same name under a new token, a new
consent or a new registration, and a new name, show the default until the owner saves one again; so does a connection with no token left.

Only the owner's web session changes a look (web.py). An assistant can read the looks of those the owner has not hidden, and put several
changes together as one proposal (server.py). Nothing of a proposal is shown as anyone's look until the owner applies it on the screen, and
then all of it is written or none: not if, since it was made, the registration, the look or the hiding of anyone in it changed, also when it
was changed back. The registration a look belongs to says only what a name stands for now, so it can come again; for a proposal there are
marks that do not (registration_marks, the triggers below, and those in chat.py and grants.py). Proposals are kept in this same file, so
applying one is one transaction. Records put back from a backup bring an older list of the hidden with them: until the owner has said anew
who stays hidden (chat.py check_looks) nothing is read, proposed or applied, and what was proposed before stays closed. Nothing here
changes who did what in the records. Standard library only.
"""

import base64
import binascii
from contextlib import closing
import hashlib
import json
import os
import re
import secrets
import sqlite3
import struct
import sys
import time
import zlib

from store import Refused

SCHEMA = """
CREATE TABLE IF NOT EXISTS looks(who TEXT PRIMARY KEY, registration TEXT NOT NULL, color TEXT, picture BLOB, ident TEXT UNIQUE);
-- how often the look of a name has changed, counted by triggers so that an earlier version of the program is counted too
CREATE TABLE IF NOT EXISTS revisions(who TEXT PRIMARY KEY, n INTEGER NOT NULL);
CREATE TRIGGER IF NOT EXISTS look_made AFTER INSERT ON looks BEGIN
 UPDATE revisions SET n=n+1 WHERE who=new.who;
 INSERT INTO revisions SELECT new.who,1 WHERE NOT EXISTS(SELECT 1 FROM revisions WHERE who=new.who); END;
CREATE TRIGGER IF NOT EXISTS look_changed AFTER UPDATE ON looks BEGIN
 UPDATE revisions SET n=n+1 WHERE who IN (old.who, new.who);
 INSERT INTO revisions SELECT new.who,1 WHERE NOT EXISTS(SELECT 1 FROM revisions WHERE who=new.who); END;
CREATE TRIGGER IF NOT EXISTS look_ended AFTER DELETE ON looks BEGIN
 UPDATE revisions SET n=n+1 WHERE who=old.who;
 INSERT INTO revisions SELECT old.who,1 WHERE NOT EXISTS(SELECT 1 FROM revisions WHERE who=old.who); END;
-- mark: of the one who proposed, as it was then
CREATE TABLE IF NOT EXISTS proposals(id INTEGER PRIMARY KEY AUTOINCREMENT, who TEXT NOT NULL, registration TEXT NOT NULL, mark TEXT NOT NULL,
 at INTEGER NOT NULL, reason TEXT NOT NULL, asked TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('pending','stale','applied','dismissed','replaced')));
-- one per name in a proposal. mark, hid, revision, was_*: as they were when it was made. color, ident: what would be shown; picture only where
-- it is a new one
CREATE TABLE IF NOT EXISTS proposal_looks(proposal INTEGER NOT NULL, who TEXT NOT NULL, registration TEXT NOT NULL, mark TEXT NOT NULL,
 hid INTEGER NOT NULL, revision INTEGER NOT NULL, was_color TEXT, was_ident TEXT, color TEXT, picture BLOB, ident TEXT, PRIMARY KEY(proposal, who));
"""
MOST = 50  # names in one proposal
REASON = 200
PAST = 10  # of its own proposals an assistant is told the state of, newest first
SIDE = 96  # the screen draws it at most 64 wide
PNG = b"\x89PNG\r\n\x1a\n"
LARGEST = 48 * 1024  # the pixels of SIDE x SIDE unpack to less than 37,000 bytes, so no honest picture is larger
COLOR = re.compile(r"#[0-9a-f]{6}")
IDENT = re.compile(r"[0-9a-f]{32}")
LINE = (0.15, 0.23)  # relative luminance that stands 3:1 or more off both the light and the dark screens


def given_look(changes):
    """What is to be written: "color" and "picture" (base64 of a PNG), each left out to keep what there is and None to take it away.
    Checked, and the picture written anew from its pixels. A new picture gets an address of its own."""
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
    return given


def seen_as(who, registration, mark, hid, revision, color, ident):
    """What an assistant was shown of one name, to be given back with a change to it. Another after any change, also one changed back."""
    return hashlib.sha256(json.dumps(["galpi-look-seen", who, registration, mark, hid, revision, color, ident]).encode()).hexdigest()[:24]


UNREAD = (OSError, RuntimeError, sqlite3.Error)  # who is registered could not be read just now
AGAIN_LATER = "지금은 등록 상태를 확인할 수 없어 아무것도 하지 않았어요. 잠시 뒤 다시 해 주세요."
GONE = "이 제안은 이미 처리됐거나 새 제안으로 바뀌었어요. 창을 닫고 다시 열어 주세요."


def _file(path):
    """What tells one writing of a file from every other, or None when it is not there."""
    try:
        s = os.stat(path)
    except FileNotFoundError:
        return None
    return [s.st_dev, s.st_ino, s.st_mtime_ns, s.st_ctime_ns, s.st_size]


def registration_marks(tokens, oauth=None, restored=None):
    """() -> (name -> a mark of everything its registration has been through). Unlike look_registrations it never comes back to what it was:
    it moves when the token file or oauth.json is written again, by anybody and for any name, with every new consent for the name, and with
    every restore of the records (restored: () -> what tells that restore from every other, None for records never put back). A
    connection that only ends needs no mark, as nothing but a new consent brings one back. Read it before the registrations when something is
    kept to be compared with, and after them when comparing: then what changes in between counts as a change."""
    def marks():
        files = [_file(tokens.path), _file(tokens.path.parent / "oauth.json")]
        made = oauth.grants.consent_marks() if oauth else {}
        back = restored() if restored else None
        put_back = [back] if back else []  # records never restored keep the marks they had
        return lambda who: hashlib.sha256(json.dumps(["galpi-look-mark", files, made.get(""), made.get(who), *put_back]).encode()).hexdigest()[:24]
    return marks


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

    def __init__(self, path, registrations, marks):
        self.path, self.registrations = path, registrations
        self.marks = marks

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
            db.executescript(SCHEMA)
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
        given = given_look(changes)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            mine = self._expect(who, seen)  # again, holding the file: a save drawn before a new consent cannot replace one made after it
            row = db.execute("SELECT * FROM looks WHERE who=?", (who,)).fetchone()
            kept = dict(row) if row and row["registration"] == mine else {}  # nothing of an earlier registration is carried over
            new = {key: given.get(key, kept.get(key)) for key in ("color", "picture", "ident")}
            before = (row["registration"], row["color"], row["ident"]) if row else None
            if before != ((mine, new["color"], new["ident"]) if new["color"] or new["picture"] else None):  # saved as it was is no change
                self._write(db, who, mine, new)
            db.execute("COMMIT")

    @staticmethod
    def _write(db, who, registration, new):
        if new["color"] or new["picture"]:
            db.execute("INSERT OR REPLACE INTO looks(who,registration,color,picture,ident) VALUES(?,?,?,?,?)",
                       (who, registration, new["color"], new["picture"], new["ident"]))
        else:
            db.execute("DELETE FROM looks WHERE who=?", (who,))

    def reset(self, who):
        """Takes away whatever is kept under the name, of any registration."""
        if self.path.exists():
            with closing(self._connect()) as db:
                db.execute("DELETE FROM looks WHERE who=?", (who,))

    # What an assistant reads and proposes. `hidden`, `turned`: Chats.hiding(); where something is written, whoever calls keeps them from changing
    # meanwhile (Chats.holding_hiding).

    @staticmethod
    def _now(db, who, registration):
        """(revision, colour, picture address) shown for a name under its registration now."""
        turned = db.execute("SELECT n FROM revisions WHERE who=?", (who,)).fetchone()
        row = db.execute("SELECT color,ident FROM looks WHERE who=? AND registration=?", (who, registration)).fetchone()
        return (turned["n"] if turned else 0, row["color"] if row else None, row["ident"] if row else None)

    def _holds(self, db, proposal, hidden, turned, registered):
        """Whether everything is still as it was when this was proposed, so that what the screen shows is what applying it does. Raises
        UNREAD when who is registered cannot be read, which says nothing about it either way."""
        if registered(proposal["who"]) != proposal["registration"]:
            return False
        current = self.registrations()
        mark = self.marks()  # after the registrations: what changes in between is seen
        if mark(proposal["who"]) != proposal["mark"]:
            return False
        for t in db.execute("SELECT who,registration,mark,hid,revision,was_color,was_ident FROM proposal_looks WHERE proposal=?",
                            (proposal["id"],)).fetchall():
            who = t["who"]
            if who in hidden or turned.get(who, 0) != t["hid"] or current.get(who) != t["registration"] or mark(who) != t["mark"]:
                return False
            if self._now(db, who, t["registration"]) != (t["revision"], t["was_color"], t["was_ident"]):
                return False
        return True

    def readable(self, names, hidden, turned):
        """[(name, colour, picture bytes, seen)] of those not hidden. seen is None where no change can be proposed: no connection, or no clear one."""
        try:
            mark = self.marks()  # before the registrations
        except UNREAD as error:
            print(f"looks cannot be proposed: {type(error).__name__}", file=sys.stderr)
            mark = None
        current, shown = self._current(), sorted(set(names) - set(hidden))
        seen = lambda who, *now: seen_as(who, current[who], mark(who), turned.get(who, 0), *now) if mark and current.get(who) else None
        if not self.path.exists():
            return [(who, None, None, seen(who, 0, None, None)) for who in shown]
        with closing(self._connect()) as db:
            db.execute("BEGIN")  # one view of the file
            out = []
            for who in shown:
                mine = current.get(who)
                if not mine:
                    out.append((who, None, None, None))
                    continue
                revision, color, ident = self._now(db, who, mine)
                drawn = db.execute("SELECT picture FROM looks WHERE ident=?", (ident,)).fetchone() if ident else None
                out.append((who, color, drawn["picture"] if drawn else None, seen(who, revision, color, ident)))
            return out

    def propose(self, me, registration, changes, reason, names, hidden, turned, registered):
        """changes: [{"assistant", "seen", "color"?, "picture"?}]; "" takes a part away and a part left out stays. Writes no look.
        The same request again answers with the proposal made then, whatever became of it: a late copy never takes the place of what was
        asked after it. A new one takes the place of the one of mine that still waits."""
        try:
            mark = self.marks()  # before the registrations
            clear = bool(registration) and registered(me) == registration
            current = self.registrations()
        except UNREAD:
            raise Refused(AGAIN_LATER)
        if not clear:
            raise Refused("내 연결이 하나로 분명하지 않아 제안할 수 없어요.")
        if not 0 < len(changes) <= MOST:
            raise Refused(f"한 번에 1명에서 {MOST}명까지 제안할 수 있어요.")
        reason = " ".join(reason.split())
        if len(reason) > REASON:
            raise Refused(f"이유는 {REASON}자까지예요.")
        asked = [{k: c[k] for k in ("assistant", "seen", "color", "picture") if c.get(k) is not None} for c in changes]
        if len({c["assistant"] for c in asked}) != len(asked):
            raise Refused("같은 비서를 두 번 적었어요.")
        asked = hashlib.sha256(json.dumps([reason, sorted(asked, key=lambda c: c["assistant"])], sort_keys=True).encode()).hexdigest()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            again = db.execute("SELECT * FROM proposals WHERE who=? AND registration=? AND asked=? ORDER BY id DESC LIMIT 1",
                               (me, registration, asked)).fetchone()
            if again:
                return self._told(db, again, hidden, turned, registered) | {"created": False}
            targets = []
            for c in changes:
                who = c["assistant"]
                mine = current.get(who)
                if who not in names or who in hidden or not mine:  # which of these it is, is not told
                    raise Refused(f"모양을 제안할 수 있는 비서가 아니에요: {who}. read_looks에서 changeable인 비서만 됩니다.")
                revision, color, ident = self._now(db, who, mine)
                if c["seen"] != seen_as(who, mine, mark(who), turned.get(who, 0), revision, color, ident):
                    raise Refused(f"그 사이 바뀌었어요: {who}. read_looks를 다시 읽고 제안하세요.")
                given = given_look({"color": c["color"] or None} if c.get("color") is not None else {})
                try:
                    given |= given_look({"picture": c["picture"] or None} if c.get("picture") is not None else {})
                except Refused:
                    raise Refused(f"그림을 쓸 수 없어요: {who}. 96×96, 8비트 RGB나 RGBA, 비월 주사 없는 48KB 이하 PNG의 base64여야 해요.")
                after = (given.get("color", color), given.get("ident", ident))
                if after == (color, ident):
                    raise Refused(f"바뀌는 것이 없어요: {who}.")
                targets.append((who, mine, mark(who), turned.get(who, 0), revision, color, ident, after[0], given.get("picture"), after[1]))
            db.execute("UPDATE proposals SET status='replaced' WHERE who=? AND status='pending'", (me,))
            made = db.execute("INSERT INTO proposals(who,registration,mark,at,reason,asked,status) VALUES(?,?,?,?,?,?,'pending')",
                              (me, registration, mark(me), int(time.time()), reason, asked)).lastrowid
            db.executemany("INSERT INTO proposal_looks VALUES(?,?,?,?,?,?,?,?,?,?,?)", [(made, *t) for t in targets])
            self._tidy(db)
            row = db.execute("SELECT * FROM proposals WHERE id=?", (made,)).fetchone()
            out = self._told(db, row, hidden, turned, registered) | {"created": True}
            db.execute("COMMIT")
            return out

    def _told(self, db, p, hidden, turned, registered):
        """What the one who proposed it is told: no more than the state and the names it gave."""
        status = p["status"]
        if status == "pending":
            try:
                status = status if self._holds(db, p, hidden, turned, registered) else "stale"
            except UNREAD:
                pass  # not known to be otherwise
        names = [r["who"] for r in db.execute("SELECT who FROM proposal_looks WHERE proposal=? ORDER BY who", (p["id"],))]
        return {"proposal": p["id"], "status": status, "assistants": names}

    def mine(self, me, registration, hidden, turned, registered):
        """My proposals under this registration, newest first."""
        if not registration or not self.path.exists():
            return []
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            rows = db.execute("SELECT * FROM proposals WHERE who=? AND registration=? ORDER BY id DESC LIMIT ?", (me, registration, PAST)).fetchall()
            return [self._told(db, p, hidden, turned, registered) for p in rows]

    @staticmethod
    def _tidy(db):
        """Pictures of what no longer waits are taken out of the file. The rest stays, so that a request sent again is known."""
        db.execute("UPDATE proposal_looks SET picture=NULL WHERE picture IS NOT NULL AND proposal IN (SELECT id FROM proposals WHERE status<>'pending')")

    # What the owner's screen does with them

    def waiting(self, hidden, turned, registered):
        """The proposals that wait for the owner, oldest first, each with what is shown now and what applying it would show."""
        if not self.path.exists():
            return []
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN")
                rows = db.execute("SELECT * FROM proposals WHERE status='pending' ORDER BY id").fetchall()
                current = self._current() if rows else {}
                out = []
                for p in rows:
                    changes = []
                    for t in db.execute("SELECT * FROM proposal_looks WHERE proposal=? ORDER BY who", (p["id"],)).fetchall():
                        _, color, ident = self._now(db, t["who"], current.get(t["who"]))
                        now = {"color": color, "ident": ident}
                        what = ([("색 빼기" if t["color"] is None else "색 바꿈")] if t["color"] != t["was_color"] else []) + (
                            [("그림 빼기" if t["ident"] is None else "그림 바꿈" if t["was_ident"] else "그림 넣기")] if t["ident"] != t["was_ident"] else [])
                        changes.append({"who": t["who"], "what": what, "before": self._view(now) if color or ident else None,
                                        "after": self._view(t) if t["color"] or t["ident"] else None})
                    try:
                        ready = self._holds(db, p, hidden, turned, registered)
                    except UNREAD:
                        ready = False
                    out.append({"proposal": p["id"], "by": p["who"], "reason": p["reason"], "changes": changes, "ready": ready})
                return out
        except (OSError, sqlite3.Error) as error:  # it must not take the screens down
            print(f"{self.path.name} is not used: {type(error).__name__}", file=sys.stderr)
            return []

    def _pending(self, db, number):
        row = db.execute("SELECT * FROM proposals WHERE id=? AND status='pending'", (number,)).fetchone()
        if not row:
            raise Refused(GONE)
        return row

    def apply(self, number, hidden, turned, registered):
        """All of one proposal, or nothing of it. One that no longer holds is closed. A change of registration made while this runs comes
        after it, as one made right after: what is written belongs to the registration that was checked."""
        if not self.path.exists():
            raise Refused(GONE)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            p = self._pending(db, number)
            try:
                holds = self._holds(db, p, hidden, turned, registered)
            except UNREAD:
                raise Refused(AGAIN_LATER)  # it goes on waiting: what has changed stays changed, and is found then
            if holds:
                for t in db.execute("SELECT * FROM proposal_looks WHERE proposal=?", (number,)).fetchall():
                    drawn = t["picture"]
                    if t["ident"] and drawn is None:  # it keeps the picture it has
                        drawn = db.execute("SELECT picture FROM looks WHERE ident=?", (t["ident"],)).fetchone()["picture"]
                    self._write(db, t["who"], t["registration"], {"color": t["color"], "picture": drawn, "ident": t["ident"]})
            db.execute("UPDATE proposals SET status=? WHERE id=?", ("applied" if holds else "stale", number))
            self._tidy(db)
            db.execute("COMMIT")
        if not holds:
            raise Refused("제안한 뒤에 바뀐 것이 있어 아무것도 바꾸지 않았어요. 비서에게 다시 제안해 달라고 해 주세요.")

    def dismiss(self, number):
        if not self.path.exists():
            raise Refused(GONE)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            self._pending(db, number)
            db.execute("UPDATE proposals SET status='dismissed' WHERE id=?", (number,))
            self._tidy(db)
            db.execute("COMMIT")

    # After records were put back (chat.py check_looks)

    def asked(self, names, hidden, turned, restored):
        """(basis, who is asked about): every registered name and every hidden one. basis changes when any of this does, also when it is
        changed back, and with every restore: an answer counts only for what the owner was shown."""
        try:
            marks = self.marks()  # before the registrations
            current = self.registrations(include_dual=True)
        except UNREAD:
            raise Refused(AGAIN_LATER)
        listed = sorted(set(names) | set(hidden))
        basis = json.dumps(["galpi-look-check", restored, [[who, current.get(who), marks(who), who in hidden, turned.get(who, 0)] for who in listed]])
        return hashlib.sha256(basis.encode()).hexdigest(), [{"who": who, "connected": who in names, "hidden": who in hidden} for who in listed]

    def end_waiting(self):
        """Closes every proposal that waits, for good."""
        if not self.path.exists():
            return
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE proposals SET status='stale' WHERE status='pending'")
                self._tidy(db)
                db.execute("COMMIT")
        except (OSError, sqlite3.Error):
            raise Refused("외형 파일을 쓸 수 없어 확인을 저장하지 않았어요. 잠시 뒤 다시 해 주세요.")

    def image(self, ident):
        """The PNG at that address, while it belongs to the registration its name has now or is part of a proposal that waits; else None."""
        if not IDENT.fullmatch(ident) or not self.path.exists():
            return None
        try:
            with closing(self._connect()) as db:
                proposed = db.execute("SELECT t.picture FROM proposal_looks t JOIN proposals p ON p.id=t.proposal"
                                      " WHERE t.ident=? AND t.picture IS NOT NULL AND p.status='pending'", (ident,)).fetchone()
                if proposed:
                    return proposed["picture"]
                row = db.execute("SELECT who,registration,picture FROM looks WHERE ident=?", (ident,)).fetchone()
        except (OSError, sqlite3.Error):
            return None
        return row["picture"] if row and self._current().get(row["who"]) == row["registration"] else None
