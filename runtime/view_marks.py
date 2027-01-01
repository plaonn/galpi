"""Which conversations may look different since a screen last read them, for scheduling background reads. No words are kept and nothing is marked read.

TEMP triggers on this process's kept write connection note, without adding any object to the records file, the keys a row speaks of:
"T-3" a task, "m-7" a message, "D-2", "C-4", "S-9", "H-5" what is in a conversation, "c-5" its own row, "*" anything at all.
Building a conversation's answer remembers which keys it showed. A conversation's signal then changes when one of those keys is noted again,
so asking for the signals reads only in-memory state plus a PRAGMA data_version check, and not any conversation. What cannot be told, or a write
from another connection or process (detected by PRAGMA data_version or file inode), marks every conversation changed. A table is either in KEYS or in APART."""

from contextlib import closing, contextmanager
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import weakref

import latency
import store as records

_OF_TASK = "SELECT 'H-'||chat FROM tasks WHERE id={r}.task"
_OF_MESSAGE = "SELECT 'H-'||chat FROM messages WHERE id={r}.message"


def _keys(*columns):
    """("T-", "task") -> the key of that column; a column alone already is a key."""
    return [f"SELECT '{c[0]}'||{{r}}.{c[1]}" if isinstance(c, tuple) else f"SELECT {{r}}.{c}" for c in columns]


_TASK, _CHAT, _MESSAGE = ("T-", "task"), ("H-", "chat"), ("m-", "message")

KEYS = {
    "chats": _keys(("c-", "id"), ("H-", "id"), ("H-", "parent"), ("m-", "anchor"), ("T-", "task")),
    "messages": _keys(_CHAT, ("m-", "id"), _TASK, ("C-", "contact"), "about") + [
        "SELECT 'T-'||task FROM asked WHERE message={r}.id",
        "SELECT 'T-'||task FROM review_inputs WHERE message={r}.id",
    ],
    "reply_edges": _keys(_MESSAGE, ("m-", "parent")),
    "tasks": _keys(("T-", "id"), ("T-", "parent"), _CHAT),
    "decisions": _keys(("D-", "id"), _TASK) + [_OF_TASK],
    "contacts": _keys(("C-", "id"), "ref") + ["SELECT 'H-'||chat FROM messages WHERE contact={r}.id AND contact IS NOT NULL"],
    "events": [
        "SELECT CASE WHEN {r}.ref GLOB '[THDCS]-*' THEN {r}.ref WHEN {r}.ref GLOB 'message-*' THEN 'm-'||substr({r}.ref,9)"
        " WHEN {r}.ref GLOB '[WM]-*' THEN NULL WHEN {r}.ref='standing' THEN NULL ELSE '*' END",
        "SELECT 'H-'||chat FROM tasks WHERE {r}.ref GLOB 'T-*' AND id=CAST(substr({r}.ref,3) AS INTEGER)",
        "SELECT 'T-'||task FROM review_inputs WHERE {r}.ref GLOB 'message-*' AND message=CAST(substr({r}.ref,9) AS INTEGER)",
        "SELECT 'T-'||task FROM asked WHERE {r}.ref GLOB 'message-*' AND message=CAST(substr({r}.ref,9) AS INTEGER)",
        "SELECT COALESCE(json_extract({r}.data,'$.chat'),CASE WHEN json_extract({r}.data,'$.standing') IS NULL THEN '*' END) WHERE {r}.ref='standing'",
        "SELECT json_extract({r}.data,'$.standing') WHERE {r}.ref='standing'",
    ],
    "asked": _keys(_TASK, _MESSAGE) + [_OF_MESSAGE],
    "reads": _keys(_CHAT),
    "moves": _keys(_CHAT, ("c-", "chat"), ("H-", "was"), ("H-", "parent"), ("m-", "anchor")),
    "task_moves": _keys(_TASK, _CHAT, ("H-", "was")),
    "loose_log": _keys(_MESSAGE) + [_OF_MESSAGE],
    "own_tasks": _keys(_MESSAGE, _TASK),
    "placed": _keys(_TASK, _CHAT, ("H-", "source"), _MESSAGE),
    "files": _keys(_CHAT, _MESSAGE),
    "file_grants": ["SELECT 'H-'||chat FROM files WHERE id={r}.file"],
    "file_removals": ["SELECT 'H-'||chat FROM files WHERE id={r}.file"],  # a deleted file says so until its bytes are gone
    "file_events": ["SELECT 'H-'||chat FROM files WHERE stored={r}.stored"],
    "steps": _keys(_CHAT, _TASK),
    "step_lists": _keys(_CHAT),
    "step_log": _keys(_CHAT),
    "step_homes": _keys(_TASK) + ["SELECT 'H-'||chat FROM steps WHERE id={r}.step"],
    "begun": _keys(_CHAT, ("c-", "chat"), _MESSAGE),
    "projects": _keys(("H-", "parent")) + ["SELECT 'H-'||chat FROM begun WHERE project={r}.id",
                                            "SELECT 'c-'||chat FROM begun WHERE project={r}.id"],
    "kinds": _keys(_TASK),
    "review_rests": _keys(_TASK),
    "review_inputs": _keys(_TASK, _MESSAGE),
    "review_snapshot": _keys(_TASK),
    **{name: ["SELECT '*'"] for name in ("review_epoch", "review_cleanup", "review_batches", "review_retired")},
}

# What no conversation's answer is made from. The list of conversations reads some of these itself.
APART = {"sqlite_sequence", "memos", "watches", "runs", "said", "sibling_order", "pins", "hidden_assistants", "hidden_turns",
         "assistant_order", "file_log", "file_journal", "file_sends", "subs", "outbox", "reminders", "links", "counted", "seen",
         "recovery_state", "recovery_old", "recovery_runs", "recovery_notice", "recovery_subs", "recovery_counts",
         "clients", "connections", "tokens", "generations", "rotations", "consented", "receipts", "reply_sources"}


def _row_cols(sources):
    cols = set()
    for src in sources:
        pos = 0
        while True:
            idx = src.find("{r}.", pos)
            if idx < 0:
                break
            end = idx + 4
            while end < len(src) and (src[end].isalnum() or src[end] == "_"):
                end += 1
            if end > idx + 4:
                cols.add(src[idx + 4:end])
            pos = end
    return cols


def _note_sql(sources, row):
    simple, complex_ = [], []
    for src in sources:
        formatted = src.format(r=row)
        if " FROM " in formatted or " WHERE " in formatted:
            complex_.append(formatted)
        else:
            # Strip leading "SELECT " so simple column expressions call _vm(...) directly without a UNION ALL subquery.
            simple.append(formatted[7:])
    parts = []
    if simple:
        parts.append("SELECT " + ", ".join(f"_vm({expr})" for expr in simple) + ";")
    if complex_:
        parts.append("SELECT _vm(k) FROM (SELECT NULL AS k WHERE 0 UNION ALL " + " UNION ALL ".join(complex_) + ");")
    return " ".join(parts)


def _temp_triggers(table, cols):
    sources = KEYS[table]
    missing = _row_cols(sources) - cols
    if missing:
        for op in ("INSERT", "UPDATE", "DELETE"):
            yield f"view_mark_{table}_{op.lower()}", f"CREATE TEMP TRIGGER view_mark_{table}_{op.lower()} AFTER {op} ON main.{table} BEGIN SELECT _vm('*'); END"
        return
    if table == "files" and "source" in cols:
        # Hidden assistant drafts never appear on user screens until attached; ignore them in view_marks.
        visible = {
            "INSERT": "NEW.source='user' OR NEW.state IN ('attached','deleted')",
            "UPDATE": "OLD.source='user' OR NEW.source='user' OR OLD.state IN ('attached','deleted') OR NEW.state IN ('attached','deleted')",
            "DELETE": "OLD.source='user' OR OLD.state IN ('attached','deleted')",
        }
        for op in ("INSERT", "UPDATE", "DELETE"):
            rows = {"INSERT": ("NEW",), "UPDATE": ("OLD", "NEW"), "DELETE": ("OLD",)}[op]
            name = f"view_mark_{table}_{op.lower()}"
            yield name, f"CREATE TEMP TRIGGER {name} AFTER {op} ON main.{table} WHEN {visible[op]} BEGIN " + " ".join(_note_sql(sources, r) for r in rows) + " END"
        return
    for op in ("INSERT", "UPDATE", "DELETE"):
        rows = {"INSERT": ("NEW",), "UPDATE": ("OLD", "NEW"), "DELETE": ("OLD",)}[op]
        when = op
        if table == "chats" and op == "UPDATE" and "read" in cols:  # how far the user read is theirs alone: it does not change the row others show
            others = sorted(c for c in cols if c != "read")
            when = f"UPDATE OF {','.join(others)}"
            yield "view_mark_chats_read", "CREATE TEMP TRIGGER view_mark_chats_read AFTER UPDATE OF read ON main.chats BEGIN " + _note_sql(_keys(("H-", "id")), "NEW") + " END"
        name = f"view_mark_{table}_{op.lower()}"
        yield name, f"CREATE TEMP TRIGGER {name} AFTER {when} ON main.{table} BEGIN " + " ".join(_note_sql(sources, r) for r in rows) + " END"


_NAMED = re.compile(r"[HTDCS]-\d{1,12}")


def shown(value, out):
    """The keys an answer speaks of. More than it depends on only reads a conversation once too often."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if isinstance(key, str) and _NAMED.fullmatch(key):
                shown(key, out)
            if type(inner) is int and key in ("id", "message", "after", "ended_by"):
                out.add(f"m-{inner}")
            else:
                shown(inner, out)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            shown(inner, out)
    elif isinstance(value, str) and _NAMED.fullmatch(value):
        out.add("c-" + value[2:] if value[0] == "H" else records.task_ref(value))
    return out


# The tasks noted keys belong to. A card above can hang on anything left unsettled however far below it. One statement for each kind of key.
_TASKS_OF = {"T-": "SELECT value,value FROM json_each(?)", "D-": "SELECT id,task FROM decisions WHERE id IN (SELECT value FROM json_each(?))",
             "C-": "SELECT id,CAST(substr(ref,3) AS INTEGER) FROM contacts WHERE id IN (SELECT value FROM json_each(?)) AND ref GLOB 'T-*'",
             "H-": "SELECT chat,id FROM tasks WHERE chat IN (SELECT value FROM json_each(?))"}
_ABOVE = ("WITH RECURSIVE up(task,id) AS (SELECT id,parent FROM tasks WHERE id IN (SELECT value FROM json_each(?))"
          " UNION SELECT up.task,t.parent FROM tasks t JOIN up ON t.id=up.id) SELECT task,id FROM up WHERE id IS NOT NULL")


def _above(db, keys):
    """Ancestor tasks of the noted keys, so a parent card hanging on a descendant task invalidates too."""
    kinds, of = {}, set()
    for key in keys:
        if key[:2] in _TASKS_OF and key[2:].isdigit():
            kinds.setdefault(key[:2], set()).add(int(key[2:]))
    for kind, numbers in kinds.items():
        try:
            for _, task in db.execute(_TASKS_OF[kind], (json.dumps(list(numbers)),)).fetchall():
                if task is not None:
                    of.add(task)
        except sqlite3.OperationalError:
            return ["*"]
    if not of:
        return []
    try:
        parents = [f"T-{parent}" for _, parent in db.execute(_ABOVE, (json.dumps(list(of)),)).fetchall()]
    except sqlite3.OperationalError:
        return ["*"]
    return parents


class _Connection(sqlite3.Connection):
    """One that outlives a use. It remembers its cursors, so that none is left in the middle of reading: what an error leaves behind would hold an
    old state of the file, and with it refuse later writes and not see those of others."""

    def __init__(self, *args, **how):
        super().__init__(*args, **how)
        self.cursors = weakref.WeakSet()

    def cursor(self, *args, **how):
        cursor = super().cursor(*args, **how)
        self.cursors.add(cursor)
        return cursor

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, parameters):
        return self.cursor().executemany(sql, parameters)

    def finish(self):
        for cursor in list(self.cursors):
            cursor.close()


class Watcher:
    """One kept write connection per Store, carrying TEMP triggers only. Leaves the records schema untouched."""

    def __init__(self, store):
        self.store = weakref.proxy(store)
        self.lock = threading.Lock()
        self.owner = None
        self.pid = os.getpid()
        self.held = self.file = self.shut = None
        self.dv = self.sv = None
        self.closed = False
        self.left = 0.0  # seconds of records.WRITE_WAIT the writer whose turn it is may still wait
        self.pending = []
        self.listeners = weakref.WeakSet()

    def _fork_check(self):
        pid = os.getpid()
        if self.pid != pid:
            # Never close() a parent-owned SQLite connection in a forked child (POSIX fcntl locks are per-inode/process).
            if self.shut is not None:
                self.shut.detach()
            self.held = self.shut = self.file = self.dv = self.sv = None
            self.owner = None
            self.pending.clear()
            self.pid = pid
            self._reset()

    def _file(self):
        try:
            found = os.stat(self.store.path)
        except OSError:
            return None
        return found.st_dev, found.st_ino

    def _note(self, key):
        if key is not None:
            self.pending.append(records.task_ref(key) if isinstance(key, str) else key)  # an error here would fail the write
        return 0

    def _drop(self):
        shut, self.held, self.shut, self.dv, self.sv = self.shut, None, None, None, None
        if shut:
            shut()

    def _install_temp(self, db):
        for (name,) in db.execute("SELECT name FROM sqlite_temp_master WHERE type='trigger' AND name LIKE 'view\\_mark%' ESCAPE '\\'").fetchall():
            db.execute(f'DROP TRIGGER IF EXISTS temp."{name}"')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in KEYS:
            if table not in tables:
                continue
            cols = {c["name"] for c in db.execute(f"PRAGMA table_info({table})")}
            for _, sql in _temp_triggers(table, cols):
                db.execute(sql)

    def _reset(self):
        for listener in list(self.listeners):
            listener._reset()

    def _mark_all(self):
        for listener in list(self.listeners):
            listener._mark_all()

    def _publish_keys(self, keys):
        if not keys:
            return
        for listener in list(self.listeners):
            listener._apply(keys)

    def _sync(self, db):
        dv = db.execute("PRAGMA data_version").fetchone()[0]
        sv = db.execute("PRAGMA schema_version").fetchone()[0]
        if sv != self.sv:
            self._install_temp(db)
            self.sv = sv
        if dv != self.dv:
            self.dv = dv
            self._mark_all()

    def _open(self):
        self._fork_check()
        file = self._file()
        if self.held and self.file != file:
            self._drop()
            self._reset()
        if file is None:
            return None
        if not self.held:
            db = self.store._connect(check_same_thread=False, factory=_Connection)
            db.create_function("_vm", 1, self._note, deterministic=False)
            self.held, self.file, self.shut = db, file, weakref.finalize(self, db.close)
            self.shut.atexit = False
            try:
                self.sv = db.execute("PRAGMA schema_version").fetchone()[0]
                self.dv = db.execute("PRAGMA data_version").fetchone()[0]
                self._install_temp(db)
            except BaseException:
                self._drop()
                raise
            return self.held
        self._sync(self.held)
        return self.held

    def begin_tx(self):
        self.pending.clear()

    def discard(self):
        self.pending.clear()

    def committed(self, db):
        """What was written is in the file whatever happens here: where it cannot be noted exactly, everything is taken as changed."""
        keys = list(dict.fromkeys(self.pending))
        self.pending.clear()
        if not keys:
            return False
        try:
            if "*" not in keys:
                keys.extend(_above(db, keys))
            self._publish_keys(keys)
        except Exception:
            print("view marks: a write could not be noted, every conversation is marked", flush=True)
            self._mark_all()
        return True

    @contextmanager
    def _turn(self):
        """The turn to write here. Waiting for it and then for the file takes records.WRITE_WAIT together, and is counted as waiting for the lock."""
        began, wait = time.monotonic(), records.WRITE_WAIT
        with latency.stage("db_lock", counts=False):
            if not self.lock.acquire(timeout=wait):
                raise sqlite3.OperationalError("database is locked")
        self.owner, self.left = threading.get_ident(), max(0.0, wait - (time.monotonic() - began))
        try:
            yield
        finally:
            self.owner = None
            self.lock.release()

    def _patience(self, db, seconds):
        db.execute(f"PRAGMA busy_timeout={int(seconds * 1000)}")

    def begin(self, db):
        """BEGIN IMMEDIATE with what is left of the wait."""
        self._patience(db, self.left)
        began = time.monotonic()
        try:
            db.execute("BEGIN IMMEDIATE")
        finally:
            self.left = max(0.0, self.left - (time.monotonic() - began))

    def _after(self, db):
        """The kept connection is made as it was before this use."""
        try:
            db.finish()
            if db.in_transaction:
                db.execute("ROLLBACK")
                self.pending.clear()
            self._patience(db, records.WRITE_WAIT)
            self.committed(db)  # what was written apart without a transaction of its own
            self._sync(db)
        except Exception:
            self._drop()
            self._mark_all()  # what others wrote meanwhile can no longer be told
        finally:
            self.pending.clear()

    @contextmanager
    def write(self):
        if self.owner == threading.get_ident() or "_connect" in self.store.__dict__:
            with latency.stage("db_open"):
                opened = self.store._connect()
            with closing(opened) as db:
                yield db, None
            return
        with self._turn():
            db = None
            if not self.closed and self._file() is not None:
                with latency.stage("db_open"):
                    db = self._open()
            if db is None:
                with latency.stage("db_open"):
                    opened = self.store._connect()
                with closing(opened) as opened:
                    yield opened, None
                return
            self.pending.clear()
            try:
                yield db, self
            finally:
                self.pending.clear()  # _run has published what it committed
                self._after(db)

    @contextmanager
    def apart(self):
        """Borrow the kept writer for writes to APART tables (e.g. hooks) so they do not bump data_version."""
        if self.owner == threading.get_ident() or "_connect" in self.store.__dict__:
            with closing(self.store._connect()) as db:
                yield db
            return
        with self._turn():
            db = self._open() if not self.closed and self._file() is not None else None
            if db is None:
                with closing(self.store._connect()) as opened:
                    yield opened
                return
            self.pending.clear()
            self._patience(db, self.left)
            try:
                yield db
            finally:
                self._after(db)

    def check_external(self):
        """Detect writes from other connections/processes or file replacement without blocking active writes."""
        if not self.lock.acquire(blocking=False):
            return
        try:
            if self.closed:
                return
            self._open()
        except sqlite3.Error:
            self._drop()
            self._mark_all()
        finally:
            self.lock.release()

    def checkpoint(self, wait=0.0):
        """Truncate the WAL on the kept connection itself, so that PRAGMA data_version stays as it was. `wait`: seconds for a write of this server
        and then for whoever still reads. None: there is no kept connection to do it on. False: busy, and left for a later time."""
        until = time.monotonic() + wait
        if not (self.lock.acquire(timeout=wait) if wait else self.lock.acquire(blocking=False)):
            return False
        try:
            self._fork_check()
            if self.closed or not self.held:
                return None
            db = self.held
            self._sync(db)
            self._patience(db, max(0.0, until - time.monotonic()))
            try:
                return not db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            finally:
                db.finish()
                self._patience(db, records.WRITE_WAIT)
        except sqlite3.Error:
            return False
        finally:
            self.lock.release()

    def close(self):
        with self.lock:
            self._fork_check()
            self.closed = True
            self._drop()


class Marks:
    """In memory only. A new start has a new name, so every screen reads again what it held from before."""

    def __init__(self, watcher):
        self.watcher = watcher
        self.lock = threading.Lock()
        self._anew()
        watcher.listeners.add(self)

    def _anew(self):
        self.epoch, self.seq, self.all = secrets.token_hex(6), 0, 0
        self.stamp, self.of, self.holders, self.changed, self.until, self.aged = {}, {}, {}, {}, {}, {}

    def _reset(self):
        with self.lock:
            self._anew()

    def _mark_all(self):
        with self.lock:
            self.seq += 1
            self.all = self.seq

    def _touch(self, chat, n):
        self.changed[chat] = max(self.changed.get(chat, 0), n)

    def _apply(self, keys):
        with self.lock:
            self.seq += 1
            n = self.seq
            for key in keys:
                self.stamp[key] = max(self.stamp.get(key, 0), n)
                if key == "*":
                    self.all = n
                elif key[:2] in ("H-", "c-") and key[2:].isdigit():
                    self._touch(int(key[2:]), n)
                for chat in self.holders.get(key, ()):
                    self._touch(chat, n)

    def upto(self):
        """Capture sequence strictly before a read snapshot begins, and ensure external-change tracking is armed."""
        self.watcher.check_external()
        with self.lock:
            return self.seq

    def watch(self, chat, answer, messages, until, upto):
        """An answer of this conversation was made from the records as they were at `upto`. until: when it turns different though nothing is written."""
        keys = shown(answer, {f"m-{m}" for m in messages})
        with self.lock:
            self.of.setdefault(chat, set()).update(keys)
            for key in keys:
                self.holders.setdefault(key, set()).add(chat)
                if self.stamp.get(key, 0) > upto:  # noted between the reading and now
                    self._touch(chat, self.stamp[key])
            if until is not None:
                self.until[chat] = min(until, self.until.get(chat, until))

    def signals(self, now, chats):
        self.watcher.check_external()
        with self.lock:
            out = {}
            for chat in chats:
                if chat in self.until and now >= self.until[chat]:
                    del self.until[chat]
                    self.aged[chat] = self.aged.get(chat, 0) + 1
                out[chat] = f"{self.epoch}.{max(self.all, self.changed.get(chat, 0))}.{self.aged.get(chat, 0)}"
            return out


def attach(store):
    if store.watcher is None:
        store.watcher = Watcher(store)
    return Marks(store.watcher)
