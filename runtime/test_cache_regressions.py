"""Regressions found in review of the conversation cache: requests while one is slow, waiting to write, one branch that fails,
what happens after a commit or an error on the kept writer, and references stored as they were once typed. All words are synthetic."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from chat import Chats
import latency
import store as store_module
from store import Refused, Store
import test_ui
import view_marks


class Kept(unittest.TestCase):
    """The kept writer, without a server or a browser."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.s = Store(Path(folder.name) / "db", lambda: {"elm"})
        self.addCleanup(self.s.close)
        self.c = Chats(self.s)
        self.c.state()

    def note(self, text="합성 기록"):
        return lambda db, now: db.execute("INSERT INTO memos(title,body,tags,owner,version,updated_at) VALUES('합성',?,'[]','elm',1,?)", (text, now)).lastrowid

    def say(self, text="합성 말"):
        return lambda db, now: db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(1,'user',?,?)", (text, now)).lastrowid

    def said(self, text):
        with closing(self.s._connect()) as db:
            return db.execute("SELECT COUNT(*) FROM messages WHERE text=?", (text,)).fetchone()[0]

    def signal(self, chat=1):
        return self.c.view_signals([chat])[f"H-{chat}"]

    def holding(self, seconds):
        """A write of this server that takes so long, under way when this returns."""
        inside = threading.Event()

        def work(db, now):
            inside.set()
            time.sleep(seconds)

        thread = threading.Thread(target=self.s._run, args=(work,))
        thread.start()
        self.addCleanup(thread.join)
        self.assertTrue(inside.wait(5))
        return thread

    def six(self, call):
        ended, began = [], time.monotonic()

        def one():
            try:
                call()
                ended.append(("written", time.monotonic() - began))
            except sqlite3.OperationalError:
                ended.append(("busy", time.monotonic() - began))

        threads = [threading.Thread(target=one) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        return ended

    def test_six_writes_behind_another_process_each_give_up_in_the_one_wait(self):
        with mock.patch.object(store_module, "WRITE_WAIT", 1.0, create=True), closing(sqlite3.connect(self.s.path, isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            try:
                ended = self.six(lambda: self.s._run(self.say("밖")))
            finally:
                other.execute("ROLLBACK")
        self.assertEqual([how for how, _ in ended], ["busy"] * 6)
        self.assertLess(max(after for _, after in ended), 2.0, ended)

    def test_six_writes_behind_a_slow_one_of_this_server_each_give_up_in_the_one_wait(self):
        for write in (lambda: self.s._run(self.say("안")), lambda: self.apart_write()):
            with mock.patch.object(store_module, "WRITE_WAIT", 1.0, create=True):
                slow = self.holding(3.0)
                ended = self.six(write)
                slow.join()
            self.assertEqual([how for how, _ in ended], ["busy"] * 6, ended)
            self.assertLess(max(after for _, after in ended), 2.0, ended)
        self.assertEqual(self.said("안"), 0)

    def apart_write(self):
        with self.s._apart() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("ROLLBACK")

    def test_the_wait_behind_a_write_of_this_server_is_counted_as_lock_time(self):
        self.holding(0.6)
        trace = latency.Trace("mcp")
        token = latency._current.set(trace)
        try:
            self.s._run(self.say())
        finally:
            latency._current.reset(token)
        self.assertGreaterEqual(trace.stages.get("db_lock", 0), 0.4, trace.stages)

    def test_a_committed_write_is_not_reported_as_failed_when_marking_it_fails(self):
        for part in ("_above", "apply"):
            with self.subTest(part=part):
                before = self.signal()
                broken = mock.patch.object(view_marks, "_above", side_effect=RuntimeError("synthetic")) if part == "_above" else mock.patch.object(view_marks.Marks, "_apply", side_effect=RuntimeError("synthetic"))
                with broken:
                    self.assertTrue(self.s._run(self.say(f"한 번 {part}")))
                self.assertEqual(self.said(f"한 번 {part}"), 1)
                self.assertNotEqual(self.signal(), before)

    def test_a_cursor_left_by_a_refused_write_neither_locks_nor_hides_later_writes(self):
        for i in range(3):
            self.s._run(self.say(f"앞 {i}"))
        left = []  # as a traceback keeps it

        def refused(db, now):
            left.append(db.execute("SELECT * FROM messages"))
            left[-1].fetchone()
            raise Refused("합성 거절")

        for kind in ("write", "apart"):
            with self.subTest(kind=kind):
                before = self.signal()
                if kind == "write":
                    with self.assertRaises(Refused):
                        self.s._run(refused)
                else:
                    with self.assertRaises(Refused), self.s._apart() as db:
                        refused(db, 0)
                with closing(self.s._connect()) as other:
                    other.execute("INSERT INTO messages(chat,sender,text,at) VALUES(1,'user','밖에서',0)")
                self.assertNotEqual(self.signal(), before)
                began = time.monotonic()
                self.s._run(self.say(f"뒤 {kind}"))
                self.assertLess(time.monotonic() - began, 2.0)

    def wal(self):
        return os.path.getsize(self.s.path + "-wal")

    def reading(self, seconds):
        """Another connection reading an older state for so long."""
        other = sqlite3.connect(self.s.path, isolation_level=None, check_same_thread=False)
        other.execute("BEGIN")
        other.execute("SELECT COUNT(*) FROM messages").fetchone()
        done = threading.Timer(seconds, other.close)
        done.start()
        self.addCleanup(done.join)

    def test_shortening_the_log_waits_a_second_for_a_reader_and_marks_nothing(self):
        for seconds, emptied in ((0.4, True), (2.5, False)):
            with self.subTest(seconds=seconds):
                self.s._run(self.say())
                before = self.signal()
                self.reading(seconds)
                self.s._run(self.note())  # something the reader has not seen, about no conversation
                began = time.monotonic()
                self.c._shorten_log()
                took = time.monotonic() - began
                self.assertEqual(self.wal() == 0, emptied, (took, self.wal()))
                self.assertLess(took, 1.8)
                self.assertEqual(self.signal(), before)
                time.sleep(max(0, seconds - took))

    def test_shortening_the_log_waits_for_a_write_of_this_server_and_marks_nothing(self):
        self.s._run(self.say())
        before = self.signal()
        self.holding(0.4)
        self.c._shorten_log()
        self.assertEqual(self.wal(), 0)
        self.assertEqual(self.signal(), before)

    def test_the_readers_tidying_does_not_wait_for_a_write_nor_go_around_it(self):
        self.s._run(self.say())
        before = self.signal()
        self.holding(0.6)
        began = time.monotonic()
        with mock.patch.object(self.s, "_connect", wraps=self.s._connect) as opened:
            self.s.reader.emptied = None
            self.s.reader.empty_log()
        self.assertLess(time.monotonic() - began, 0.3)
        self.assertEqual(opened.call_count, 0)
        self.assertEqual(self.signal(), before)

    def test_a_reference_stored_as_it_was_typed_is_marked_as_its_record(self):
        self.c.say("H-1", "합성 일", cards=[])
        m = self.c.read("H-1")["waiting"][-1]["id"]
        task = self.c.reply("elm", "H-1", [m], "네", "taking", "합성 작업", "끝", test_ui.datetime.now(test_ui.timezone.utc) + test_ui.timedelta(hours=3))["task"]["id"]
        number = int(task[2:])
        for table, sql in (("contacts", "INSERT INTO contacts(kind,about,key,text,ref,actor,at,status) VALUES('question','합성','synthetic','합성',?,'elm',?,'open')"),
                           ("events", "INSERT INTO events(id,at,actor,ref,action,data) VALUES(NULL,?2,'elm',?1,'기록','{}')")):
            with self.subTest(table=table):
                self.c.show("H-1")
                before = self.signal()
                with closing(self.s._connect()) as db:
                    columns = {c["name"] for c in db.execute(f"PRAGMA table_info({table})")}
                self.assertIn("ref", columns)
                self.s._run(lambda db, now: db.execute(sql, (f"T-0{number}", now)))
                self.assertNotEqual(self.signal(), before)


@unittest.skipUnless(test_ui.sync_playwright, "playwright is not installed")
class Asked(test_ui.Page):
    def open_page(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(15000)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("() => !asking && !prefetching && !prefetchQueue.size")
        return page

    FLAP = """() => { for (let i = 0; i < 3; i++) {
      for (const v of ['hidden', 'visible']) { Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => v }); document.dispatchEvent(new Event('visibilitychange')); }
      dispatchEvent(new Event('online')); } }"""

    def test_a_server_that_fails_every_branch_is_given_a_rest(self):
        self.c.state()
        for n in range(12):
            self.below("H-1", f"합성 모두 실패 {n}")
        tries = []
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.route("**/api/chats/H-*", lambda r: (tries.append(r.request.url), r.fulfill(status=500, json={})) if r.request.headers.get("x-background") else r.continue_())
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_timeout(700)
        self.assertTrue(1 <= len(tries) <= 3, tries)

    def test_a_slow_answer_is_not_asked_again_by_coming_back_or_online(self):
        self.c.state()
        page = self.open_page()
        held, states = [], []
        page.route("**/api/chats/H-1", lambda r: held.append(r))
        page.on("request", lambda r: states.append(r.url) if r.url.endswith("/api/state") else None)
        page.evaluate("() => { busyUntil = restUntil = 0; listenAt = Date.now() + 600000; question?.abort('hidden'); question = null; refresh(); }")
        page.wait_for_function("() => asking === 1")
        page.wait_for_timeout(200)
        del states[:]
        page.evaluate(self.FLAP)
        page.wait_for_timeout(500)
        self.assertEqual(len(states), 0, states)
        # One that has been out too long is given up, once, unless the server asked to be left alone.
        page.evaluate("() => { askedAt = Date.now() - 2 * EVERY - 1; busyUntil = Date.now() + 30000; }")
        page.evaluate(self.FLAP)
        page.wait_for_timeout(300)
        self.assertEqual(len(states), 0, states)
        page.evaluate("() => { busyUntil = 0; }")
        page.evaluate(self.FLAP)
        page.wait_for_timeout(500)
        self.assertEqual(len(states), 1, states)
        page.unroute("**/api/chats/H-1")
        for request in held:
            try:
                request.continue_()
            except test_ui.Error:
                pass  # given up by the page

    def test_a_branch_that_fails_does_not_hold_back_the_others_and_is_left_after_a_few_tries(self):
        self.c.state()
        bad = self.below("H-1", "합성 실패 갈래")
        self.c.say(bad, "합성 먼저 읽을 말", cards=[])
        good = [self.below("H-1", f"합성 성한 갈래 {n}") for n in range(4)]
        tries = []

        def fail(request):
            tries.append(time.monotonic())
            request.fulfill(status=500, json={"message": "합성 실패"})

        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(15000)
        page.route(f"**/api/chats/{bad}", fail)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("ids => ids.every(id => answers.has(`chats/${id}`))", arg=good, timeout=8000)
        page.wait_for_timeout(8000)
        self.assertEqual(len(tries), 3, tries)
        self.assertGreaterEqual(tries[1] - tries[0], .9)
        self.assertGreaterEqual(tries[2] - tries[1], 1.9)
        for _ in range(3):
            page.evaluate("() => refresh()")
            page.wait_for_timeout(200)
        self.assertEqual(len(tries), 3, "nothing about it changed")


# What a delta can be that cannot be put together with what was kept.
BAD_DELTAS = {
    "a message that is nowhere": '{"set":{},"remove":[],"messages":{"order":[999999],"set":[]}}',
    "cut short": '{"set":{',
    "no messages": '{"set":{},"remove":[]}',
    "nothing set": '{"remove":[],"messages":{"order":[],"set":[]}}',
    "messages replaced": '{"set":{"messages":"x"},"remove":[],"messages":{"order":[],"set":[]}}',
    "chat taken away": '{"set":{},"remove":["chat"],"messages":{"order":[],"set":[]}}',
}


@unittest.skipUnless(test_ui.sync_playwright, "playwright is not installed")
class BadDelta(test_ui.Page):
    """A successful answer that cannot be used is that branch's trouble alone."""

    def setUp(self):
        super().setUp()
        self.c.state()
        self.bad, self.good = self.below("H-1", "합성 깨진 갈래"), self.below("H-1", "합성 성한 갈래")
        for branch in (self.bad, self.good):
            self.c.say(branch, "합성 처음 말", cards=[])
        self.page = page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(8000)
        page.goto(self.url + "#chat/H-1")
        page.locator(".composer [type=submit]:not([disabled])").wait_for()
        page.wait_for_function("ids => ids.every(id => answers.has(`chats/${id}`)) && !asking && !prefetching && !prefetchQueue.size", arg=[self.bad, self.good])
        self.asked = []  # (when, asked as a delta)

    def route(self, delta, full=None):
        """delta, full: the body a successful answer of the bad branch is given in place of the server's; None leaves a full one alone."""
        def answer(route):
            as_delta = route.request.headers.get("x-chat-delta") == "1"
            self.asked.append((time.monotonic(), as_delta))
            body = delta if as_delta else full
            if body is None:
                return route.continue_()
            if body is False:
                return route.abort()
            route.fulfill(status=200, body=body, headers={"content-type": "application/json", "etag": '"synthetic"'} | ({"x-chat-delta": "1"} if as_delta else {}))

        self.page.route(f"**/api/chats/{self.bad}", answer)

    def change(self):
        for branch in (self.bad, self.good):
            self.c.say(branch, "합성 다음 말", cards=[])
        self.page.evaluate("() => refresh()")

    def held(self, branch, words="합성 다음 말"):
        return self.page.evaluate("([id, words]) => answers.get(`chats/${id}`).text.includes(words)", [branch, words])

    def wait_held(self, branch):
        self.page.wait_for_function("id => answers.get(`chats/${id}`).text.includes('합성 다음 말')", arg=branch)

    def test_it_is_read_whole_once_and_the_next_branch_is_read(self):
        for name, body in BAD_DELTAS.items():
            with self.subTest(name):
                self.page.unroute_all()
                del self.asked[:]
                self.route(body)
                out = self.page.evaluate("id => api(`chats/${id}`, undefined, undefined, true).then((d) => [d.chat.id, d.messages.length], (e) => e.message)", self.bad)
                self.assertEqual(out, [self.bad, len(self.c.show(self.bad)["messages"])])
                self.assertEqual([as_delta for _, as_delta in self.asked], [True, False])
                self.assertTrue(self.page.evaluate("id => JSON.parse(answers.get(`chats/${id}`).text).chat.id === id", self.bad))
        self.page.unroute_all()
        del self.asked[:]
        self.route(BAD_DELTAS["a message that is nowhere"])
        self.change()
        self.wait_held(self.good)
        self.wait_held(self.bad)
        self.assertEqual([as_delta for _, as_delta in self.asked], [True, False])

    def test_one_that_stays_unusable_is_tried_a_few_times_and_nothing_of_it_is_kept(self):
        self.route(BAD_DELTAS["a message that is nowhere"], full="{}")
        self.change()
        self.wait_held(self.good)  # without another state answer
        self.page.wait_for_timeout(8000)
        self.assertEqual([as_delta for _, as_delta in self.asked], [True, False] * 3)
        whole = [when for when, as_delta in self.asked if as_delta]
        self.assertGreaterEqual(whole[1] - whole[0], .9)
        self.assertGreaterEqual(whole[2] - whole[1], 1.9)
        self.assertFalse(self.held(self.bad))
        self.assertTrue(self.held(self.bad, "합성 처음 말"))

    def test_a_server_that_cannot_be_reached_for_the_whole_one_stops_everything_quietly(self):
        warmed = []
        self.page.on("request", lambda r: warmed.append(r.url) if r.headers.get("x-background") else None)
        self.route(BAD_DELTAS["no messages"], full=False)
        self.change()
        self.page.wait_for_timeout(3000)
        self.assertEqual([as_delta for _, as_delta in self.asked], [True, False])
        self.assertEqual(len(warmed), 2, warmed)
        self.assertFalse(self.held(self.good))

    def test_the_whole_one_waits_while_the_server_asks_to_be_left_alone(self):
        waiting = []
        self.page.route(f"**/api/chats/{self.bad}", lambda r: waiting.append(r))
        self.change()
        for _ in range(100):
            if waiting:
                break
            self.page.wait_for_timeout(50)
        self.page.evaluate("() => { busyUntil = Date.now() + 2500; }")
        self.route(BAD_DELTAS["no messages"])  # for those from now on; the held one stays held
        began = time.monotonic()
        waiting[0].fulfill(status=200, body="{}", headers={"content-type": "application/json", "x-chat-delta": "1"})
        self.wait_held(self.bad)
        self.assertGreaterEqual(min(when for when, as_delta in self.asked if not as_delta) - began, 2.3, self.asked)

    def test_it_does_not_replace_a_newer_answer_nor_outlast_a_cleared_cache(self):
        for what in ("newer", "cleared"):
            with self.subTest(what):
                self.page.unroute_all()
                waiting = []
                self.page.route(f"**/api/chats/{self.bad}", lambda r: r.fulfill(status=200, body="{}", headers={"content-type": "application/json", "x-chat-delta": "1"}) if r.request.headers.get("x-chat-delta") else waiting.append(r))
                self.page.evaluate("id => { window.__old = null; api(`chats/${id}`, undefined, undefined, true).then(() => { window.__old = 'done'; }, (e) => { window.__old = e.message; }); }", self.bad)
                for _ in range(100):
                    if waiting:
                        break
                    self.page.wait_for_timeout(50)
                old = waiting[0].fetch()  # the whole one, as the server has it now
                self.page.route(f"**/api/chats/{self.bad}", lambda r: r.continue_())  # for those from now on
                if what == "newer":
                    self.c.say(self.bad, "합성 더 새 말", cards=[])
                    self.page.evaluate("id => api(`chats/${id}`)", self.bad)
                else:
                    self.page.evaluate("() => clearAnswers()")
                waiting[0].fulfill(response=old)
                self.page.wait_for_function("() => window.__old === 'done'")
                if what == "newer":
                    self.assertTrue(self.held(self.bad, "합성 더 새 말"))
                else:
                    self.assertFalse(self.page.evaluate("id => answers.has(`chats/${id}`)", self.bad))


if __name__ == "__main__":
    unittest.main()
