"""How an assistant learns that something is waiting, without reading its inbox all day.

Two ways, and neither carries any content; the assistant then reads its inbox.
- MCP Events: the assistant subscribes to `inbox.changed` and gets a signed webhook.
- A link (for clients limited to GET): it answers a number that moves when something new comes.

What to tell is derived from the tasks themselves, so the rules in store.py know nothing about this.
"""

import base64
from concurrent.futures import Future, wait
from contextlib import closing, contextmanager, nullcontext, suppress
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import ipaddress
import json
import secrets
import socket
import sqlite3
import ssl
import threading
import time
from urllib.parse import urlsplit

import chat
import latency
import recovery
from store import REPLY_STALL
from branches import Branch

EVENT = "inbox.changed"
DAY = 86400
LIFE, SHORTEST, KEEP = 365 * DAY, 3600, 30 * DAY  # the longest life with an end, and how long an expired one can still be resumed
NEVER = 1 << 40  # granted only when asked for; ends by unsubscribing or revoking the assistant
RETRY = (30, 120, 600, 1800, 3600, 7200)
POST_LIMIT = 10  # seconds for a whole request, name lookup included
FLIGHTS = 32  # request threads running at once, at most; only a name lookup outlives its deadline for long
WORKERS = 3
MOST = 20  # subscriptions per assistant
TICK = 60
STOP_WAIT = 5  # seconds given to the loop to finish what it is at when the server stops
WRAP = 1000  # the number starts over here; only a difference from the last one means anything
UNREACHABLE = (OSError, http.client.HTTPException, UnicodeError)
HANDED = recovery.HANDED

SCHEMA = """
CREATE TABLE IF NOT EXISTS subs(
 id TEXT PRIMARY KEY, who TEXT NOT NULL, url TEXT NOT NULL, secret TEXT NOT NULL, old_secret TEXT, old_until INTEGER,
 created INTEGER NOT NULL, expires INTEGER NOT NULL, verified INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(
 id TEXT PRIMARY KEY, sub TEXT NOT NULL REFERENCES subs(id) ON DELETE CASCADE, ref INTEGER NOT NULL, turn INTEGER NOT NULL,
 reason TEXT NOT NULL, at INTEGER NOT NULL, tries INTEGER NOT NULL DEFAULT 0, due INTEGER, UNIQUE(sub, ref, turn, reason));
CREATE TABLE IF NOT EXISTS reminders(
 id TEXT PRIMARY KEY, sub TEXT NOT NULL REFERENCES subs(id) ON DELETE CASCADE, ref TEXT NOT NULL,
 reason TEXT NOT NULL, at INTEGER NOT NULL, tries INTEGER NOT NULL DEFAULT 0, due INTEGER, ended INTEGER);
CREATE TABLE IF NOT EXISTS links(who TEXT PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS counted(
 who TEXT NOT NULL, ref INTEGER NOT NULL, turn INTEGER NOT NULL, reason TEXT NOT NULL, PRIMARY KEY(who, ref, turn, reason));
CREATE TABLE IF NOT EXISTS seen(who TEXT PRIMARY KEY, event INTEGER NOT NULL);
""" + recovery.SCHEMA

LIST = {"events": [{
    "name": EVENT,
    "description": "나에게 새 차례나 사용자의 메시지가 왔거나, 내가 맡긴 일이 끝났거나, 맡은 일의 확인 시각이 됐거나, 갈래에 아무도 이어받지 않은 걸음이 남았습니다. 이벤트에는 내용이 없으니 inbox를 읽으세요.",
    "delivery": ["webhook"],
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "payloadSchema": {
        "type": "object",
        "properties": {"reason": {"type": "string", "enum": ["assigned", "finished", "message", "due"]},
                       "ref": {"type": "string", "description": "T-번호, 사용자의 메시지면 대화 H-번호. due에 H-번호면 그 갈래의 남은 걸음을 맡은 작업이 없음"}},
        "required": ["reason", "ref"], "additionalProperties": False},
}]}


class Failed(Exception):
    def __init__(self, code, message, **data):
        super().__init__(message)
        self.error = {"code": code, "message": message} | ({"data": data} if data else {})


def public(address):
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    inside = ip.version == 6 and any(ip in ipaddress.ip_network(n) for n in ("64:ff9b::/96", "2002::/16"))  # wrap an IPv4 address
    return ip.is_global and not ip.is_multicast and not inside


def target(url):
    try:
        parts = urlsplit(url)
        good = parts.scheme == "https" and parts.hostname and parts.port in (None, 443) and "@" not in parts.netloc and not parts.fragment
    except (ValueError, TypeError, AttributeError):
        good = False
    if not good or len(url) > 2048 or not url.isascii() or any(c <= " " for c in url):
        raise Failed(-32015, "callback must be an https URL", reason="invalid_url")
    return parts


class Crowded(TimeoutError):
    """No thread for a request, or an earlier one to its host is still stuck. Raised before anything is recorded or sent."""


class Flight:
    """One request under a single deadline. Whoever waits may give up, and the connection goes with that."""

    def __init__(self, host):
        self.host, self.end, self.over, self.socket, self.lock = host, 0, False, None, threading.Lock()  # `end` is set when sending starts
        self.answer = Future()

    def left(self):
        left = self.end - time.monotonic()
        if self.over or left <= 0:
            raise TimeoutError()
        return left

    def hold(self, raw):
        with self.lock:
            self.left()
            self.socket = raw.dup()  # TLS takes `raw` over; this handle still reaches the connection

    def drop(self):
        with self.lock:
            self.over = True
            if self.socket:
                with suppress(OSError):
                    self.socket.shutdown(socket.SHUT_RDWR)

    def close(self):
        with self.lock:
            if self.socket:
                self.socket.close()
                self.socket = None


class Pinned(http.client.HTTPSConnection):
    """Connects to the very address that was checked, so a name cannot point elsewhere afterwards."""

    def __init__(self, host, flight, **more):
        super().__init__(host, 443, **more)
        self.flight = flight

    def connect(self):
        found = [a[4][0] for a in socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)]
        if not found or not all(map(public, found)):
            raise PermissionError("callback address is not public")
        for last, address in enumerate(found, 1):
            try:
                share = self.flight.left() / (len(found) + 1 - last)  # a dead first address leaves time for the next
                raw = socket.create_connection((address, self.port), share)  # and nothing starts once given up
                break
            except OSError:
                if last == len(found):
                    raise
        self.sock = raw  # closed with the connection, whatever happens next
        self.flight.hold(raw)
        raw.settimeout(self.flight.left())  # the share was for connecting only
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _https(url, body, headers, flight):
    """(status, first bytes of the answer). Never follows a redirect or uses a proxy."""
    parts = target(url)
    with closing(Pinned(parts.hostname, flight, context=ssl.create_default_context())) as c:
        c.request("POST", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), body, headers)
        with c.getresponse() as answer:
            return answer.status, answer.read(4096) if headers.get("webhook-id", "").startswith("msg_verification_") else b""


_flights, _flights_lock = set(), threading.Lock()  # places taken: reserved, or with a thread that has not ended
_mine = threading.local()  # `held`: what this thread has reserved for its next request


@contextmanager
def reserved(url):
    """A place and a thread for one request to `url`, taken without waiting. Crowded means that neither is to be had.

    The next `post` to `url` from this thread uses them. Leaving without one gives both back, also when interrupted.
    Starting and ending the thread both wait, so this is not entered inside a write transaction."""
    flight, job = Flight(target(url).hostname), Future()

    def run():
        try:
            request = job.result()
            if request:
                flight.answer.set_result(_https(*request, flight))
        except BaseException as e:  # handed to whoever waits
            flight.answer.set_exception(e)
        finally:
            flight.close()
            with _flights_lock:
                _flights.discard(flight)

    thread, outer = threading.Thread(target=run, daemon=True), getattr(_mine, "held", None)
    try:
        with _flights_lock:
            if len(_flights) >= FLIGHTS or any(f.over and f.host == flight.host for f in _flights):
                raise Crowded()
            _flights.add(flight)  # the place is taken before the thread exists, so callers cannot overshoot
        try:
            thread.start()
        except RuntimeError:  # no memory for a thread
            raise Crowded() from None
        _mine.held = url, flight, job
        yield
    finally:
        _mine.held = outer
        if not job.done():  # nothing was handed over: the place goes back here, and a thread that did come up ends at once
            job.set_result(None)
            with _flights_lock:
                _flights.discard(flight)
            if thread.is_alive():
                thread.join()


def post(url, body, headers):
    """`_https` within POST_LIMIT seconds, on what this thread has reserved for `url`, or reserved now.

    A socket timeout only bounds each read, so the request runs on a daemon thread and the caller stops waiting at the deadline.
    A name lookup cannot be interrupted: its thread is left behind, sends nothing afterwards, and until it ends
    holds back further requests to that host only."""
    held = getattr(_mine, "held", None)
    if not held or held[0] != url or held[2].done():
        with reserved(url):
            return post(url, body, headers)
    _, flight, job = held
    flight.end = time.monotonic() + POST_LIMIT
    job.set_result((url, body, headers))
    try:
        if not wait([flight.answer], POST_LIMIT).done:
            raise TimeoutError()
        return flight.answer.result()
    finally:
        if not flight.answer.done():
            flight.drop()


def signing_key(secret):
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True) if secret.startswith("whsec_") else b""
    except (ValueError, AttributeError):
        key = b""
    if not 24 <= len(key) <= 64:
        raise Failed(-32602, "delivery.secret must be whsec_ and 24 to 64 base64 bytes")
    return key


def signed(ident, message, keys, sub, now):
    """Standard Webhooks: the signature covers the id, the time and the exact bytes sent."""
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()
    marks = [base64.b64encode(hmac.digest(k, f"{ident}.{now}.".encode() + body, "sha256")).decode() for k in keys]
    return body, {"Content-Type": "application/json", "webhook-id": ident, "webhook-timestamp": str(now),
                  "webhook-signature": " ".join("v1," + m for m in marks), "X-MCP-Subscription-Id": sub}


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def spread(fn, items):
    """`fn` over `items` on a few daemon threads. Stopping the server does not wait for them: a send is reserved before it goes."""
    todo, lock, out, broken = iter(items), threading.Lock(), [], []

    def work():
        try:
            while True:
                with lock:
                    item = next(todo, None)
                if item is None:
                    return
                out.append(fn(item))
        except BaseException as e:
            broken.append(e)

    workers = []
    for _ in range(min(WORKERS, len(items))):
        worker = threading.Thread(target=work, daemon=True)
        try:
            worker.start()
        except RuntimeError:  # no memory for another: those already running do all of it
            if not workers:
                raise
            break
        workers.append(worker)
    for worker in workers:
        worker.join()
    if broken:
        raise broken[0]
    return out


class Hooks:
    thread, stopping = None, False  # the loop, set going by start and told to end by stop
    upkeep = None  # other housekeeping of the server, run after each round; it must not raise

    def __init__(self, store, base, post=post):
        self.store, self.base, self.post, self.bell = store, base, post, threading.Event()
        self.down = set()  # subscriptions whose receiver failed last time; they go after the others
        with closing(store._connect()) as db:
            chat.prepare(db)
            db.executescript(SCHEMA)
            recovery.ensure_schema(db)
            db.execute("BEGIN IMMEDIATE")
            # `received_at`: when the receiver answered 2xx. NULL is "not known", also on every row from before the column.
            for table, added in (("outbox", (("ended", "INTEGER"), ("reminder", "TEXT"), ("received_at", "INTEGER"))),
                                 ("reminders", (("received_at", "INTEGER"),))):
                columns = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
                for name, kind in added:
                    if name not in columns:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            db.commit()

    def _do(self, sql, *args):
        ctx = closing(self.store._connect()) if sql.lstrip().upper().startswith("SELECT") else self.store._apart()
        with ctx as db:
            return db.execute(sql, args).fetchall()

    def _now(self):
        return int(self.store.clock())

    def _quarantined(self):
        with closing(self.store._connect()) as db:
            return recovery.is_quarantined(db)

    def _settle_pre_restore_runs(self):
        with closing(self.store._connect()) as db:
            if recovery.is_quarantined(db):
                return
            if not db.execute("SELECT 1 FROM recovery_runs LIMIT 1").fetchone():
                return
        self.store.settle()

    def _meaningful_restored_work(self, db, who, now, seen_event):
        """Pick one currently waiting pre-restore item for `who` (checked against current durable DB state)."""
        msg = db.execute(
            "SELECT m.id,m.chat,m.at FROM messages m JOIN chats c ON c.id=m.chat"
            " JOIN recovery_old r ON r.who=c.who AND r.ref=m.id AND r.turn=0 AND r.reason='message'"
            " WHERE c.who=? AND m.sender='user' AND m.handled_at IS NULL ORDER BY m.id LIMIT 1",
            (who,),
        ).fetchone()
        if msg:
            return "message", f"H-{msg['chat']}", msg["at"]
        unacked = db.execute(
            "SELECT t.id,t.handed_at FROM tasks t"
            " JOIN recovery_old r ON r.who=t.holder AND r.ref=t.id AND r.turn=t.turn AND r.reason='assigned'"
            " WHERE t.state='open' AND t.holder=? AND t.acked_at IS NULL ORDER BY t.id LIMIT 1",
            (who,),
        ).fetchone()
        if unacked:
            return "assigned", f"T-{unacked['id']}", unacked["handed_at"]
        due = db.execute(
            "SELECT t.id,t.next_check FROM tasks t"
            " JOIN recovery_old r ON r.who=t.holder AND r.ref=t.id AND r.turn=t.next_check AND r.reason='due'"
            " WHERE t.state='open' AND t.holder=? AND t.acked_at IS NOT NULL AND t.next_check<=? ORDER BY t.id LIMIT 1",
            (who, now),
        ).fetchone()
        if due:
            return "due", f"T-{due['id']}", due["next_check"]
        held = db.execute(
            "SELECT t.id,t.handed_at FROM tasks t"
            " JOIN recovery_old r ON r.who=t.holder AND r.ref=t.id AND r.turn=t.turn AND r.reason='assigned'"
            " WHERE t.state='open' AND t.holder=? ORDER BY t.id LIMIT 1",
            (who,),
        ).fetchone()
        if held:
            return "assigned", f"T-{held['id']}", held["handed_at"]
        last_id = f"(SELECT id FROM events WHERE ref='T-'||t.id AND action IN {HANDED} ORDER BY id DESC LIMIT 1)"
        last_actor = f"(SELECT actor FROM events WHERE ref='T-'||t.id AND action IN {HANDED} ORDER BY id DESC LIMIT 1)"
        done = db.execute(
            "SELECT t.id,t.closed_at FROM tasks t"
            " JOIN recovery_old r ON r.who=t.requester AND r.ref=t.id AND r.turn=t.turn AND r.reason='finished'"
            f" WHERE t.state='closed' AND t.requester=? AND COALESCE({last_actor}, '')<>? AND COALESCE({last_id}, 0)>?"
            " ORDER BY t.id LIMIT 1",
            (who, who, seen_event),
        ).fetchone()
        if done:
            return "finished", f"T-{done['id']}", done["closed_at"]
        return None

    # what is waiting

    def _news(self, who, since=0, after=0, db=None, ref=None):
        """Turns handed to `who` and not taken yet, and requests of theirs that somebody else closed.

        A task left for oneself counts too, unless it was taken at once or came out of a watch one is just handling.
        A promised time that came without a word counts once; putting it off makes a new one, so `turn` holds that time.
        """
        last = f"(SELECT %s FROM events WHERE ref='T-'||t.id AND action IN {HANDED} ORDER BY id DESC LIMIT 1)"
        sql = (
            f"SELECT t.id,t.turn,'assigned' reason,t.handed_at at FROM tasks t WHERE state='open' AND holder=?1 AND acked_at IS NULL"
            f" AND handed_at>=?2 AND ({last % 'actor'}<>?1 OR (t.run IS NULL AND {last % 'action'}='요청'))"
            f" UNION ALL SELECT t.id,t.turn,'finished',t.closed_at FROM tasks t WHERE state='closed' AND requester=?1"
            f" AND closed_at>=?2 AND {last % 'actor'}<>?1 AND {last % 'id'}>?3"
            " UNION ALL SELECT m.id,0,'message',m.at FROM messages m JOIN chats c ON c.id=m.chat"
            " WHERE c.who=?1 AND m.sender='user' AND m.handled_at IS NULL AND m.at>=?2"
            " UNION ALL SELECT t.id,t.next_check,'due',t.next_check FROM tasks t WHERE state='open' AND holder=?1"
            " AND acked_at IS NOT NULL AND next_check<=?4 AND next_check>=?2"
        )
        args = (who, since, after, self._now())
        if ref is not None:
            sql = f"SELECT * FROM ({sql}) WHERE id=?5"
            args += (ref,)
        with closing(self.store._connect()) if db is None else nullcontext(db) as db:
            # Written steps left to nobody. Kept apart from a task's `due`: here `id` is a conversation.
            return db.execute(sql, args).fetchall() + [
                {"id": o["chat"], "turn": o["event"], "reason": "orphan", "at": o["at"]}
                for o in Branch(self.store).orphans(db, who) if since <= o["at"] <= args[3] and ref in (None, o["chat"])]

    def _ref(self, db, e):
        if e["reason"] == "message":
            return f"H-{db.execute('SELECT chat FROM messages WHERE id=?', (e['ref'],)).fetchone()[0]}"
        if e["reason"] == "orphan":
            return f"H-{e['ref']}"
        return f"T-{e['ref']}"

    # the link

    def link(self, who, renew=False):
        if renew:
            self._do("DELETE FROM links WHERE who=?", who)
        self._do("INSERT OR IGNORE INTO links VALUES(?,?)", who, secrets.token_urlsafe(24))
        return f"{self.base}/new/{self._do('SELECT key FROM links WHERE who=?', who)[0]['key']}"

    def forget(self, who):
        """Another app is this assistant now: the earlier app's subscriptions and link end."""
        for table in ("subs", "links"):
            self._do(f"DELETE FROM {table} WHERE who=?", who)

    def read_inbox(self, who):
        quarantined = self._quarantined()
        top = self._do("SELECT COALESCE(MAX(id),0) n FROM events")[0]["n"]  # before reading, so nothing is skipped
        out = self.store.inbox(who)
        if quarantined:
            return out
        now = self._now()
        with self.store._apart() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("INSERT INTO seen VALUES(?,?) ON CONFLICT(who) DO UPDATE SET event=excluded.event", (who, top))
                if db.execute("SELECT 1 FROM recovery_state WHERE id=1 AND confirmed=1").fetchone():
                    db.execute("UPDATE recovery_notice SET status='skipped', decided_at=? WHERE who=? AND status IN ('pending','retry')", (now, who))
                    db.execute("UPDATE recovery_notice SET link_status='skipped', link_at=? WHERE who=? AND link_status='pending'", (now, who))
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        return out

    def number(self, key):
        """Moves once for each new thing and then stays, however long that takes to handle. None for a link that does not exist."""
        self._settle_pre_restore_runs()
        now = self._now()
        members = self.store.members()
        with self.store._apart() as db:
            with latency.stage("db_lock"):
                db.execute("BEGIN IMMEDIATE")
            try:
                found = db.execute("SELECT l.who, COALESCE(s.event,0) event FROM links l LEFT JOIN seen s ON s.who=l.who WHERE key=?", (key,)).fetchone()
                if not found or found["who"] not in members:
                    db.execute("ROLLBACK")
                    return None
                who = found["who"]
                if recovery.is_quarantined(db):
                    # Quarantined: zero writes and zero sequence increases.
                    count = db.execute("SELECT COUNT(*) n FROM counted WHERE who=?", (who,)).fetchone()["n"]
                    shown = recovery.link_number(db, who, count, WRAP)
                    db.execute("ROLLBACK")
                    return shown
                for n in self._news(who, after=found["event"], db=db):
                    if db.execute(
                        "SELECT 1 FROM recovery_old WHERE who=? AND ref=? AND turn=? AND reason=?",
                        (who, n["id"], n["turn"], n["reason"]),
                    ).fetchone():
                        continue
                    db.execute("INSERT OR IGNORE INTO counted VALUES(?,?,?,?)", (who, n["id"], n["turn"], n["reason"]))
                state = db.execute("SELECT epoch,confirmed FROM recovery_state WHERE id=1").fetchone()
                if state and state["confirmed"] == 1:
                    notice = db.execute("SELECT link_status FROM recovery_notice WHERE who=?", (who,)).fetchone()
                    if notice and notice["link_status"] == "pending":
                        item = self._meaningful_restored_work(db, who, now, found["event"])
                        if item:
                            db.execute(
                                "UPDATE recovery_notice SET link_status='counted', link_at=? WHERE who=? AND link_status='pending'",
                                (now, who),
                            )
                            db.execute("INSERT OR IGNORE INTO counted VALUES(?,0,?,'recovery')", (who, state["epoch"]))
                        else:
                            db.execute(
                                "UPDATE recovery_notice SET link_status='skipped', link_at=? WHERE who=? AND link_status='pending'",
                                (now, who),
                            )
                count = db.execute("SELECT COUNT(*) n FROM counted WHERE who=?", (who,)).fetchone()["n"]
                shown = recovery.link_number(db, who, count, WRAP)
                db.execute("COMMIT")
                return shown
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    # MCP Events

    def answer(self, who, message):
        out = {"jsonrpc": "2.0", "id": message["id"]}
        try:
            params = message.get("params") or {}
            if message["method"] == "events/list":
                return out | {"result": LIST}
            if message["method"] not in ("events/subscribe", "events/unsubscribe"):
                raise Failed(-32601, "method not found")
            delivery = params.get("delivery") if isinstance(params, dict) else None
            if not isinstance(delivery, dict) or params.get("name") != EVENT or params.get("arguments") or delivery.get("mode", "webhook") != "webhook":
                raise Failed(-32602, f"only {EVENT} without arguments, by webhook")
            url = delivery.get("url")
            target(url)
            ident = "sub_" + hashlib.sha256(json.dumps([who, url, EVENT, {}]).encode()).hexdigest()[:32]
            if message["method"] == "events/unsubscribe":
                self._do("DELETE FROM subs WHERE id=?", ident)
                return out | {"result": {}}
            return out | {"result": self._subscribe(who, ident, url, delivery.get("secret"), params.get("ttlMs", delivery.get("ttlMs", LIFE * 1000)))}
        except Failed as e:
            return out | {"error": e.error}

    def _subscribe(self, who, ident, url, secret, ttl):
        key, now = signing_key(secret), self._now()
        life = LIFE if not isinstance(ttl, (int, float)) or isinstance(ttl, bool) else int(max(SHORTEST, min(LIFE, ttl / 1000)))
        expires = NEVER if ttl is None else now + life
        self._do("DELETE FROM subs WHERE expires<?", now - KEEP)
        old = self._do("SELECT * FROM subs WHERE id=?", ident)
        if not old and self._do("SELECT COUNT(*) n FROM subs WHERE who=?", who)[0]["n"] >= MOST:
            raise Failed(-32602, "too many subscriptions")
        held = self._do("SELECT 1 FROM recovery_subs WHERE id=?", ident)  # from a restored copy: who answers there now is asked again
        verified = old[0]["verified"] if old and not held else 0
        if verified < now - DAY:
            self._verify(url, key, ident, now)
            verified = now
        # a resumed subscription keeps its start, so what happened while it was expired is still told
        with self._write() as db:
            db.execute("INSERT INTO subs(id,who,url,secret,created,expires,verified) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
                       " old_secret=CASE WHEN secret<>excluded.secret THEN secret ELSE old_secret END,"
                       " old_until=CASE WHEN secret<>excluded.secret THEN ? ELSE old_until END,"
                       " secret=excluded.secret, expires=excluded.expires, verified=excluded.verified",
                       (ident, who, url, secret, now, expires, verified, now + DAY))
            db.execute("DELETE FROM recovery_subs WHERE id=?", (ident,))
        self.bell.set()
        print(f"event subscribed life={'none' if ttl is None else life}", flush=True)
        return {"id": ident, "refreshBefore": None if ttl is None else iso(expires), "cursor": None, "truncated": False}

    def _verify(self, url, key, ident, now):
        challenge = secrets.token_urlsafe(32)
        try:
            status, body = self.post(url, *signed("msg_verification_" + secrets.token_hex(8), {"type": "verification", "challenge": challenge}, [key], ident, now))
        except PermissionError:
            raise Failed(-32015, "callback address is not public", reason="address_not_allowed")
        except TimeoutError:
            raise Failed(-32015, "callback did not answer", reason="timeout")
        except UNREACHABLE:
            raise Failed(-32015, "callback could not be reached", reason="unreachable")
        try:
            echoed = json.loads(body)["challenge"].encode()
        except (ValueError, KeyError, TypeError, AttributeError):
            echoed = b""
        if not 200 <= status < 300 or not hmac.compare_digest(echoed, challenge.encode()):
            raise Failed(-32015, "callback did not echo the challenge", reason="challenge_failed")

    # sending

    @contextmanager
    def _write(self):
        # Closing an uncommitted connection rolls back, including on interruption.
        with self.store._apart() as db:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()

    def _live(self, db, sub):
        s = db.execute("SELECT * FROM subs WHERE id=? AND expires>? AND id NOT IN (SELECT id FROM recovery_subs)",
                       (sub, self._now())).fetchone()
        if s and s["who"] in self.store.members() and not recovery.is_quarantined(db):
            return s

    def _waiting(self, db, s, ref=None):
        """Start with current work. Point lookups use the existing outbox unique key, never its history."""
        seen = db.execute("SELECT event FROM seen WHERE who=?", (s["who"],)).fetchone()
        for n in self._news(s["who"], since=s["created"], after=seen[0] if seen else 0, db=db, ref=ref):
            key = n["id"], n["turn"], n["reason"]
            if not db.execute("SELECT 1 FROM recovery_old WHERE who=? AND ref=? AND turn=? AND reason=?",
                              (s["who"], *key)).fetchone():
                yield key, n["at"]

    def _entries(self, db, s):
        for key, at in self._waiting(db, s):
            e = db.execute("SELECT * FROM outbox WHERE sub=? AND ref=? AND turn=? AND reason=?",
                           (s["id"], *key)).fetchone()
            yield key, at, e

    def _plan(self, sub):
        """What is due for a subscription. Only a new original or a newly seen end takes the write lock."""
        with closing(self.store._connect()) as db:
            jobs, unrecorded = self._scan(db, sub)
        if unrecorded:
            with self._write() as db:
                jobs, _ = self._scan(db, sub, record=True)
        return jobs

    def _scan(self, db, sub, record=False):
        """(jobs, whether something is still to be written). Old binaries leave no end time, so their hour starts when first seen."""
        s = self._live(db, sub)
        if not s:
            return [], False
        now, jobs, groups, unrecorded = self._now(), [], set(), False
        for key, at, e in self._entries(db, s):
            if e is None:
                if not record:
                    unrecorded = True
                    continue
                e = db.execute("INSERT INTO outbox(id,sub,ref,turn,reason,at,due) VALUES(?,?,?,?,?,?,?) RETURNING *",
                               ("evt_" + secrets.token_hex(12), sub, *key, at, now)).fetchone()
            if e["due"] is not None:
                if e["due"] <= now:
                    jobs.append(("outbox", e))
            elif e["reminder"] is not None:
                groups.add(e["reminder"])
            elif e["ended"] is None:
                if record:
                    db.execute("UPDATE outbox SET ended=? WHERE id=?", (now, e["id"]))
                else:
                    unrecorded = True
            elif e["ended"] <= now - REPLY_STALL:
                groups.add(None)  # one new group, selected again inside the claim
        for ident in groups:
            if ident is None:
                jobs.append(("reminders", None))
            else:
                row = db.execute("SELECT * FROM reminders WHERE id=? AND sub=? AND due<=?", (ident, sub, now)).fetchone()
                if row:
                    jobs.append(("reminders", row))
        return sorted(jobs, key=lambda job: job[1]["at"] if job[1] else now), unrecorded

    def _group(self, db, s, now):
        members = [e for _, _, e in self._entries(db, s)
                   if e and e["due"] is None and e["reminder"] is None and e["ended"] is not None
                   and e["ended"] <= now - REPLY_STALL]
        if not members:
            return
        first = min(members, key=lambda e: (e["at"], e["ref"], e["turn"], e["reason"]))
        ident = "evt_" + secrets.token_hex(12)
        db.executemany("UPDATE outbox SET reminder=? WHERE id=?", [(ident, e["id"]) for e in members])
        # Freeze the public pointer, even if a different member keeps this retry alive.
        return db.execute("INSERT INTO reminders(id,sub,ref,reason,at,due) VALUES(?,?,?,?,?,?) RETURNING *",
                          (ident, s["id"], self._ref(db, first), first["reason"], now, now)).fetchone()

    def _outstanding(self, db, s, table, e):
        """Is what this row would tell of still waiting?"""
        if table == "reminders":
            return any(row and row["reminder"] == e["id"] for _, _, row in self._entries(db, s))
        return any(key == (e["ref"], e["turn"], e["reason"]) for key, _ in self._waiting(db, s, e["ref"]))

    def _claim(self, sub, url, table, e):
        """Reserve an attempt, if what was planned still holds. The request place was taken for `url`."""
        with self._write() as db:
            s = self._live(db, sub)
            if not s or s["url"] != url:
                return
            if e is None:
                e = self._group(db, s, self._now())
                if not e:
                    return
            elif not self._outstanding(db, s, table, e):
                return
            ref = e["ref"] if table == "reminders" else self._ref(db, e)
            now, tries = self._now(), e["tries"]
            # The last reservation is already terminal if the process dies or the result cannot be written.
            due = now + RETRY[tries] if tries < len(RETRY) else None
            won = db.execute(f"UPDATE {table} SET tries=tries+1,due=?,ended=? WHERE id=? AND tries=? AND due=?",
                             (due, now if due is None else None, e["id"], tries, e["due"]))
            if won.rowcount == 1:
                return s, e, ref, due

    def _keys(self, s, now):
        keys = [signing_key(s["secret"])]
        if (s["old_until"] or 0) > now:
            keys.append(signing_key(s["old_secret"]))
        return keys

    def _send(self, s, ident, reason, ref, at):
        message = {"eventId": ident, "name": EVENT, "timestamp": iso(at),
                   "data": {"reason": "due" if reason == "orphan" else reason, "ref": ref}, "cursor": None}
        now = self._now()
        return self.post(s["url"], *signed(ident, message, self._keys(s, now), s["id"], now))[0]

    def _finish(self, table, e, due, received=False):
        """A row that will not be tried again. Only a 2xx answer leaves its time in `received_at`; a refusal or a last failed try leaves none."""
        with self._write() as db:
            if not recovery.is_quarantined(db):
                now = self._now()
                db.execute(f"UPDATE {table} SET due=NULL,ended=?,received_at=? WHERE id=? AND tries=? AND due IS ?",
                           (now, now if received else None, e["id"], e["tries"] + 1, due))

    def _deliver_one(self, sub):
        jobs = self._plan(sub)
        known = jobs and self._do("SELECT url FROM subs WHERE id=?", sub)
        if not known:
            return
        url, start = known[0]["url"], time.monotonic()
        for table, candidate in jobs:
            if time.monotonic() - start >= POST_LIMIT:
                break  # yield the worker even if a slow peer keeps answering successfully
            with reserved(url):  # taken before any write lock, and given back however this ends
                claim = self._claim(sub, url, table, candidate)
                if not claim:
                    continue
                s, e, ref, due = claim
                if table == "reminders":
                    # A reply or revocation may have committed while the group was being reserved.
                    with closing(self.store._connect()) as db:
                        s = self._live(db, sub)
                        if not s or not self._outstanding(db, s, table, e):
                            continue
                try:
                    status = self._send(s, e["id"], e["reason"], ref, e["at"])
                except UNREACHABLE:
                    status = 0
                print(f"event status={status} try={e['tries'] + 1}", flush=True)
                down = status in (0, 429) or 500 <= status < 600
                (self.down.add if down else self.down.discard)(sub)
                if 200 <= status < 300 or status in (410, 413) or due is None:
                    self._finish(table, e, due, received=200 <= status < 300)
                if down:
                    break

    def deliver(self):
        if self._quarantined():
            return
        self._settle_pre_restore_runs()
        live = self._do("SELECT id FROM subs WHERE expires>? AND id NOT IN (SELECT id FROM recovery_subs)", self._now())
        errors = []

        def isolated(fn, arg):
            try:
                return fn(arg)
            except Crowded:  # nothing was recorded or sent: it waits as it was
                print("event held back", flush=True)
            except sqlite3.Error as exc:
                errors.append(exc)
            except Exception as exc:
                print(f"event subscription failed: {type(exc).__name__}", flush=True)

        notices = self._do("SELECT who FROM recovery_notice WHERE status='pending' OR status='retry' AND due<=?", self._now())
        failed = set(spread(lambda n: isolated(self._recovery_notice, n["who"]), notices))
        order = sorted((s["id"] for s in live if s["id"] not in failed), key=lambda ident: ident in self.down)
        spread(lambda ident: isolated(self._deliver_one, ident), order)
        if errors:
            raise errors[0]

    def _notice(self, db, who):
        """(row, what it would point at, who refused it for good, who may take it) for a recovery notice that is due."""
        if not db.execute("SELECT 1 FROM recovery_state WHERE id=1 AND confirmed=1").fetchone():
            return
        now = self._now()
        row = db.execute("SELECT * FROM recovery_notice WHERE who=? AND (status='pending' OR status='retry' AND due<=?)",
                         (who, now)).fetchone()
        if not row:
            return
        seen = db.execute("SELECT event FROM seen WHERE who=?", (who,)).fetchone()
        item = self._meaningful_restored_work(db, who, now, seen[0] if seen else 0)
        gone, subs = json.loads(row["gone"]), []
        if who in self.store.members():
            for r in db.execute("SELECT * FROM subs WHERE who=? AND expires>? AND id NOT IN"
                                " (SELECT id FROM recovery_subs) ORDER BY id", (who, now)):
                if r["id"] not in gone:
                    try:
                        self._keys(r, now)  # a malformed key cannot possibly have received a notice
                    except Failed:
                        continue
                    subs.append(r)
        return row, item, gone, subs

    def _recovery_notice(self, who):
        with closing(self.store._connect()) as db:
            found = self._notice(db, who)
        if not found or found[1] and not found[3]:
            return  # waits, without a write lock, until it is read or somebody can take it
        planned = found[3][0] if found[1] else None  # nothing left to point at: it is only marked, and nothing is reserved
        with reserved(planned["url"]) if planned else nullcontext():
            claim = self._claim_notice(who, planned)
            if claim:
                return self._send_notice(who, *claim)

    def _claim_notice(self, who, planned):
        with self._write() as db:
            found = self._notice(db, who)  # decided again now that nobody else can write
            if not found:
                return
            row, item, gone, subs = found
            now = self._now()
            if not item:
                db.execute("UPDATE recovery_notice SET status='skipped',decided_at=? WHERE who=?", (now, who))
                return
            if not subs or not planned or (subs[0]["id"], subs[0]["url"]) != (planned["id"], planned["url"]):
                return  # not whom the place was taken for: the next pass decides again
            s = subs[0]
            reason, ref, at = item
            same = row["event_id"] and (row["sub"], row["reason"], row["ref"]) == (s["id"], reason, ref)
            ident = row["event_id"] if same else "evt_" + secrets.token_hex(12)
            # 'sending' remains terminal after an ambiguous crash, unlike a normal inbox event.
            db.execute("UPDATE recovery_notice SET status='sending',reason=?,ref=?,event_id=?,sub=?,decided_at=? WHERE who=?",
                       (reason, ref, ident, s["id"], now, who))
        return row, gone, s, ident, (reason, ref, at), now

    def _send_notice(self, who, row, gone, s, ident, item, now):
        try:
            status = self._send(s, ident, *item)
        except (ConnectionRefusedError, socket.gaierror):
            status = 0  # nobody was there to take it
        except Exception:
            status = None  # it may have arrived: not sent twice
        due, tries = None, row["tries"] + 1
        if status is None:
            result = "unknown"
        elif 200 <= status < 300:
            result = "sent"
        elif status == 410:  # never again to this subscription; one asked or made later is still told
            gone.append(s["id"])
            result, tries = "pending", 0  # the next one gets every retry; a refuser is never asked again
        elif status == 413 or row["tries"] >= len(RETRY):
            result = "failed"
        else:
            result, due = "retry", now + RETRY[row["tries"]]
        self._do("UPDATE recovery_notice SET status=?,decided_at=?,tries=?,due=?,gone=?"
                 " WHERE who=? AND status='sending' AND event_id=?",
                 result, self._now(), tries, due, json.dumps(gone), who, ident)
        if status in (None, 0, 429) or 500 <= status < 600:
            self.down.add(s["id"])
            return s["id"]

    def start(self):
        def loop():
            while True:
                self.bell.wait(TICK)
                self.bell.clear()
                if self.stopping:
                    return
                try:
                    if self._quarantined():
                        continue
                    self.store.settle()  # a watch that ran out creates its closing task now, not at the next visit
                    self.deliver()
                except Exception as e:
                    print(f"event loop failed: {type(e).__name__}", flush=True)
                    time.sleep(5)
                if self.upkeep:  # not reached while records are quarantined
                    self.upkeep()
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def stop(self):
        """Let the loop finish what it is at, so that it holds no connection when the process goes. A delivery slow to answer is not waited out."""
        self.stopping = True
        self.bell.set()
        if self.thread:
            self.thread.join(STOP_WAIT)
