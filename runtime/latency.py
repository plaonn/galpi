"""Where the time of a request went, kept in a local folder. Off unless GALPI_LATENCY_DIR names one.

What is written is made of numbers, UTC times, a process ID and words fixed in this program. No path, query, header, cookie, name,
body or error text comes near it: a route is one of a closed set, and there is no field a caller's string could go into.

A request slower than a second (not counting the wait it asked for) gets a line. Every request is counted into five-minute windows.
Nothing here may fail a request: what cannot be recorded is dropped, and counted where that is possible."""

import asyncio
from collections import deque
from contextlib import nullcontext
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import sqlite3
import threading
import time

SLOW = 1.0  # seconds of a request's own time from which it gets a line
WINDOW = 300  # seconds counted together, on UTC boundaries
SLOW_PER_WINDOW = 120  # lines of slow requests and stalls in one window; the rest are only counted
PENDING = 256  # lines waiting for the disk
SIZE, FILES = 1_000_000, 4  # latency.jsonl and latency.jsonl.1 to .3
TICK = 0.25  # how often the event loop is asked whether it is late
NAME = "latency.jsonl"
BOUNDS = (1, 2, 3, 5, 7, 10, 15, 20, 30, 50, 70, 100, 150, 200, 300, 500, 700, 1000, 1500, 2000, 3000, 5000, 7000,
          10000, 15000, 20000, 30000, 60000, 120000)  # ms: a percentile is the top of the step it falls in
STAGES = ("auth", "gate", "queue", "db_open", "db_lock", "db_exec", "db_commit", "db_read", "encode")
METHODS = ("GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS")

_current = ContextVar("latency", default=None)
_nothing = nullcontext()


class Trace:
    def __init__(self, route):
        self.route, self.stages, self.tx, self.failed = route, {}, 0, None
        self.reads = self.wal = self.sent = 0  # transactions that only read, the largest write-ahead log met, bytes of the answer
        self.wait = self.recv = 0.0

    def add(self, name, seconds):
        self.stages[name] = self.stages.get(name, 0.0) + seconds


class _Stage:
    def __init__(self, trace, name, counts=True):
        self.trace, self.name, self.counts = trace, name, counts

    def __enter__(self):
        self.began = time.monotonic()

    def __exit__(self, kind, error, tb):
        self.trace.add(self.name, time.monotonic() - self.began)
        if self.name == "db_lock" and kind is None and self.counts:
            self.trace.tx += 1
        elif self.name == "db_read":
            self.trace.reads += 1
        if kind and issubclass(kind, sqlite3.Error):
            self.trace.failed = self.name  # which step, never what it said


def stage(name, counts=True):
    """Time a block as part of the request being served, if any is being timed. name is one of STAGES.
    counts=False: time of a step that is counted elsewhere, as waiting one's turn before a transaction is."""
    trace = _current.get()
    return _nothing if trace is None else _Stage(trace, name, counts)


def route(name):
    """Name the request more closely. Only for words this program holds itself, never for what a caller sent."""
    trace = _current.get()
    if trace is not None:
        trace.route = name


def waited(seconds):
    """Time the request asked to be held: not slowness."""
    trace = _current.get()
    if trace is not None:
        trace.wait += seconds


def wal(path):
    """How long the write-ahead log beside this database is now: its size, nothing of its name or content. Asked before the connection closes, for the
    last one to close empties it."""
    trace = _current.get()
    if trace is not None:
        try:
            trace.wal = max(trace.wal, os.stat(f"{path}-wal").st_size)
        except OSError:
            pass  # there is none: nothing was written since it was emptied


def queued(work):
    """work, with the time it sat before a thread took it up."""
    trace = _current.get()
    if trace is None:
        return work
    asked = time.monotonic()

    def run():
        trace.add("queue", time.monotonic() - asked)
        return work()

    return run


def category(path):
    """The first name of a request, from its path: nothing of the path itself is kept."""
    if path == "/mcp":
        return "mcp"
    if path.startswith("/new/"):
        return "link"
    if path == "/api/wait":
        return "wait"
    for start, name in (("/api/upload/", "upload"), ("/api/thumb/", "thumbnail_put"), ("/api/", "api_other"), ("/files/", "file"), ("/look/", "look")):
        if path.startswith(start):
            return name
    return {"/": "app", "/login": "login", "/records": "records"}.get(path, "other")


def utc(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _ms(seconds):
    return round(seconds * 1000, 1)


class _Seen:
    """One route in one window."""

    def __init__(self):
        self.count = self.slow = self.errors = 0
        self.max = self.wait_max = self.lock_max = self.exec_max = self.read_max = self.gate_max = 0.0
        self.tx = self.reads = self.sent = self.same = 0  # transactions that may write and that only read, bytes answered, answers of "not modified"
        self.steps = [0] * (len(BOUNDS) + 1)

    def add(self, ms, trace, slow, error, status=None):
        self.count += 1
        self.slow += slow
        self.errors += error
        self.max = max(self.max, ms)
        self.wait_max = max(self.wait_max, _ms(trace.wait))
        self.lock_max = max(self.lock_max, _ms(trace.stages.get("db_lock", 0.0)))
        self.exec_max = max(self.exec_max, _ms(trace.stages.get("db_exec", 0.0)))
        self.read_max = max(self.read_max, _ms(trace.stages.get("db_read", 0.0)))
        self.gate_max = max(self.gate_max, _ms(trace.stages.get("gate", 0.0)))
        self.tx += trace.tx
        self.reads += trace.reads
        self.sent += trace.sent
        self.same += status == 304
        self.steps[next((i for i, top in enumerate(BOUNDS) if ms <= top), len(BOUNDS))] += 1

    def percentile(self, share):
        rank, below = max(1, -(-self.count * share // 100)), 0
        for i, n in enumerate(self.steps):
            below += n
            if below >= rank:
                return min(BOUNDS[i], self.max) if i < len(BOUNDS) else self.max

    def said(self):
        out = {"count": self.count, "slow": self.slow, "errors": self.errors, "p50_ms": self.percentile(50),
               "p95_ms": self.percentile(95), "max_ms": self.max}
        out |= {key: value for key, value in (("wait_max_ms", self.wait_max), ("db_lock_max_ms", self.lock_max), ("db_exec_max_ms", self.exec_max),
                                               ("db_read_max_ms", self.read_max), ("gate_max_ms", self.gate_max), ("db_tx", self.tx), ("db_reads", self.reads),
                                               ("sent_bytes", self.sent), ("not_modified", self.same)) if value}
        return out


class Recorder:
    def __init__(self, folder, slow=SLOW, window=WINDOW, clock=time.time, size=SIZE):
        self.folder, self.slow, self.window, self.clock, self.size = Path(folder), slow, window, clock, size
        self.folder.mkdir(mode=0o700, exist_ok=True)
        os.close(self._open())  # a folder that cannot be written is found now, not at the first slow request
        self.lock, self.pending = threading.Lock(), queue.Queue(PENDING)
        self.inflight, self.stalls = 0, deque(maxlen=32)  # (when it ended, how late) of the event loop, monotonic
        self.dropped, self.complained, self.closed = 0, False, False
        self._fresh(self.clock())
        self.writer = threading.Thread(target=self._write, name="latency", daemon=True)
        self.writer.start()

    # counting, from any thread

    def _fresh(self, now):
        self.key, self.began = int(now // self.window), now
        self.routes, self.lines, self.unlisted, self.lag_max, self.lags, self.wal_max = {}, 0, 0, 0.0, 0, 0

    def _roll(self, now, last=False):
        """With the lock held: hand the window that is over to the writer and start the next."""
        if not last and int(now // self.window) == self.key:
            return
        if self.routes or self.lags or self.dropped:
            self._put({"kind": "window", "start": utc(self.began), "end": utc(min(now, (self.key + 1) * self.window)), "pid": os.getpid(),
                       "loop_lag_max_ms": _ms(self.lag_max), "loop_lags_over_slow": self.lags, "lines_over_limit": self.unlisted,
                       "lines_dropped": self.dropped, "wal_max_bytes": self.wal_max, "routes": {name: seen.said() for name, seen in sorted(self.routes.items())}})
            self.dropped = 0
        self._fresh(now)

    def _put(self, record):
        try:
            self.pending.put_nowait(record)
        except queue.Full:
            self.dropped += 1

    def _line(self, record):
        if self.lines >= SLOW_PER_WINDOW:
            self.unlisted += 1
        else:
            self.lines += 1
            self._put(record)

    def started(self):
        with self.lock:
            self.inflight += 1
            return self.inflight

    def finished(self, trace, began, at, total, method, status, outcome, inflight, to_start, streamed):
        active = max(0.0, (to_start if streamed and to_start is not None else total) - trace.wait)
        slow, error = active >= self.slow, outcome != "ok" or status is None or status >= 500 or trace.failed is not None
        with self.lock:
            self.inflight -= 1
            now = self.clock()
            self._roll(now)
            self.routes.setdefault(trace.route, _Seen()).add(_ms(active), trace, slow, error, status)
            self.wal_max = max(self.wal_max, trace.wal)
            if not slow:
                return
            lag = max((late for ended, late in self.stalls if ended > began), default=0.0)
            record = {"kind": "slow", "start": utc(at), "end": utc(now), "pid": os.getpid(), "route": trace.route, "method": method,
                      "status": status, "outcome": outcome, "active_ms": _ms(active), "total_ms": _ms(total), "wait_ms": _ms(trace.wait),
                      "recv_ms": _ms(trace.recv), "to_response_ms": None if to_start is None else _ms(to_start),
                      "send_ms": None if to_start is None else _ms(total - to_start), "db_tx": trace.tx, "db_reads": trace.reads, "wal_bytes": trace.wal,
                      "sent_bytes": trace.sent, "inflight": inflight, "loop_lag_ms": _ms(lag)}
            record |= {f"{name}_ms": _ms(trace.stages[name]) for name in STAGES if name in trace.stages}
            if trace.failed:
                record["db_failed"] = trace.failed
            self._line(record)

    def lagged(self, late):
        """The event loop answered this much later than asked: whatever arrived meanwhile waited, before it could be timed."""
        with self.lock:
            now = self.clock()
            self._roll(now)
            self.lag_max = max(self.lag_max, late)
            if late >= 0.1:
                self.stalls.append((time.monotonic(), late))
            if late >= self.slow:
                self.lags += 1
                self._line({"kind": "loop_lag", "end": utc(now), "pid": os.getpid(), "lag_ms": _ms(late), "inflight": self.inflight})

    async def watch(self):
        while True:
            asked = time.monotonic()
            await asyncio.sleep(TICK)
            self.lagged(max(0.0, time.monotonic() - asked - TICK))

    # the disk, on the writer's thread alone

    def _open(self):
        return os.open(self.folder / NAME, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)

    def _append(self, record):
        line = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        path = self.folder / NAME
        if path.exists() and path.stat().st_size + len(line) > self.size:
            for n in range(FILES - 1, 0, -1):
                older = self.folder / (f"{NAME}.{n - 1}" if n > 1 else NAME)
                if older.exists():
                    os.replace(older, self.folder / f"{NAME}.{n}")
        fd = self._open()
        try:
            os.write(fd, line)
        finally:
            os.close(fd)

    def _write(self):
        while True:
            try:
                record = self.pending.get(timeout=1)
            except queue.Empty:
                with self.lock:
                    self._roll(self.clock())  # a quiet window is written too, without waiting for the next request
                continue
            if record is None:
                return
            try:
                self._append(record)
            except Exception:
                with self.lock:
                    self.dropped += 1
                if not self.complained:
                    self.complained = True
                    print("latency record could not be written", flush=True)

    def close(self):
        """Write what is counted and stop. Waits a short while for the disk, never for long."""
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self._roll(self.clock(), last=True)
        try:
            self.pending.put(None, timeout=1)
        except queue.Full:
            return
        self.writer.join(2)


def recorder(folder, data):
    """The recorder for the folder an operator named, or None. A bad folder turns recording off; it does not stop the service."""
    if not folder:
        return None
    try:
        path, data = Path(folder), Path(data).resolve()
        if not path.is_absolute() or path.resolve() == data or data in path.resolve().parents:
            raise ValueError  # beside the records it would be copied with them
        return Recorder(path)
    except (OSError, ValueError):
        print("latency recording is off: GALPI_LATENCY_DIR must be an absolute, writable folder outside the data directory", flush=True)
        return None


def timed(app, record):
    """The ASGI app with every HTTP request timed into record."""
    watching = []

    async def serve(scope, receive, send):
        if scope["type"] == "lifespan":
            async def told():
                message = await receive()
                if message["type"] == "lifespan.startup":
                    watching.append(asyncio.create_task(record.watch()))
                return message

            async def tell(message):
                if message["type"].startswith("lifespan.shutdown"):  # after the last request has been answered
                    for task in watching:
                        task.cancel()
                    record.close()
                await send(message)

            return await app(scope, told, tell)
        if scope["type"] != "http":
            return await app(scope, receive, send)
        trace = Trace(category(scope["path"]))
        method = scope["method"] if scope["method"] in METHODS else "OTHER"
        status, to_start, streamed, answering = None, None, False, False
        began, at, inflight = time.monotonic(), record.clock(), record.started()

        async def received():
            asked = time.monotonic()
            message = await receive()
            if message["type"] == "http.request" and not answering:
                trace.recv += time.monotonic() - asked
            return message

        async def sent(message):
            nonlocal status, to_start, streamed, answering
            if message["type"] == "http.response.start":
                status, to_start, answering = message["status"], time.monotonic() - began, True
                streamed = any(k.lower() == b"content-type" and v.startswith(b"text/event-stream") for k, v in message.get("headers", ()))
            elif message["type"] == "http.response.body":
                trace.sent += len(message.get("body", b""))
            await send(message)

        token, outcome = _current.set(trace), "error"
        try:
            await app(scope, received, sent)
            outcome = "ok"
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            _current.reset(token)
            try:
                record.finished(trace, began, at, time.monotonic() - began, method, status, outcome, inflight, to_start, streamed)
            except Exception:
                pass  # the request matters more than its measure

    return serve
