"""The one connection kept open for looking, and what has to stay true while it is open. Made-up data only.

Order between threads is made with barriers and events, never with a pause. A wait has a limit only so that a broken rule fails instead of hanging."""

import asyncio
from contextlib import closing
import gc
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from admin import write_private
from hooks import Hooks
from server import make_app
from store import Store

HERE = Path(__file__).parent
STUCK = 20  # seconds after which a thread that should have been let through is taken to be stuck
TOKEN = "lark-" + "r" * 40
MARK = "지워질-합성-문장-7f3a91"


def outside(path):
    """The bytes of a file, read by another process: closing a descriptor of our own would drop the locks SQLite holds here."""
    if not os.path.exists(path):
        return b""
    return subprocess.run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(open(sys.argv[1], 'rb').read())", str(path)],
                          capture_output=True, check=True).stdout


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "t.sqlite3"
        self.wal, self.shm = Path(f"{self.path}-wal"), Path(f"{self.path}-shm")
        self.s = Store(self.path, lambda: {"lark", "elm"})
        self.addCleanup(lambda: self.s and self.s.close())

    def used(self):
        """The connection a look was given. Held on to, so that no other can come to look like it."""
        return self.s._look(lambda db, now: db)

    def seen(self):
        return [tuple(r) for r in self.s._look(lambda db, now: db.execute("SELECT id,title,body,version FROM memos ORDER BY id").fetchall())]

    def really(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT id,title,body,version FROM memos ORDER BY id").fetchall()

    def memo(self, title, body="합성 본문"):
        return self.s.save_memo("lark", title, body, ["합성"])["memo"]

    def raw(self, sql, *args):
        """A write that leaves no record of its words, unlike the tools whose events keep them."""
        self.s._run(lambda db, now: db.execute(sql, args))

    def truncates(self):
        """Whether nothing is left holding an old view of the file: only then can the log be emptied."""
        with closing(sqlite3.connect(self.path, timeout=0)) as db:
            return db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0

    def connects(self):
        """How each connection the store opens from now on was asked for."""
        asked, real = [], self.s._connect

        def counted(**how):
            asked.append(how)
            return real(**how)

        self.s._connect = counted
        self.addCleanup(self.s.__dict__.pop, "_connect", None)
        return asked

    def held_look(self, work=lambda db: None):
        """A look in another thread that stays inside until let go. Returns (let go and give what it saw, its connection)."""
        inside, go, out, failed = threading.Event(), threading.Event(), [], []

        def look(db, now):
            work(db)
            out.append(db)
            inside.set()
            go.wait(STUCK)
            out.append(db.execute("SELECT COUNT(*) FROM memos").fetchone()[0])

        def run():
            try:
                self.s._look(look)
            except BaseException as error:  # noqa: B036 - handed to the test
                failed.append(error)
                inside.set()

        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join, STUCK)
        self.addCleanup(go.set)
        self.assertTrue(inside.wait(STUCK))

        def let_go():
            go.set()
            thread.join(STUCK)
            self.assertFalse(thread.is_alive())
            self.assertEqual(failed, [])
            return out[1]

        return let_go, out[0]


class Kept(Case):
    def test_looks_open_one_connection_and_a_write_leaves_the_log_in_place(self):
        asked = self.connects()
        for _ in range(5):
            self.seen()
        self.assertEqual(len(asked), 1)
        self.memo("하나")
        self.assertTrue(self.wal.exists() and self.shm.exists())
        self.assertGreater(self.wal.stat().st_size, 0)  # not folded in by the close of the writer
        self.assertIs(self.used(), self.used())

    def test_making_a_store_opens_nothing_to_keep(self):
        asked = self.connects()
        self.memo("하나")
        self.assertEqual(len(asked), 1)
        self.assertFalse(self.wal.exists())

    def test_only_the_kept_connection_holds_more_pages(self):
        size = lambda db: db.execute("PRAGMA cache_size").fetchone()[0]
        self.assertEqual(self.s._look(lambda db, now: size(db)), -8000)
        with closing(self.s._connect()) as other:
            usual = size(other)
        self.assertNotEqual(usual, -8000)
        self.assertEqual(self.s._look(lambda db, now: self.s._look(lambda inner, now: size(inner))), usual)

    def test_what_was_answered_as_saved_is_in_the_next_look(self):
        kept, order, memos = self.used(), random.Random(20261227), []
        other = "from store import Store; import sys; Store(sys.argv[1], lambda: {'lark'}).save_memo('lark', sys.argv[2], '다른 프로세스', ['합성'])"
        for step in range(60):
            kind = order.choice(("new", "new", "change", "look", "elsewhere" if step % 7 == 0 else "look"))
            if kind == "new":
                memos.append(self.memo(f"메모 {step}"))
            elif kind == "change" and memos:
                at = order.randrange(len(memos))
                m = memos[at]
                memos[at] = self.s.save_memo("lark", m["title"], f"고친 {step}", ["합성"], m["id"], m["version"])["memo"]
            elif kind == "elsewhere":
                subprocess.run([sys.executable, "-c", other, str(self.path), f"밖 {step}"], check=True, env=os.environ | {"PYTHONPATH": str(HERE)})
            self.assertEqual(self.seen(), self.really(), f"step {step}: {kind}")
        self.assertIs(self.used(), kept)

    def test_a_column_added_by_another_connection_is_seen(self):
        self.memo("하나")
        columns = lambda: self.s._look(lambda db, now: db.execute("SELECT * FROM memos").fetchone().keys())
        self.assertNotIn("added", columns())
        kept = self.used()
        with closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.execute("ALTER TABLE memos ADD COLUMN added TEXT")
        self.assertIn("added", columns())
        self.assertIs(self.used(), kept)

    def test_a_look_cannot_write(self):
        def write(db, now):
            db.execute("INSERT INTO memos(title,body,tags,owner,version,updated_at) VALUES('x','x','[]','lark',1,0)")

        for _ in range(2):
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                self.s._look(write)
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                self.s._look(lambda db, now: self.s._look(write))  # the one of its own too
        self.assertEqual(self.really(), [])

    def test_another_file_at_the_path_is_read_at_the_next_look(self):
        self.memo("먼저 것")
        before = self.used()
        self.assertEqual([r[1] for r in self.seen()], ["먼저 것"])
        self.s.settle()  # nothing of the first file is left in its log
        beside = self.root / "other.sqlite3"
        Store(beside, lambda: {"lark"}).save_memo("lark", "나중 것", "합성", ["합성"])
        gc.collect()
        self.assertFalse(Path(f"{beside}-wal").exists())
        os.replace(beside, self.path)
        self.assertEqual([r[1] for r in self.seen()], ["나중 것"])
        after = self.used()
        self.assertIsNot(after, before)
        self.assertIs(self.used(), after)


class Borrowed(Case):
    def test_threads_looking_and_writing_never_share_the_kept_connection(self):
        together, guard, inside, shared, first, failed = threading.Barrier(4, timeout=STUCK), threading.Lock(), [], [], [], []

        def look(db, now):
            with guard:
                shared.extend([db] if any(db is other for other in inside) else [])
                inside.append(db)
            seen = db.execute("SELECT COUNT(*) FROM memos").fetchone()[0]
            yield_to = db.execute("SELECT title FROM memos").fetchall()
            with guard:
                inside.remove(db)
            return seen, len(yield_to), db

        def run(n):
            try:
                def meet(db, now):
                    together.wait()  # all four inside at once: nobody waits for the one who has the kept connection
                    first.append(db)

                self.s._look(meet)
                for i in range(25):
                    self.memo(f"{n}-{i}")
                    seen, listed, _ = self.s._look(look)
                    if seen != listed or seen < i + 1:
                        failed.append((n, i, seen, listed))
            except BaseException as error:  # noqa: B036 - handed to the test
                failed.append(repr(error))

        threads = [threading.Thread(target=run, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(STUCK * 3)
            self.assertFalse(t.is_alive())
        self.assertEqual((failed, shared), ([], []))
        self.assertEqual(len({id(db) for db in first}), 4)
        kept = self.used()
        self.assertTrue(any(kept is db for db in first))
        self.assertIs(self.used(), kept)

    def test_a_look_within_a_look_is_given_its_own(self):
        kept = self.used()

        def outer(db, now):
            self.memo("그 사이")
            inner = self.s._look(lambda other, now: (other, other.execute("SELECT COUNT(*) FROM memos").fetchone()[0]))
            return db, inner, db.execute("SELECT COUNT(*) FROM memos").fetchone()[0]

        db, (other, later), after = self.s._look(outer)
        self.assertIs(db, kept)
        self.assertIsNot(other, db)
        self.assertEqual((later, after), (1, 1))
        with self.assertRaises(sqlite3.ProgrammingError):
            other.execute("SELECT 1")  # the one of its own was closed for good
        self.assertIs(self.used(), kept)

    def test_a_connection_held_on_to_after_its_look_is_as_good_as_closed(self):
        self.memo("하나")
        leaked, cursor = self.s._look(lambda db, now: (db, db.execute("SELECT * FROM memos")))
        for use in (lambda: leaked.execute("SELECT 1"), lambda: leaked.cursor(), cursor.fetchone):
            with self.assertRaises(sqlite3.ProgrammingError):
                use()
        let_go, theirs = self.held_look()
        self.assertIs(theirs, leaked)  # the same connection, in another thread's hands now
        with self.assertRaises(sqlite3.ProgrammingError):
            leaked.execute("SELECT 1")
        self.assertEqual(let_go(), 1)


class GivenBack(Case):
    def setUp(self):
        super().setUp()
        for title in ("하나", "둘", "셋"):
            self.memo(title)

    def after(self, kept):
        """The next look sees what was saved since, on the same connection, and nothing holds the log."""
        self.memo(f"뒤 {len(self.really())}")
        self.assertEqual(self.seen(), self.really())
        self.assertIs(self.used(), kept)
        self.assertTrue(self.truncates())

    def test_nothing_of_a_look_stays_however_it_ends(self):
        kept, held = self.used(), []

        def half(db, now):
            cursor = db.execute("SELECT * FROM memos")
            cursor.fetchone()
            held.append(cursor)  # as the traceback of an error holds what was in its frames

        def own(db, now):
            cursor = db.cursor().execute("SELECT * FROM memos")
            cursor.fetchone()
            held.append(cursor)

        def raising(error):
            def work(db, now):
                half(db, now)
                raise error

            return work

        self.s._look(half)
        self.after(kept)
        self.s._look(own)
        self.after(kept)
        for error in (ValueError("합성"), KeyboardInterrupt()):
            with self.assertRaises(type(error)):
                self.s._look(raising(error))
            self.after(kept)
        self.assertEqual(len(held), 4)

    def test_one_that_cannot_be_rolled_back_is_closed_and_another_made(self):
        kept = self.used()

        def broken(error):
            def work(db, now):
                def rollback():
                    raise error

                db.rollback = rollback
                return db.execute("SELECT COUNT(*) FROM memos").fetchone()[0]

            return work

        self.assertEqual(self.s._look(broken(sqlite3.OperationalError("합성 고장"))), 3)  # the answer stands
        again = self.used()
        self.assertIsNot(again, kept)
        with self.assertRaises(sqlite3.ProgrammingError):
            kept.in_transaction  # noqa: B018 - closed for good
        self.after(again)
        with self.assertRaises(KeyboardInterrupt):
            self.s._look(broken(KeyboardInterrupt()))
        third = self.used()
        self.assertIsNot(third, again)
        self.after(third)

    def test_one_that_cannot_be_opened_is_not_taken_for_lent(self):
        real = self.s._connect

        def broken(**how):
            raise sqlite3.OperationalError("합성 고장")

        self.s._connect = broken
        with self.assertRaises(sqlite3.OperationalError):
            self.seen()
        self.s._connect = real
        self.assertIs(self.used(), self.used())


class Emptied(Case):
    def setUp(self):
        super().setUp()
        self.now = 0.0
        self.s.reader.tick = lambda: self.now  # the minute between tries, without waiting for it

    def files(self):
        return outside(self.path) + outside(self.wal)

    def test_deleted_words_are_gone_from_file_and_log_after_the_minute(self):
        self.used()
        for n, body in enumerate((f"{MARK}-지움", f"{MARK}-줄임" + "가" * 3000)):
            self.raw("INSERT INTO memos(id,title,body,tags,owner,version,updated_at) VALUES(?,?,?,'[]','lark',1,0)", n + 1, f"메모 {n}", body)
        self.seen()
        self.raw("DELETE FROM memos WHERE id=1")
        self.raw("UPDATE memos SET body='짧게' WHERE id=2")
        self.assertIn(MARK.encode(), self.files())  # the open connection keeps the log, and the log keeps what was
        self.s.settle()
        self.assertNotIn(MARK.encode(), self.files())
        self.assertEqual(self.wal.stat().st_size, 0)
        self.assertEqual([r[2] for r in self.seen()], ["짧게"])

    def test_a_quiet_minute_writes_nothing(self):
        self.used()
        self.memo("하나")
        self.s.settle()
        self.minute_later()
        mark = lambda: [(p.stat().st_size, p.stat().st_mtime_ns) for p in (self.path, self.wal)]
        before, asked = mark(), self.connects()
        self.s.settle()
        self.assertEqual(mark(), before)
        self.assertEqual(len(asked), 1)  # the write that settles, and none to empty an empty log

    def minute_later(self):
        self.now += 60

    def test_it_is_tried_once_a_minute_however_often_the_settling_is_woken(self):
        self.used()
        self.memo("하나")
        self.s.settle()
        self.memo("둘")
        asked = self.connects()
        self.now += 54
        self.s.settle()
        self.assertGreater(self.wal.stat().st_size, 0)
        self.assertEqual(len(asked), 1)
        self.now += 1
        self.s.settle()
        self.assertEqual(self.wal.stat().st_size, 0)

    def test_busy_it_goes_on_without_waiting_and_does_it_the_next_time(self):
        self.memo("하나")
        let_go, _ = self.held_look(lambda db: db.execute("SELECT * FROM memos").fetchall())
        self.memo("둘")
        asked = self.connects()
        self.s.settle()  # a look is under way
        self.assertEqual([how.get("timeout") for how in asked], [None, 0])
        self.assertGreater(self.wal.stat().st_size, 0)
        self.assertEqual(let_go(), 1)
        self.minute_later()
        with closing(sqlite3.connect(self.path, isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            asked.clear()
            self.s.reader.empty_log()  # a write is under way (the settling write itself waits for it, as it always has)
            self.assertEqual([how.get("timeout") for how in asked], [0])
            self.assertGreater(self.wal.stat().st_size, 0)
            writer.execute("ROLLBACK")
        self.minute_later()
        self.s.settle()
        self.assertEqual(self.wal.stat().st_size, 0)

    def test_a_failure_to_empty_the_log_does_not_reach_whoever_settles(self):
        self.used()
        self.memo("하나")
        real = self.s._connect

        def broken(**how):
            if how:
                raise sqlite3.OperationalError("합성 고장")
            return real()

        self.s._connect = broken
        self.s.settle()
        self.assertGreater(self.wal.stat().st_size, 0)
        self.s._connect = real
        self.minute_later()
        self.s.settle()
        self.assertEqual(self.wal.stat().st_size, 0)


class Closed(Case):
    def test_closed_while_a_look_is_under_way_it_goes_when_that_one_is_done(self):
        self.memo("하나")
        let_go, theirs = self.held_look()
        self.s.close()  # returns at once, and takes nothing from under the look
        self.assertEqual(let_go(), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            theirs.in_transaction  # noqa: B018 - closed for good
        self.assertFalse(self.wal.exists() or self.shm.exists())

    def test_after_closing_nothing_is_kept_and_nothing_fails(self):
        self.memo("하나")
        self.used()
        self.assertTrue(self.wal.exists())
        self.s.close()
        self.assertFalse(self.wal.exists() or self.shm.exists())
        self.s.close()
        self.assertEqual(len(self.seen()), 1)
        self.memo("둘")
        self.s.settle()
        self.assertEqual(len(self.seen()), 2)
        self.assertFalse(self.wal.exists() or self.shm.exists())

    def test_explicit_close_with_a_chat_owner_releases_reader_without_gc(self):
        from chat import Chats

        chats = Chats(self.s)
        chats.state()
        self.assertTrue(self.wal.exists())
        self.s.close()
        self.assertFalse(self.wal.exists() or self.shm.exists())

    def test_a_store_that_is_let_go_of_leaves_nothing_open(self):
        self.memo("하나")
        self.used()
        self.assertTrue(self.wal.exists())
        self.s = None
        gc.collect()
        self.assertFalse(self.wal.exists() or self.shm.exists())


class Stopping(Case):
    def test_stop_times_out_then_store_closes_with_records_intact(self):
        self.memo("하나")
        self.used()
        h = Hooks(self.s, "https://galpi.example")
        inside, release, stopped = threading.Event(), threading.Event(), threading.Event()

        def deliver():
            inside.set()
            release.wait(STUCK)

        h.deliver = deliver
        h.start()
        try:
            h.bell.set()
            self.assertTrue(inside.wait(STUCK))
            with mock.patch("hooks.STOP_WAIT", 0.05):
                stopper = threading.Thread(target=lambda: (h.stop(), stopped.set()), daemon=True)
                stopper.start()
                self.assertTrue(stopped.wait(1), "stop did not respect its timeout")
                self.assertTrue(h.thread.is_alive())
                self.s.close()
                with closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(db.execute("SELECT title FROM memos").fetchall(), [("하나",)])
        finally:
            release.set()
            h.thread.join(STUCK)
            self.assertFalse(h.thread.is_alive())

    def test_stopping_waits_for_the_loop_to_let_go_and_no_turn_follows(self):
        h = Hooks(self.s, "https://galpi.example")
        inside, go, turns = threading.Event(), threading.Event(), []

        def deliver():
            turns.append(1)
            inside.set()
            go.wait(STUCK)

        h.deliver = deliver
        h.start()
        self.addCleanup(go.set)
        h.bell.set()
        self.assertTrue(inside.wait(STUCK))
        join = h.thread.join

        def joined(timeout=None):
            go.set()  # the loop is let go only by somebody who waits for it
            join(timeout)

        h.thread.join = joined
        h.stop()
        self.assertFalse(h.thread.is_alive())
        self.assertEqual(len(turns), 1)

    def test_the_server_stops_the_loop_before_it_closes_the_connection(self):
        write_private(self.root / "tokens", f"lark:{hashlib.sha256(TOKEN.encode()).hexdigest()}\n")
        app, done = make_app(self.root, ["testserver"]), []
        self.addCleanup(app.stopped)
        with mock.patch.object(Hooks, "stop", lambda h: done.append("loop")), mock.patch.object(Store, "close", lambda s: done.append("connection")):
            app.stopped()
        self.assertEqual(done, ["loop", "connection"])


class Server(unittest.TestCase):
    """The real server process: stopped as a service manager stops it, killed, and copied while it runs."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data = self.root / "data"
        self.data.mkdir()
        write_private(self.data / "tokens", f"lark:{hashlib.sha256(TOKEN.encode()).hexdigest()}\n")
        self.path = self.data / "handoff.sqlite3"
        self.log = open(self.root / "log", "w+")
        self.addCleanup(self.log.close)

    def start(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://localhost:{port}"
        process = subprocess.Popen(
            [sys.executable, HERE / "server.py", "--data", self.data, "serve", "--require-card-order", "v1", "--host-name", "localhost", "--port", str(port)],
            stdout=self.log, stderr=self.log)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        deadline = time.monotonic() + STUCK
        while True:
            try:
                httpx.get(self.url + "/login")
                return process
            except httpx.TransportError:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError((self.root / "log").read_text())
                time.sleep(0.05)

    def call(self, *calls):
        async def go():
            async with streamablehttp_client(self.url + "/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    out = []
                    for tool, arguments in calls:
                        answer = await session.call_tool(tool, arguments)
                        self.assertFalse(answer.isError, answer.content)
                        out.append(json.loads(answer.content[0].text))
                    return out

        return asyncio.run(go())

    def save(self, *titles):
        for out in self.call(*[("save_memo", {"title": t, "body": "합성 본문", "tags": ["합성"]}) for t in titles]):
            self.assertTrue(out["saved"])

    def titles(self):
        return sorted(m["title"] for m in self.call(("search", {"tag": "합성", "limit": 50}))[0]["memos"])

    def log_files(self):
        return [p.name for p in (Path(f"{self.path}-wal"), Path(f"{self.path}-shm")) if p.exists()]

    def test_stopped_it_leaves_no_log_and_killed_it_loses_nothing_it_answered(self):
        server = self.start()
        self.save("하나")
        self.assertEqual(self.titles(), ["하나"])  # a look: from here one connection is kept
        self.save("둘")
        self.assertEqual(len(self.log_files()), 2)
        server.send_signal(signal.SIGTERM)
        server.wait(STUCK)
        self.assertEqual(self.log_files(), [])

        server = self.start()
        self.assertEqual(self.titles(), ["둘", "하나"])
        self.save("셋", "넷")
        server.kill()
        server.wait(STUCK)
        self.assertEqual(len(self.log_files()), 2)
        self.start()
        self.assertEqual(self.titles(), sorted(["하나", "둘", "셋", "넷"]))

    @unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age is not installed")
    def test_copied_while_it_runs_and_restored_it_answers_the_same(self):
        from backup_files import backup
        from recovery_fixture import recover

        key = self.root / "key"
        subprocess.run(["age-keygen", "-o", str(key)], capture_output=True, check=True)
        recipient = subprocess.run(["age-keygen", "-y", str(key)], capture_output=True, text=True, check=True).stdout.strip()
        self.start()
        self.save("하나")
        self.titles()
        holding = sqlite3.connect(self.path, isolation_level=None)  # a view from before: while it is held the log cannot be folded away,
        self.addCleanup(holding.close)  # however late or early the server's own loop comes to empty it
        holding.execute("BEGIN")
        holding.execute("SELECT COUNT(*) FROM memos").fetchone()
        self.save("둘", "셋")
        self.assertGreater(Path(f"{self.path}-wal").stat().st_size, 0)  # what was just saved is in the log, not yet in the file
        answered = self.call(("search", {"tag": "합성", "limit": 50}))[0]
        outside_data = {"journal": self.root / "file-journal", "checkpoint": self.root / "file-checkpoint"}
        backup(self.data, self.root / "repo", recipient, **outside_data)
        recover(self.root / "repo", self.root / "restored", key, **outside_data)
        again = Store(self.root / "restored" / "handoff.sqlite3", lambda: {"lark"})
        self.addCleanup(again.close)
        self.assertEqual(again.search(tag="합성", limit=50), answered)
        self.assertEqual(self.titles(), ["둘", "셋", "하나"])  # and the server goes on as it was


if __name__ == "__main__":
    unittest.main()
