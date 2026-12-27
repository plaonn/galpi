"""Which app may act as which assistant, and the tokens it holds. Standard library only, so admin.py can use it too.

One assistant has at most one connected app and one app is at most one assistant. An app is one OAuth client
registration, never "ChatGPT" as a whole. Only digests of tokens are stored. This file is separate from the records,
so removing it removes every connection and nothing else.
"""

from contextlib import closing
import hashlib
import json
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

import latency
from settings import PREISSUED

ACCESS, REFRESH = 3600, 30 * 86400
GRACE = 60  # an app that lost the answer to a refresh may ask once more; later than that a used token means it leaked
IDLE_CLIENT, MOST_CLIENTS = 86400, 200  # anyone may register an app, so unapproved ones do not stay
CLIENT_ID = re.compile(r"[\w-]{32,128}", re.ASCII)

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients(id TEXT PRIMARY KEY, info TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS connections(who TEXT PRIMARY KEY, client TEXT NOT NULL UNIQUE, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS tokens(
 digest TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('access','refresh')), who TEXT NOT NULL, client TEXT NOT NULL,
 aud TEXT NOT NULL, until INTEGER NOT NULL, used INTEGER);
-- A random mark for each consent, for what was let to that very connection (attached files). A refresh only touches `tokens`, so it keeps the mark.
-- Triggers, so that the mark also changes when an earlier version of the program connects or disconnects.
CREATE TABLE IF NOT EXISTS generations(who TEXT PRIMARY KEY, generation TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS generation_made AFTER INSERT ON connections BEGIN
 DELETE FROM generations WHERE who=new.who; INSERT INTO generations VALUES(new.who, lower(hex(randomblob(16)))); END;
CREATE TRIGGER IF NOT EXISTS generation_anew AFTER UPDATE ON connections BEGIN
 DELETE FROM generations WHERE who IN (old.who, new.who); INSERT INTO generations VALUES(new.who, lower(hex(randomblob(16)))); END;
CREATE TRIGGER IF NOT EXISTS generation_ended AFTER DELETE ON connections BEGIN DELETE FROM generations WHERE who=old.who; END;
CREATE TABLE IF NOT EXISTS rotations(
 who TEXT PRIMARY KEY, client TEXT NOT NULL, aud TEXT NOT NULL, conn_at INTEGER NOT NULL,
 rotated_at INTEGER NOT NULL, refresh_digest TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS rotations_inserted AFTER INSERT ON connections BEGIN
 DELETE FROM rotations WHERE who=new.who; END;
CREATE TRIGGER IF NOT EXISTS rotations_updated AFTER UPDATE ON connections BEGIN
 DELETE FROM rotations WHERE who IN (old.who, new.who); END;
CREATE TRIGGER IF NOT EXISTS rotations_deleted AFTER DELETE ON connections BEGIN
 DELETE FROM rotations WHERE who=old.who; END;
-- One random mark for the latest consent ever made for each name. Unlike `generations` it stays when the connection goes, so that a name
-- which had another registration for a while is told from one that never had (looks.py). '' marks the file itself: a new file, another mark.
CREATE TABLE IF NOT EXISTS consented(who TEXT PRIMARY KEY, mark TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS consented_made AFTER INSERT ON connections BEGIN
 DELETE FROM consented WHERE who=new.who; INSERT INTO consented VALUES(new.who, lower(hex(randomblob(16)))); END;
CREATE TRIGGER IF NOT EXISTS consented_anew AFTER UPDATE ON connections BEGIN
 DELETE FROM consented WHERE who IN (old.who, new.who); INSERT INTO consented VALUES(new.who, lower(hex(randomblob(16))));
 INSERT INTO consented SELECT old.who, lower(hex(randomblob(16))) WHERE old.who<>new.who; END;
-- A rotation shows that an answer was sent, not that it arrived. For the latest one: `chained` when it was asked for with the token the one
-- before it gave, `seen` when a call then came with the access token it gave itself. Bound to the consent mark: another consent or a
-- restore proves nothing. An earlier version writes no row here, so what it rotates is not proven.
CREATE TABLE IF NOT EXISTS receipts(
 who TEXT PRIMARY KEY, generation TEXT NOT NULL, refresh_digest TEXT NOT NULL, access_digest TEXT NOT NULL,
 chained INTEGER NOT NULL, seen INTEGER);
"""
# Connections made before there were marks get one when the file is opened. An INSERT takes the write lock even when it adds no row, so it runs only
# when a mark is missing: otherwise a long read elsewhere would keep the file from being opened at all.
UNMARKED = "SELECT 1 FROM connections WHERE who NOT IN (SELECT who FROM generations)"
MARK = "INSERT OR IGNORE INTO generations SELECT who, lower(hex(randomblob(16))) FROM connections"
UNBEGUN = "SELECT 1 FROM consented WHERE who=''"
BEGIN_MARKS = "INSERT OR IGNORE INTO consented VALUES('', lower(hex(randomblob(16))))"


class Denied(Exception):
    """Carries a sentence for the user."""


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def load_settings(data):
    """The settings in oauth.json, or None when it is not there."""
    path = data / "oauth.json"
    if not path.exists():
        return None
    if path.stat().st_mode & 0o077:
        raise RuntimeError("oauth.json must be mode 0600")
    s = json.loads(path.read_text())
    if not isinstance(s, dict):
        raise RuntimeError("oauth.json: must be a JSON object")
    for key in ("base", "login_check", "owner"):
        if not isinstance(s.get(key), str):
            raise RuntimeError(f"oauth.json: {key} is required")
    base, check = urlsplit(s["base"]), urlsplit(s["login_check"])
    local = ("localhost", "127.0.0.1")
    if (base.scheme != "https" and base.hostname not in local) or base.path or base.query:
        raise RuntimeError("oauth.json: base must be an https origin")
    if check.scheme != "http" or check.hostname not in local:
        raise RuntimeError("oauth.json: login_check must be on this host")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", s["owner"]) or not isinstance(s.get("assistants"), list) or not s["assistants"] or not all(isinstance(a, str) and a for a in s["assistants"]):
        raise RuntimeError("oauth.json: owner and assistants are required")
    given = s.get("preissued", {})
    if not isinstance(given, dict) or not set(given) <= set(PREISSUED):
        raise RuntimeError("oauth.json: preissued may name only " + ", ".join(PREISSUED))
    for entry in given.values():
        if not isinstance(entry, dict) or set(entry) != {"client_id", "assistant"} or not all(isinstance(v, str) and v for v in entry.values()):
            raise RuntimeError("oauth.json: a preissued app has exactly client_id and assistant")
        if not CLIENT_ID.fullmatch(entry["client_id"]):
            raise RuntimeError("oauth.json: a preissued client_id is 32 to 128 letters, digits, _ or -")
        if entry["assistant"] in s["assistants"]:
            raise RuntimeError("oauth.json: the assistant of a preissued app may not be in assistants too")
    return s


class Grants:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = path, clock
        with closing(self._connect()) as db:
            db.executescript(SCHEMA)
            if db.execute(UNMARKED).fetchone():
                db.execute(MARK)
            if not db.execute(UNBEGUN).fetchone():
                db.execute(BEGIN_MARKS)
        path.chmod(0o600)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def _run(self, work):
        with closing(self._connect()) as db:
            with latency.stage("db_lock"):
                db.execute("BEGIN IMMEDIATE")
            try:
                with latency.stage("db_exec"):
                    out = work(db, int(self.clock()))
            except BaseException:
                db.execute("ROLLBACK")
                raise
            with latency.stage("db_commit"):
                db.execute("COMMIT")
            return out

    # apps

    def register(self, ident, info):
        def work(db, now):
            db.execute("DELETE FROM clients WHERE at<? AND id NOT IN (SELECT client FROM connections)", (now - IDLE_CLIENT,))
            if db.execute("SELECT COUNT(*) FROM clients").fetchone()[0] >= MOST_CLIENTS:
                raise Denied("등록 요청이 너무 많습니다.")
            db.execute("INSERT INTO clients VALUES(?,?,?)", (ident, json.dumps(info, ensure_ascii=False), now))
        self._run(work)

    def client(self, ident):
        with closing(self._connect()) as db:
            row = db.execute("SELECT info FROM clients WHERE id=?", (ident,)).fetchone()
        return json.loads(row["info"]) if row else None

    # connections

    def connections(self):
        with closing(self._connect()) as db:
            rows = db.execute("SELECT who,client,c.at,info FROM connections c LEFT JOIN clients ON id=client ORDER BY who").fetchall()
        return {r["who"]: {"client": r["client"], "at": r["at"], "callback": (json.loads(r["info"] or "{}").get("redirect_uris") or [""])[0]} for r in rows}

    def consent_marks(self):
        """{name: the mark of the latest consent ever made for it}, and under '' the mark of this file."""
        with closing(self._connect()) as db:
            return {r["who"]: r["mark"] for r in db.execute("SELECT who,mark FROM consented")}

    def check(self, who, client, replace, db=None):
        """Raises unless this app may become this assistant; returns whether that changes the app."""
        rows = db.execute("SELECT who,client FROM connections").fetchall() if db else [
            {"who": w, "client": c["client"]} for w, c in self.connections().items()]
        for r in rows:
            if r["client"] == client and r["who"] != who:
                raise Denied(f"이 앱은 이미 {r['who']}입니다. 한 앱을 두 비서로 쓸 수 없습니다.")
            if r["who"] == who and r["client"] != client and not replace:
                raise Denied(f"{who}에는 이미 다른 앱이 연결돼 있습니다. 바꾸려면 교체에 표시해 주세요.")
        return not any(r["who"] == who and r["client"] == client for r in rows)

    def connect(self, who, client, aud, replace=False):
        """(access, refresh, whether the app is new for this assistant). Every earlier token of the assistant ends."""
        def work(db, now):
            changed = self.check(who, client, replace, db)
            db.execute("DELETE FROM tokens WHERE who=?", (who,))
            db.execute("DELETE FROM rotations WHERE who=?", (who,))
            db.execute("INSERT INTO connections VALUES(?,?,?) ON CONFLICT(who) DO UPDATE SET client=excluded.client, at=excluded.at", (who, client, now))
            return *self._mint(db, now, who, client, aud), changed
        return self._run(work)

    def disconnect(self, who):
        def work(db, now):
            db.execute("DELETE FROM tokens WHERE who=?", (who,))
            db.execute("DELETE FROM rotations WHERE who=?", (who,))
            return db.execute("DELETE FROM connections WHERE who=?", (who,)).rowcount > 0
        return self._run(work)

    # tokens

    def _mint(self, db, now, who, client, aud):
        db.execute("DELETE FROM tokens WHERE until<=?", (now,))
        pair = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        for token, kind, life in zip(pair, ("access", "refresh"), (ACCESS, REFRESH)):
            db.execute("INSERT INTO tokens VALUES(?,?,?,?,?,?,NULL)", (digest(token), kind, who, client, aud, now + life))
        return pair

    def _find(self, db, token, kind, now):
        return db.execute(
            "SELECT t.* FROM tokens t JOIN connections c ON c.who=t.who AND c.client=t.client WHERE digest=? AND kind=? AND until>?",
            (digest(token), kind, now)).fetchone()

    def access(self, token, aud):
        """Read the assistant, app and consent of this request in one snapshot."""
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT c.who,c.client,g.generation FROM tokens t JOIN connections c ON c.who=t.who AND c.client=t.client"
                " LEFT JOIN generations g ON g.who=c.who WHERE t.digest=? AND t.kind='access' AND t.until>? AND t.aud=?",
                (digest(token), int(self.clock()), aud)).fetchone()
        return tuple(row) if row else (None, None, None)

    def holder(self, token, aud):
        return self.access(token, aud)[:2]

    def who(self, token, aud):
        return self.holder(token, aud)[0]

    def refresh_owner(self, token, client):
        """Assistant name of a live refresh token of this app, or None."""
        with closing(self._connect()) as db:
            row = self._find(db, token, "refresh", int(self.clock()))
        return row["who"] if row and row["client"] == client else None

    def generation_of(self, token, aud):
        """The mark of the connection a live access token belongs to, else None."""
        return self.access(token, aud)[2]

    def renew_generations(self):
        """Every connection gets a new mark, as after a new consent: what was let to it before has to be let again. For records put back."""
        def renew(db, now):
            db.execute("UPDATE generations SET generation=lower(hex(randomblob(16)))")
            db.execute("DELETE FROM rotations")  # a restored copy cannot prove a fresh rotation
        self._run(renew)

    def live_generations(self, aud=None, who=None):
        """Bind each live mark to the exact app in the same read. A connection row alone is not proof."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT c.who,c.client,g.generation FROM connections c LEFT JOIN generations g ON g.who=c.who"
                " WHERE (?1 IS NULL OR c.who=?1) AND EXISTS(SELECT 1 FROM tokens t"
                " WHERE t.who=c.who AND t.client=c.client AND t.until>?2 AND (?3 IS NULL OR t.aud=?3)"
                " AND (t.kind='access' OR t.used IS NULL))", (who, int(self.clock()), aud)).fetchall()
        if any(not r["generation"] for r in rows):
            raise RuntimeError("missing consent generation")
        return {r["who"]: (r["client"], r["generation"]) for r in rows}

    def generation(self, who):
        """The mark of this assistant's connection while some token of it is alive. None after sign-out, disconnect, or a month unused."""
        current = self.live_generations(who=who).get(who)
        return current[1] if current else None

    def holds(self, token, client):
        """Whether this is a live refresh token of this app."""
        return self.refresh_owner(token, client) is not None

    def refresh(self, token, client, allowed=None):
        """A new pair, or None. A token used again after the grace period ends all tokens of that connection."""
        def work(db, now):
            row = self._find(db, token, "refresh", now)
            if not row or row["client"] != client or (allowed is not None and row["who"] not in allowed):
                return None
            if row["used"] is not None and now - row["used"] > GRACE:
                db.execute("DELETE FROM tokens WHERE who=?", (row["who"],))
                db.execute("DELETE FROM rotations WHERE who=?", (row["who"],))
                return None
            db.execute("UPDATE tokens SET used=COALESCE(used,?) WHERE digest=?", (now, row["digest"]))
            chained = db.execute(
                "SELECT 1 FROM receipts p JOIN generations g ON g.who=p.who AND g.generation=p.generation WHERE p.who=? AND p.refresh_digest=?",
                (row["who"], row["digest"])).fetchone() is not None
            access, new_refresh = self._mint(db, now, row["who"], client, row["aud"])
            db.execute("INSERT OR REPLACE INTO receipts SELECT who,generation,?,?,?,NULL FROM generations WHERE who=?",
                       (digest(new_refresh), digest(access), chained, row["who"]))
            conn = db.execute("SELECT at FROM connections WHERE who=? AND client=?", (row["who"], client)).fetchone()
            db.execute(
                "INSERT INTO rotations(who,client,aud,conn_at,rotated_at,refresh_digest) VALUES(?,?,?,?,?,?)"
                " ON CONFLICT(who) DO UPDATE SET client=excluded.client, aud=excluded.aud, conn_at=excluded.conn_at,"
                " rotated_at=excluded.rotated_at, refresh_digest=excluded.refresh_digest",
                (row["who"], client, row["aud"], conn["at"], now, digest(new_refresh)),
            )
            return access, new_refresh
        return self._run(work)

    def confirm_use(self, token, aud):
        """A call came with this access token. If the latest rotation of a live connection gave it, the app has that answer."""
        key = digest(token)
        with closing(self._connect()) as db:
            if not db.execute("SELECT 1 FROM receipts WHERE access_digest=? AND seen IS NULL", (key,)).fetchone():
                return  # most calls: nothing to write, so no write lock
            db.execute(
                "UPDATE receipts SET seen=?1 WHERE access_digest=?2 AND seen IS NULL AND EXISTS(SELECT 1 FROM tokens t"
                " JOIN connections c ON c.who=t.who AND c.client=t.client JOIN generations g ON g.who=c.who"
                " WHERE t.digest=?2 AND t.kind='access' AND t.aud=?3 AND t.until>?1 AND c.who=receipts.who AND g.generation=receipts.generation)",
                (int(self.clock()), key, aud))

    def rotation_ready(self, who, client, aud, db=None, now=None):
        """Whether the app has shown that it holds what the latest rotation of the current `client` connection gave: that rotation followed
        another, its refresh token is live and unused, and a call came with its access token, which has not expired yet."""
        query = (
            "SELECT 1 FROM connections c"
            " JOIN rotations r ON r.who=c.who AND r.client=c.client AND r.conn_at=c.at"
            " JOIN tokens t ON t.digest=r.refresh_digest AND t.kind='refresh'"
            " AND t.who=c.who AND t.client=c.client AND t.aud=r.aud AND t.until>? AND t.used IS NULL"
            " JOIN generations g ON g.who=c.who"
            " JOIN receipts p ON p.who=c.who AND p.generation=g.generation AND p.refresh_digest=r.refresh_digest AND p.chained AND p.seen IS NOT NULL"
            " JOIN tokens a ON a.digest=p.access_digest AND a.kind='access' AND a.who=c.who AND a.client=c.client AND a.aud=r.aud AND a.until>?"
            " WHERE c.who=? AND c.client=? AND r.aud=?"
        )
        if db is not None:
            return db.execute(query, (now, now, who, client, aud)).fetchone() is not None
        with closing(self._connect()) as conn:
            now = int(self.clock())
            return conn.execute(query, (now, now, who, client, aud)).fetchone() is not None

    def guard_drop(self, who, expected, action):
        """Hold the write lock while re-verifying `expected()` and the live rotated connection before running `action()`."""
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                client, aud = expected()
                if not self.rotation_ready(who, client, aud, db, int(self.clock())):
                    raise Denied("this assistant does not have a live rotated Mobile OAuth connection that has shown it got its latest tokens"
                                 " (two refreshes, then a call with the newest access token within its hour)")
                return action()
            finally:
                if db.in_transaction:
                    db.execute("ROLLBACK")

    def give_up(self, token, client):
        """The app signs itself out: all its tokens end, while the assistant stays registered with its records."""
        def work(db, now):
            if db.execute("SELECT 1 FROM tokens WHERE digest=? AND client=?", (digest(token), client)).fetchone():
                db.execute("DELETE FROM tokens WHERE client=?", (client,))
                db.execute("DELETE FROM rotations WHERE client=?", (client,))
        self._run(work)
