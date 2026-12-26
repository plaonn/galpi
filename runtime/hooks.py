"""How an assistant learns that something is waiting, without reading its inbox all day.

Two ways, and neither carries any content; the assistant then reads its inbox.
- MCP Events: the assistant subscribes to `inbox.changed` and gets a signed webhook.
- A link (for clients limited to GET): it answers a number that moves when something new comes.

What to tell is derived from the tasks themselves, so the rules in store.py know nothing about this.
"""

import base64
from concurrent.futures import Future, wait
from contextlib import closing, suppress
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import ipaddress
import json
import secrets
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

import chat
import latency
import recovery

EVENT = "inbox.changed"
DAY = 86400
LIFE, SHORTEST, KEEP = 365 * DAY, 3600, 30 * DAY  # the longest life with an end, and how long an expired one can still be resumed
NEVER = 1 << 40  # granted only when asked for; such a subscription ends by unsubscribing, a 410 or a revoked assistant
RETRY = (30, 120, 600, 1800, 3600, 7200)
POST_LIMIT = 10  # seconds for a whole request, name lookup included
STRAYS = 8  # given up on and still running, at most; only a name lookup stays long
MOST = 20  # subscriptions per assistant
TICK = 60
WRAP = 1000  # the number starts over here; only a difference from the last one means anything
UNREACHABLE = (OSError, http.client.HTTPException, UnicodeError)
HANDED = "('요청','끝냄','다시 맡김','승계')"

SCHEMA = """
CREATE TABLE IF NOT EXISTS subs(
 id TEXT PRIMARY KEY, who TEXT NOT NULL, url TEXT NOT NULL, secret TEXT NOT NULL, old_secret TEXT, old_until INTEGER,
 created INTEGER NOT NULL, expires INTEGER NOT NULL, verified INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(
 id TEXT PRIMARY KEY, sub TEXT NOT NULL REFERENCES subs(id) ON DELETE CASCADE, ref INTEGER NOT NULL, turn INTEGER NOT NULL,
 reason TEXT NOT NULL, at INTEGER NOT NULL, tries INTEGER NOT NULL DEFAULT 0, due INTEGER, UNIQUE(sub, ref, turn, reason));
CREATE TABLE IF NOT EXISTS links(who TEXT PRIMARY KEY, key TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS counted(
 who TEXT NOT NULL, ref INTEGER NOT NULL, turn INTEGER NOT NULL, reason TEXT NOT NULL, PRIMARY KEY(who, ref, turn, reason));
CREATE TABLE IF NOT EXISTS seen(who TEXT PRIMARY KEY, event INTEGER NOT NULL);
""" + recovery.SCHEMA

LIST = {"events": [{
    "name": EVENT,
    "description": "나에게 새 차례나 사용자의 메시지가 왔거나, 내가 맡긴 일이 끝났거나, 맡은 일의 확인 시각이 됐습니다. 이벤트에는 내용이 없으니 inbox를 읽으세요.",
    "delivery": ["webhook"],
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "payloadSchema": {
        "type": "object",
        "properties": {"reason": {"type": "string", "enum": ["assigned", "finished", "message", "due"]}, "ref": {"type": "string", "description": "T-번호, 사용자의 메시지면 대화 H-번호"}},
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
    """Too many earlier requests are still held by their name lookups. Nothing was sent."""


class Flight:
    """One request under a single deadline. Whoever waits may give up, and the connection goes with that."""

    def __init__(self, limit):
        self.end, self.over, self.socket, self.lock = time.monotonic() + limit, False, None, threading.Lock()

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


_strays, _strays_lock = set(), threading.Lock()


def post(url, body, headers):
    """`_https` within POST_LIMIT seconds.

    A socket timeout only bounds each read, so the request runs on a daemon thread and the caller stops waiting at the deadline.
    A name lookup cannot be interrupted: its thread is left behind, and sends nothing afterwards."""
    target(url)
    with _strays_lock:
        _strays.difference_update([t for t in _strays if not t.is_alive()])
        if len(_strays) >= STRAYS:
            raise Crowded()
    flight, answer = Flight(POST_LIMIT), Future()

    def run():
        try:
            answer.set_result(_https(url, body, headers, flight))
        except BaseException as e:  # handed to whoever waits
            answer.set_exception(e)
        finally:
            flight.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        if not wait([answer], POST_LIMIT).done:
            raise TimeoutError()
        return answer.result()
    finally:
        if not answer.done():
            flight.drop()
            with _strays_lock:
                _strays.add(thread)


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


class Hooks:
    def __init__(self, store, base, post=post):
        self.store, self.base, self.post, self.bell = store, base, post, threading.Event()
        with closing(store._connect()) as db:
            chat.prepare(db)
            db.executescript(SCHEMA)
            recovery.ensure_schema(db)

    def _do(self, sql, *args):
        with closing(self.store._connect()) as db:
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

    def _news(self, who, since=0, after=0, db=None):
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
        if db is not None:
            return db.execute(sql, args).fetchall()
        return self._do(sql, *args)

    def _ref(self, e):
        return f"T-{e['ref']}" if e["reason"] != "message" else f"H-{self._do('SELECT chat FROM messages WHERE id=?', e['ref'])[0]['chat']}"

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
        with closing(self.store._connect()) as db:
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
        with closing(self.store._connect()) as db:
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
        self._do("INSERT INTO subs(id,who,url,secret,created,expires,verified) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
                 " old_secret=CASE WHEN secret<>excluded.secret THEN secret ELSE old_secret END,"
                 " old_until=CASE WHEN secret<>excluded.secret THEN ? ELSE old_until END,"
                 " secret=excluded.secret, expires=excluded.expires, verified=excluded.verified",
                 ident, who, url, secret, now, expires, verified, now + DAY)
        self._do("DELETE FROM recovery_subs WHERE id=?", ident)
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

    def deliver(self):
        if self._quarantined():
            return
        self._settle_pre_restore_runs()
        now, members = self._now(), self.store.members()
        live = [s for s in self._do("SELECT * FROM subs WHERE expires>? AND id NOT IN (SELECT id FROM recovery_subs)", now) if s["who"] in members]
        for s in live:
            for n in self._news(s["who"], since=s["created"]):
                if self._do("SELECT 1 FROM recovery_old WHERE who=? AND ref=? AND turn=? AND reason=?", s["who"], n["id"], n["turn"], n["reason"]):
                    continue
                self._do("INSERT OR IGNORE INTO outbox(id,sub,ref,turn,reason,at,due) VALUES(?,?,?,?,?,?,?)",
                         "evt_" + secrets.token_hex(12), s["id"], n["id"], n["turn"], n["reason"], n["at"], now)
        for s in live:
            current = {(n["id"], n["turn"], n["reason"]) for n in self._news(s["who"])}
            for e in self._do("SELECT * FROM outbox WHERE sub=? AND due<=? ORDER BY at", s["id"], now):
                if self._do("SELECT 1 FROM recovery_old WHERE who=? AND ref=? AND turn=? AND reason=?", s["who"], e["ref"], e["turn"], e["reason"]):
                    self._do("UPDATE outbox SET due=NULL WHERE id=?", e["id"])
                    continue
                if (e["ref"], e["turn"], e["reason"]) not in current:  # taken meanwhile: nothing to wake anyone for
                    self._do("UPDATE outbox SET due=NULL WHERE id=?", e["id"])
                    continue
                keys = [signing_key(k) for k in [s["secret"]] + ([s["old_secret"]] if (s["old_until"] or 0) > now else [])]
                message = {"eventId": e["id"], "name": EVENT, "timestamp": iso(e["at"]), "data": {"reason": e["reason"], "ref": self._ref(e)}, "cursor": None}
                try:
                    status = self.post(s["url"], *signed(e["id"], message, keys, s["id"], now))[0]
                except UNREACHABLE:
                    status = 0
                print(f"event status={status} try={e['tries'] + 1}", flush=True)
                if status == 410:  # the receiver is gone for good
                    self._do("DELETE FROM subs WHERE id=?", s["id"])
                    break
                over = 200 <= status < 300 or status == 413 or e["tries"] >= len(RETRY)
                self._do("UPDATE outbox SET tries=tries+1, due=? WHERE id=?", None if over else now + RETRY[e["tries"]], e["id"])
        self._recovery_notices(live, now)

    def _recovery_notices(self, live, now):
        if not self._do("SELECT 1 FROM recovery_state WHERE id=1 AND confirmed=1"):
            return
        for notice in self._do("SELECT who FROM recovery_notice WHERE status='pending' OR status='retry' AND due<=? ORDER BY who", now):
            who = notice["who"]
            subscriptions = sorted((s for s in live if s["who"] == who), key=lambda s: s["id"])
            claimed = None
            with closing(self.store._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    row = db.execute("SELECT * FROM recovery_notice WHERE who=?", (who,)).fetchone()
                    if not row or not (row["status"] == "pending" or row["status"] == "retry" and row["due"] <= now):
                        db.execute("ROLLBACK")
                        continue
                    seen_row = db.execute("SELECT COALESCE(event,0) event FROM seen WHERE who=?", (who,)).fetchone()
                    seen_event = seen_row["event"] if seen_row else 0
                    item = self._meaningful_restored_work(db, who, now, seen_event)
                    if not item:
                        db.execute("UPDATE recovery_notice SET status='skipped', decided_at=? WHERE who=?", (now, who))
                        db.execute("COMMIT")
                        continue
                    if not subscriptions:
                        db.execute("ROLLBACK")
                        continue  # keep pending until a live subscription exists or inbox is read
                    s = subscriptions[0]
                    reason, ref, item_at = item
                    # Refused before and asked again: the same event to the same receiver, which can tell it is the same.
                    same = row["event_id"] and (row["sub"], row["reason"], row["ref"]) == (s["id"], reason, ref)
                    ident = row["event_id"] if same else "evt_" + secrets.token_hex(12)
                    tries = row["tries"]
                    # Commit the claim before the external HTTP call: at-most-once across races and crashes.
                    won = db.execute(
                        "UPDATE recovery_notice SET status='sending', reason=?, ref=?, event_id=?, sub=?, decided_at=?"
                        " WHERE who=? AND status IN ('pending','retry') RETURNING who",
                        (reason, ref, ident, s["id"], now, who),
                    ).fetchone()
                    db.execute("COMMIT")
                    if won:
                        claimed = (s, ident, reason, ref, item_at, tries)
                except BaseException:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
            if not claimed:
                continue
            s, ident, reason, ref, item_at, tries = claimed
            message = {"eventId": ident, "name": EVENT, "timestamp": iso(item_at), "data": {"reason": reason, "ref": ref}, "cursor": None}
            try:
                keys = [signing_key(k) for k in [s["secret"]] + ([s["old_secret"]] if (s["old_until"] or 0) > now else [])]
                status = self.post(s["url"], *signed(ident, message, keys, s["id"], now))[0]
            except (ConnectionRefusedError, socket.gaierror, Crowded):
                status = 0  # nobody was there to take it
            except Exception:
                status = None  # it may have arrived: not sent twice
            due = None
            if status is None:
                result = "unknown"
            elif 200 <= status < 300:
                result = "sent"
            elif status == 410:  # that receiver is gone for good; another subscription may still be told
                self._do("DELETE FROM subs WHERE id=?", s["id"])
                result = "pending"
            elif status == 413 or tries >= len(RETRY):
                result = "failed"
            else:  # answered, and not taken
                result, due = "retry", now + RETRY[tries]
            self._do("UPDATE recovery_notice SET status=?, decided_at=?, tries=tries+1, due=? WHERE who=? AND status='sending' AND event_id=?",
                     result, self._now(), due, who, ident)

    def start(self):
        def loop():
            while True:
                self.bell.wait(TICK)
                self.bell.clear()
                try:
                    if self._quarantined():
                        continue
                    self.store.settle()  # a watch that ran out creates its closing task now, not at the next visit
                    self.deliver()
                except Exception as e:
                    print(f"event loop failed: {type(e).__name__}", flush=True)
                    time.sleep(5)
        threading.Thread(target=loop, daemon=True).start()
