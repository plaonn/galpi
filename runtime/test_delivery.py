"""Subscribed inbox events with synthetic clocks, callbacks and storage faults."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import chat
import hooks
import recovery
from hooks import DAY, LIFE, RETRY, Hooks
from test_hooks import NEXT, URL, HooksCase
from test_store import HOUR


class Delivery(HooksCase):
    def restart(self):
        self.h = Hooks(self.s, "https://galpi.example", getattr(self, "sender", self.receive))

    def real_post(self):
        """The real request path, with only the wire replaced."""
        patcher = patch.object(hooks, "_https", lambda url, body, headers, flight: self.receive(url, body, headers))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sender = self.h.post = hooks.post

    def test_gone_rejects_one_delivery_only(self):
        sub = self.ask("subscribe")["result"]["id"]
        for i, self.status in enumerate((410, 410, 413, 200)):
            ref = self.task("elm", title=str(i))["id"]
            self.assertEqual(self.told(), [("assigned", ref)])
            self.assertEqual([r[0] for r in self.h._do("SELECT id FROM subs")], [sub])
            self.now += RETRY[0]
            self.assertEqual(self.told(), [])
        self.now += HOUR
        self.assertEqual(self.told(), [("assigned", "T-1")])
        self.now += DAY
        self.assertEqual(self.told(), [])

    def test_transient_failures_and_one_reminder_each_have_seven_attempts(self):
        self.ask("subscribe")
        self.task("elm")
        previous = None
        for _ in range(2):
            attempts = []
            for self.status, delay in zip((ConnectionRefusedError(), TimeoutError(), 500, 502, 503, 429, 500), (*RETRY, HOUR)):
                self.assertEqual(len(self.told()), 1)
                attempts.append(self.sent[0])
                self.now += delay - 1
                self.assertEqual(self.told(), [])
                self.now += 1
            self.assertEqual(len({b for _, _, b in attempts}), 1)
            for field in ("webhook-timestamp", "webhook-signature"):
                self.assertEqual(len({h[field] for _, h, _ in attempts}), 7)
            ident = attempts[0][0]["eventId"]
            self.assertNotEqual(ident, previous)
            previous = ident
        self.now += 30 * DAY
        self.assertEqual(self.told(), [])

    def item(self, reason):
        if reason == "message":
            c = chat.Chats(self.s)
            home = next(r["id"] for r in c.state()["chats"] if r["who"] == "elm")
            c.say(home, "질문")
            m = c.read(home)["waiting"][-1]["id"]
            return lambda: c.reply("elm", home, [m], "답", "answered")
        if reason == "finished":
            ref = self.s.create_task("elm", "검토", "g", "d", "lark")["task"]["id"]
            self.s.done("lark", ref, 1, "completed", "끝")
            return lambda: self.h.read_inbox("elm")
        ref = self.task("elm", title=reason)["id"]
        if reason == "due":
            self.s.ack("elm", ref, 1, self.at(1))
            self.now += HOUR
            return lambda: self.s.note("elm", ref, "나중에", next_check=self.at(5))
        if reason == "done":
            return lambda: self.s.done("elm", ref, 1, "completed", "끝")
        if reason == "reassign":
            return lambda: self.s.reassign("lark", ref, "spruce", "이동", "인계")
        return lambda: self.s.ack("elm", ref, 1, self.at(9))

    def check_hour(self, reason):
        self.ask("subscribe")
        key = self.h.link("elm").split("/")[-1]
        self.item(reason)
        first = self.told()
        self.assertEqual([r for r, _ in first], [reason])
        ident = self.sent[0][0]["eventId"]
        number = self.h.number(key)
        if reason != "finished":
            self.h.read_inbox("elm")
        self.now += HOUR - 1
        self.assertEqual(self.told(), [])
        self.restart()
        self.now += 1
        self.assertEqual(self.told(), first)
        self.assertNotEqual(self.sent[0][0]["eventId"], ident)
        self.assertEqual(self.h.number(key), number)
        self.now += 30 * DAY
        self.assertEqual(self.told(), [])

    def test_one_unanswered_message(self):
        self.check_hour("message")

    def test_one_unacknowledged_turn(self):
        self.check_hour("assigned")

    def test_one_overdue_check(self):
        self.check_hour("due")

    def test_one_unseen_result(self):
        self.check_hour("finished")

    def handled(self, reason):
        self.ask("subscribe")
        handle = self.item(reason)
        self.assertEqual(len(self.told()), 1)
        handle()
        self.now += HOUR
        self.assertEqual(self.told(), [])

    def test_replied_message(self):
        self.handled("message")

    def test_acknowledged_turn(self):
        self.handled("assigned")

    def test_closed_turn(self):
        self.handled("done")

    def test_seen_result(self):
        self.handled("finished")

    def test_reassigned_turn(self):
        self.handled("reassign")

    def test_postponement_gets_a_new_deadline(self):
        self.handled("due")
        self.now = int(self.at(5).timestamp())
        self.assertEqual(self.told(), [("due", "T-1")])

    def test_group_keeps_its_body_until_the_last_member_is_taken(self):
        self.ask("subscribe")
        a = self.task("elm")["id"]
        self.now += 1
        b = self.task("elm", title="다음")["id"]
        self.assertEqual(len(self.told()), 2)
        self.now += HOUR
        self.status = 503
        self.assertEqual(self.told(), [("assigned", a)])
        original = self.sent[0][2]
        self.s.ack("elm", a, 1, self.at(5))
        self.now += RETRY[0]
        self.restart()
        self.assertEqual(self.told(), [("assigned", a)])
        self.assertEqual(self.sent[0][2], original)
        self.s.ack("elm", b, 1, self.at(5))
        self.now += RETRY[1]
        self.assertEqual(self.told(), [])
        self.status = 200
        c = self.task("elm", title="새 일")["id"]
        self.assertEqual(self.told(), [("assigned", c)])
        self.now += HOUR
        self.assertEqual(self.told(), [("assigned", c)])

    def test_claim_must_commit_before_post(self):
        self.ask("subscribe")
        self.task("elm")
        for problem in ("database or disk is full", "database is locked"):
            self.h._do(f"""CREATE TRIGGER deny BEFORE UPDATE OF tries ON outbox
                           BEGIN SELECT RAISE(ABORT, '{problem}'); END""")
            with self.assertRaises(sqlite3.Error):
                self.h.deliver()
            self.assertEqual(self.sent, [])
            self.h._do("DROP TRIGGER deny")
        self.assertEqual(len(self.told()), 1)

    def test_continuous_result_write_failure_cannot_reset_the_limit(self):
        self.ask("subscribe")
        self.task("elm")
        self.h._do("""CREATE TRIGGER deny BEFORE UPDATE ON outbox WHEN NEW.due IS NULL AND (OLD.tries<6 OR NEW.tries=OLD.tries)
                      BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END""")
        for delay in (*RETRY, 1, 1, 1, 1):
            try:
                self.h.deliver()
            except sqlite3.Error:
                pass
            self.now += delay
        self.assertEqual((len(self.sent), len({b for _, _, b in self.sent})), (7, 1))
        self.h._do("DROP TRIGGER deny")
        self.now += HOUR
        self.assertEqual(len(self.told()), 1)

    def test_two_servers_cannot_send_the_same_attempt(self):
        self.ask("subscribe")
        self.task("elm")
        other = Hooks(self.s, "", self.receive)
        for _ in range(2):
            entered, release = threading.Event(), threading.Event()

            def pause(*args):
                entered.set()
                release.wait(3)
                return self.receive(*args)

            self.h.post = pause
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.h.deliver)
                try:
                    self.assertTrue(entered.wait(2))
                    other.deliver()
                finally:
                    release.set()
                future.result()
            self.assertEqual(len(self.sent), 1)
            self.sent.clear()
            self.now += HOUR

    def test_dead_backlogs_do_not_delay_a_healthy_subscriber(self):
        for i in range(5):
            self.ask("subscribe", url=f"https://dead{i}.example/")
        self.ask("subscribe", who="spruce")
        for i in range(40):
            self.task("elm", title=str(i))
        self.task("spruce")
        speed = 20  # one real second is twenty on the store's clock; the workers really overlap
        start, began = self.now, time.monotonic()
        self.s.clock = lambda: start + (time.monotonic() - began) * speed
        observed = []

        def slow(url, body, headers):
            observed.append((url, self.s.clock() - start, self.s.clock() - int(headers["webhook-timestamp"])))
            if url != URL:
                time.sleep(hooks.POST_LIMIT / speed)  # as long as a dead receiver may hold a worker
                raise TimeoutError()
            return 200, b""

        self.h.post = slow
        self.h.deliver()
        self.assertLess(next(t for url, t, _ in observed if url == URL), 30)
        self.assertEqual(len(observed), 6)
        self.assertLessEqual(max(diff for _, _, diff in observed), 10)
        self.assertEqual(self.h._do("SELECT sum(tries) FROM outbox")[0][0], 6)

    def test_receivers_that_were_down_go_after_the_others_next_time(self):
        for i in range(3):
            self.ask("subscribe", url=URL + str(i))
        self.ask("subscribe")
        self.task("elm")
        order = []

        def post(url, body, headers):
            order.append(url)
            return (200 if url == URL else 500), b""

        self.h.post = post
        with patch.object(hooks, "WORKERS", 1):
            self.h.deliver()
            self.assertEqual(order[-1], URL)
            for i in range(2):
                order.clear()
                self.task("elm", title=f"다음 {i}")
                self.h.deliver()
                self.assertEqual((len(order), order[0]), (4, URL))

    def test_a_pass_with_nothing_to_do_takes_no_write_lock(self):
        connect = self.s._connect

        def impatient():
            db = connect()
            db.execute("PRAGMA busy_timeout=100")
            return db

        def idle():
            self.sent.clear()
            with closing(connect()) as writer, patch.object(self.s, "_connect", impatient):
                writer.execute("BEGIN IMMEDIATE")
                self.h.deliver()
                writer.execute("ROLLBACK")
            self.assertEqual(self.sent, [])

        self.ask("subscribe")
        idle()  # nothing was ever handed over
        self.task("elm")
        self.assertEqual(len(self.told()), 1)
        idle()  # delivered, the hour not over
        self.status = 500
        ref = self.task("elm", title="다음")["id"]
        self.assertEqual(len(self.told()), 1)
        idle()  # a retry that is not due yet
        self.s.ack("elm", ref, 1, self.at(9))
        self.now += RETRY[0]
        idle()  # due, but handled meanwhile
        self.status = 200
        self.now += HOUR
        self.assertEqual(len(self.told()), 1)
        idle()  # the one reminder has been sent
    def test_long_pass_uses_send_time_for_both_keys_and_retry(self):
        self.ask("subscribe")
        self.ask("subscribe", secret=NEXT)
        self.now += DAY - 1
        self.task("elm")
        self.task("elm", title="다음")
        start = self.now

        def advance(*args):
            self.status = 400
            result = self.receive(*args)
            self.now += 360
            return result

        self.h.post = advance
        self.h.deliver()
        self.assertEqual([(int(h["webhook-timestamp"]), len(h["webhook-signature"].split())) for _, h, _ in self.sent],
                         [(start, 2), (start + 360, 1)])
        self.assertEqual([r[0] for r in self.h._do("SELECT due FROM outbox ORDER BY due")], [start + 30, start + 390])

    def test_unexpected_errors_are_local(self):
        sub = self.ask("subscribe", url=URL + "x")["result"]["id"]
        self.h._do("UPDATE subs SET secret='invalid' WHERE id=?", sub)
        self.ask("subscribe", url=URL + "y")
        self.ask("subscribe")
        self.task("elm")

        def broken(url, *args):
            if url != URL:
                raise RuntimeError()
            return self.receive(url, *args)

        self.h.post = broken
        self.assertEqual(self.told(), [("assigned", "T-1")])

    def restore(self):
        recovery.prepare_restore(self.path, now=self.now, real_recovery=True)
        recovery.confirm_restore(self.path, now=self.now, keep_webhooks=True)
        self.restart()

    def notice(self):
        return self.h._do("SELECT status FROM recovery_notice WHERE who='elm'")[0][0]

    def check_gone(self, count):
        for i in range(count):
            self.ask("subscribe", url=URL + str(i))
        self.task("elm")
        self.restore()
        self.status = 410
        for _ in range(30):
            self.h.deliver()
            self.restart()
            self.now += DAY
        self.assertEqual(len(self.sent), count)
        self.assertEqual(len({h["X-MCP-Subscription-Id"] for _, h, _ in self.sent}), count)
        self.assertEqual(len(self.h._do("SELECT id FROM subs")), count)
        self.assertEqual(self.notice(), "pending")

    def test_recovery_one_gone(self):
        self.check_gone(1)

    def test_recovery_all_gone(self):
        self.check_gone(2)

    def test_recovery_notice_waits_for_another_subscription_after_gone(self):
        for later in ("reverified", "new"):
            with self.subTest(later=later):
                self.ask("subscribe", url=URL + "a")
                if later == "reverified":
                    self.ask("subscribe", url=URL + "b")
                ref = self.task("elm", title=later)["id"]
                recovery.prepare_restore(self.path, now=self.now, real_recovery=True)
                recovery.confirm_restore(self.path, now=self.now)  # nobody is told until asked again
                self.restart()
                self.ask("subscribe", url=URL + "a")
                self.status = 410
                self.assertEqual(self.told(), [("assigned", ref)])
                self.ask("subscribe", url=URL + "a")  # the one that refused stays refused for this notice
                self.assertEqual(self.told(), [])
                self.status = 200
                self.ask("subscribe", url=URL + "b")
                self.restart()
                self.assertEqual(self.told(), [("assigned", ref)])
                self.assertEqual(self.notice(), "sent")
                self.now += 30 * DAY
                self.restart()
                self.assertEqual(self.told(), [])
                self.s.done("elm", ref, 1, "completed", "끝")
                self.h.forget("elm")

    def row(self, table="outbox"):
        """(attempts used, finished, no end time). A row not queued yet is a fresh one."""
        rows = self.h._do(f"SELECT tries,due IS NULL,ended IS NULL FROM {table}")
        return tuple(rows[0]) if rows else (0, 0, 1)

    def records(self):
        """Everything delivery writes down."""
        return [[tuple(r) for r in self.h._do(f"SELECT * FROM {table} ORDER BY 1")]
                for table in ("outbox", "reminders", "recovery_notice")]

    @contextmanager
    def no_room(self):
        """No request can be had. Yields what is on disk at each refusal: what stopping right there would leave."""
        left, case = [], self

        class Refused(hooks.Crowded):
            def __init__(self):
                left.append(case.records())

        with patch.object(hooks, "FLIGHTS", 0), patch.object(hooks, "Crowded", Refused):
            yield left

    def held_back(self):
        """Passes over several retry intervals with no room: nothing is sent, recorded or held against the receiver."""
        down = set(self.h.down)
        with self.no_room() as left:
            self.assertEqual(self.told(), [])  # queues what is new, and no more
            before = self.records()
            for delay in (*RETRY, HOUR):
                self.now += delay
                self.assertEqual(self.told(), [])
                self.assertEqual(self.records(), before)
        self.assertEqual(self.h.down, down)
        self.assertEqual(len(left), len(RETRY) + 2)
        self.assertTrue(all(found == before for found in left), "something was on disk before the refusal")

    def test_a_held_back_attempt_costs_nothing(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.held_back()
        ident = self.h._do("SELECT id FROM outbox")[0][0]
        self.assertEqual(len(self.told()), 1)
        self.assertEqual((self.sent[0][0]["eventId"], self.row()), (ident, (1, 1, 0)))

    def test_a_held_back_last_attempt_is_not_ended(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.status = 500
        for delay in RETRY:
            self.assertEqual(len(self.told()), 1)
            self.now += delay
        ident = self.sent[0][0]["eventId"]
        self.held_back()
        self.assertEqual(self.row(), (6, 0, 1))
        self.assertEqual(len(self.told()), 1)
        self.assertEqual((self.sent[0][0]["eventId"], self.row()), (ident, (7, 1, 0)))

    def test_a_held_back_reminder_costs_nothing(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.assertEqual(len(self.told()), 1)
        self.now += HOUR
        self.held_back()
        self.assertEqual(self.h._do("SELECT * FROM reminders"), [])
        self.status = 500
        self.assertEqual(len(self.told()), 1)
        ident = self.sent[0][0]["eventId"]
        self.now += RETRY[0]
        self.held_back()
        self.status = 200
        self.assertEqual(len(self.told()), 1)
        self.assertEqual((self.sent[0][0]["eventId"], self.row("reminders")), (ident, (2, 1, 0)))
        self.now += 30 * DAY
        self.assertEqual(self.told(), [])

    def test_a_notice_with_no_room_is_not_lost_to_a_write_that_fails(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.restore()
        self.h._do("""CREATE TRIGGER full BEFORE UPDATE ON recovery_notice WHEN OLD.status='sending'
                      BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END""")
        with patch.object(hooks, "FLIGHTS", 0), suppress(sqlite3.Error):
            self.h.deliver()
        self.h._do("DROP TRIGGER full")
        self.restart()
        heard = []
        for _ in range(25):
            heard += self.told()
            self.now += HOUR
        self.assertEqual((heard, self.notice()), ([("assigned", "T-1")], "sent"))

    def test_the_send_uses_the_place_taken_with_the_claim(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        with patch.object(hooks, "FLIGHTS", 1):
            self.assertEqual(len(self.told()), 1)
        self.assertEqual(self.row(), (1, 1, 0))

    def requests(self):
        """The request threads started from here on."""
        started = []
        patcher = patch.object(threading.Thread, "start", refusing("reserved.<locals>.run", 99, started))
        patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def given_back(self, started, count):
        self.assertEqual(([t.is_alive() for t in started], hooks._flights), ([False] * count, set()))

    def check_commit_failure(self):
        """The claim is written and then cannot be committed."""
        places = []

        class Full(sqlite3.Connection):
            def commit(self):
                places.append(len(hooks._flights))
                raise sqlite3.OperationalError("database or disk is full")

        before, connect, started = self.records(), sqlite3.connect, self.requests()
        with patch.object(sqlite3, "connect", lambda *a, **k: connect(*a, factory=Full, **k)), self.assertRaises(sqlite3.Error):
            self.h.deliver()
        self.assertEqual(places, [1])  # taken before the claim was committed
        self.given_back(started, 1)
        self.assertEqual((self.sent, self.records()), ([], before))
        self.assertEqual(len(self.told()), 1)

    def test_a_claim_that_cannot_commit_gives_its_place_back(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        with self.no_room():
            self.h.deliver()  # queued, so that the claim is the only commit left
        self.check_commit_failure()

    def test_a_notice_that_cannot_commit_gives_its_place_back(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.restore()
        self.check_commit_failure()

    def test_a_claim_lost_to_another_server_gives_its_place_back(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        other, plan = Hooks(self.s, "", self.receive), self.h._plan

        def overtaken(sub):
            jobs = plan(sub)
            other.deliver()
            return jobs

        started = self.requests()
        with patch.object(self.h, "_plan", overtaken):
            self.h.deliver()
        self.given_back(started, 2)  # the other's and ours
        self.assertEqual((len(self.sent), self.row()), (1, (1, 1, 0)))

    def test_a_reminder_called_off_after_its_claim_gives_its_place_back(self):
        self.real_post()
        self.ask("subscribe")
        ref = self.task("elm")["id"]
        self.assertEqual(len(self.told()), 1)
        self.now += HOUR
        claim = self.h._claim

        def handled(*args):
            won = claim(*args)
            self.s.done("elm", ref, 1, "completed", "끝")
            return won

        started = self.requests()
        with patch.object(self.h, "_claim", handled):
            self.assertEqual(self.told(), [])
        self.given_back(started, 1)

    def check_writes_while_threads_wait(self):
        """Another connection writes while a request thread is held at its start, or at its end; the pass sends once."""
        made, waits, refused = [], [], []

        def held(real, thread, *args):
            if thread in made:
                waits.append(real.__name__)
                try:
                    with closing(sqlite3.connect(self.path, timeout=0, isolation_level=None)) as writer:
                        writer.execute("BEGIN IMMEDIATE")  # refused at once if the pass holds the write lock
                        writer.execute("ROLLBACK")
                except sqlite3.OperationalError as e:
                    refused.append((real.__name__, str(e)))
            return real(thread, *args)

        start, join = threading.Thread.start, threading.Thread.join

        def starting(thread):
            if getattr(thread._target, "__qualname__", "") == "reserved.<locals>.run":
                made.append(thread)
            held(start, thread)

        self.sent.clear()
        with patch.object(threading.Thread, "start", starting), \
                patch.object(threading.Thread, "join", lambda thread, *a: held(join, thread, *a)):
            self.h.deliver()
        self.assertEqual((waits[:1], refused, len(self.sent)), (["start"], [], 1))

    def test_an_original_starts_its_thread_outside_the_write_lock(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.check_writes_while_threads_wait()
        self.assertEqual(self.row(), (1, 1, 0))

    def test_a_reminder_starts_its_thread_outside_the_write_lock(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.assertEqual(len(self.told()), 1)
        self.now += HOUR
        self.check_writes_while_threads_wait()
        self.assertEqual(self.row("reminders"), (1, 1, 0))

    def test_a_notice_starts_its_thread_outside_the_write_lock(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.restore()
        self.check_writes_while_threads_wait()
        self.assertEqual(self.notice(), "sent")

    def overtaken(self, change, method="_claim"):
        """A pass in which `change` happens once the place is taken and before the claim's transaction.
        Returns what had been recorded by then."""
        real, seen, places, started = getattr(self.h, method), [], [], self.requests()

        def late(*args):
            places.append(len(hooks._flights))
            change()
            seen.append(self.records())
            return real(*args)

        self.sent.clear()
        with patch.object(self.h, method, late):
            self.h.deliver()
        self.assertEqual((places, hooks._flights), ([1], set()))
        self.assertFalse(any(t.is_alive() for t in started))
        return seen[0]

    def changes(self, ref):
        other = Hooks(self.s, "", self.receive)
        return {"unsubscribed": lambda: self.ask("unsubscribe"),
                "expired": lambda: setattr(self, "now", self.now + LIFE),
                "handled": lambda: self.s.done("elm", ref, 1, "completed", "끝"),
                "taken": other.deliver,
                "moved": lambda: self.h._do("UPDATE subs SET url=?", URL + "moved")}

    def test_a_claim_is_checked_again_after_the_place_is_taken(self):
        for kind in ("original", "reminder", "reminder again"):
            for what in ("unsubscribed", "expired", "handled", "taken", "moved"):
                with self.subTest(kind=kind, what=what):
                    self.setUp()
                    self.real_post()
                    self.ask("subscribe")
                    ref = self.task("elm")["id"]
                    if kind != "original":
                        self.assertEqual(len(self.told()), 1)
                        self.now += HOUR
                    if kind == "reminder again":
                        self.status = 500
                        self.assertEqual(len(self.told()), 1)
                        self.now += RETRY[0]
                        self.status = 200
                    found = self.overtaken(self.changes(ref)[what])
                    self.assertEqual(self.records(), found)  # nothing written on top
                    self.assertEqual(len(self.sent), int(what == "taken"))

    def test_a_notice_is_decided_again_after_the_place_is_taken(self):
        for what in ("unsubscribed", "expired", "handled", "taken", "moved", "another first"):
            with self.subTest(what=what):
                self.setUp()
                self.real_post()
                ids = {url: self.ask("subscribe", url=url)["result"]["id"] for url in (URL + "a", URL + "b")}
                first, second = sorted(ids, key=ids.get)
                self.ask("unsubscribe", url=first)
                ref = self.task("elm")["id"]
                self.restore()
                changes = self.changes(ref) | {
                    "unsubscribed": lambda: self.ask("unsubscribe", url=second),
                    "another first": lambda: self.ask("subscribe", url=first)}
                found = self.overtaken(changes[what], "_claim_notice")
                self.assertEqual(len(self.sent), int(what == "taken"))
                if what == "handled":
                    self.assertEqual(self.notice(), "skipped")
                else:
                    self.assertEqual(self.records(), found)
                if what == "another first":
                    self.assertEqual(self.told(), [("assigned", ref)])
                    self.assertEqual(self.sent[0][1]["X-MCP-Subscription-Id"], ids[first])

    def test_nothing_to_send_takes_no_place(self):
        self.real_post()
        self.ask("subscribe")
        started = self.requests()
        self.h.deliver()
        self.task("elm")
        self.assertEqual(len(self.told()), 1)
        self.h.deliver()
        self.assertEqual(len(started), 1)

    def test_a_notice_with_nothing_left_is_skipped_without_a_place(self):
        self.real_post()
        self.ask("subscribe")
        ref = self.task("elm")["id"]
        self.restore()
        self.s.done("elm", ref, 1, "completed", "끝")
        with patch.object(hooks, "FLIGHTS", 0):
            self.h.deliver()
        self.assertEqual(self.notice(), "skipped")

    def test_a_notice_nobody_can_take_takes_no_place(self):
        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.restore()
        self.ask("unsubscribe")
        started = self.requests()
        self.h.deliver()
        self.assertEqual((started, self.notice()), ([], "pending"))

    def test_stuck_lookups_do_not_hold_back_a_healthy_subscription(self):
        for i in range(12):
            self.ask("subscribe", url=f"https://stuck{i}.example/")
        self.ask("subscribe")
        self.task("elm")
        release, reached = threading.Event(), []

        def transport(url, *args):
            if url != URL:
                release.wait(20)  # as a name lookup that nothing interrupts
                raise OSError()
            reached.append(url)
            return 200, b""

        self.h.post = hooks.post
        with patch.object(hooks, "_https", transport), patch.object(hooks, "POST_LIMIT", .2):
            try:
                self.h.deliver()
                self.assertEqual(reached, [URL])
            finally:
                release.set()
                wait_until(lambda: not getattr(hooks, "_flights", None))

    def test_a_request_thread_that_cannot_start_costs_nothing(self):
        self.ask("subscribe")
        self.task("elm")
        self.h.post = hooks.post
        with patch.object(hooks, "_https", lambda *a: (200, b"")):
            with patch.object(threading.Thread, "start", refusing("reserved.<locals>.run", 0)):
                self.h.deliver()
                self.assertEqual(self.ask("subscribe", url=URL + "x")["error"]["code"], -32015)  # as before: no answer
            self.assertEqual(self.row(), (0, 0, 1))
            self.assertEqual(hooks._flights, set())
            self.h.deliver()
        self.assertEqual(self.row(), (1, 1, 0))

    def test_fewer_workers_still_finish_and_none_runs_on_behind_an_error(self):
        for i in range(4):
            self.ask("subscribe", url=URL + str(i))
        self.task("elm")
        started = []
        with patch.object(threading.Thread, "start", refusing("spread.<locals>.work", 1, started)):
            self.assertEqual(len(self.told()), 4)
        self.assertEqual([t.is_alive() for t in started], [False])
        self.task("elm", title="다음")
        with patch.object(threading.Thread, "start", refusing("spread.<locals>.work", 0)), self.assertRaises(RuntimeError):
            self.told()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.told()), 4)

    def test_a_notice_held_back_by_abandoned_requests_is_tried_again(self):
        def attempts():
            return tuple(self.h._do("SELECT status,tries FROM recovery_notice WHERE who='elm'")[0])

        self.real_post()
        self.ask("subscribe")
        self.task("elm")
        self.restore()
        for status, expected in (("pending", 0), ("retry", len(RETRY))):
            self.h._do("""CREATE TRIGGER full BEFORE UPDATE ON recovery_notice
                          BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END""")
            self.held_back()  # nothing is written, so there is nothing to fail
            self.h._do("DROP TRIGGER full")
            self.assertEqual(attempts(), (status, expected))
            self.status = 503
            for delay in RETRY if status == "pending" else ():
                self.assertEqual(len(self.told()), 1)
                self.now += delay
        self.status = 200
        self.assertEqual(len(self.told()), 1)
        self.assertEqual(attempts(), ("sent", len(RETRY) + 1))

    def test_refusals_do_not_use_up_the_next_subscription_retries(self):
        for i in range(len(RETRY) + 1):
            self.ask("subscribe", url=URL + str(i))
        self.task("elm")
        self.restore()
        self.status = 410
        for _ in range(len(RETRY) + 1):
            self.assertEqual(len(self.told()), 1)
        self.ask("subscribe")
        self.sent.clear()
        attempts = []
        for self.status, delay in zip([503] * len(RETRY) + [200], (*RETRY, DAY)):
            self.assertEqual(len(self.told()), 1)
            attempts.append(self.sent[0][0]["eventId"])
            self.now += delay
        self.assertEqual((len(set(attempts)), self.notice()), (1, "sent"))
        self.assertEqual(self.told(), [])

    def test_an_idle_recovery_notice_takes_no_write_lock(self):
        self.ask("subscribe")
        self.task("elm")
        self.restore()
        self.status = 410
        self.assertEqual(len(self.told()), 1)
        connect = self.s._connect

        def impatient():
            db = connect()
            db.execute("PRAGMA busy_timeout=100")
            return db

        with closing(connect()) as writer, patch.object(self.s, "_connect", impatient):
            writer.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.told(), [])
            writer.execute("ROLLBACK")

    def test_late_result_and_stale_plan_cannot_take_over(self):
        sub = self.ask("subscribe")["result"]["id"]
        self.task("elm")
        stale, = self.h._plan(sub)
        _, e, _, due = self.h._claim(sub, URL, *stale)
        self.assertIsNone(self.h._claim(sub, URL, *stale))
        self.now = due
        self.status = 503
        self.assertEqual(len(self.told()), 1)
        self.h._finish("outbox", e, due)
        self.assertEqual(tuple(self.h._do("SELECT tries,due FROM outbox")[0]), (2, self.now + RETRY[1]))

    def test_recheck_after_reserving_the_group(self):
        self.ask("subscribe")
        handle = self.item("message")
        self.assertEqual(len(self.told()), 1)
        self.now += HOUR
        reserve = self.h._claim

        def reply(*args):
            claim = reserve(*args)
            handle()
            return claim

        with patch.object(self.h, "_claim", reply):
            self.assertEqual(self.told(), [])
        self.assertEqual(self.h._do("SELECT tries FROM reminders")[0][0], 1)
        self.now += DAY
        self.assertEqual(self.told(), [])

    def test_real_sqlite_full_rolls_back_group_and_all_members(self):
        self.ask("subscribe")
        for title in ("one", "two"):
            self.task("elm", title=title)
        self.assertEqual(len(self.told()), 2)
        self.now += HOUR
        self.h._do("CREATE TABLE fill(data BLOB)")
        self.h._do("""CREATE TRIGGER fill_claim BEFORE UPDATE OF tries ON reminders
                      BEGIN INSERT INTO fill VALUES(zeroblob(1048576)); END""")
        connect = self.s._connect

        def limited():
            db = connect()
            db.execute("PRAGMA max_page_count=1")  # clamps to the current size
            return db

        self.sent.clear()
        with patch.object(self.s, "_connect", limited), self.assertRaises(sqlite3.OperationalError) as err:
            self.h.deliver()
        self.assertEqual(err.exception.sqlite_errorcode, sqlite3.SQLITE_FULL)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.h._do("SELECT * FROM reminders"), [])
        self.assertEqual(self.h._do("SELECT count(reminder) FROM outbox")[0][0], 0)
        self.h._do("DROP TRIGGER fill_claim")
        self.restart()
        self.assertEqual(len(self.told()), 1)
        self.assertEqual(self.h._do("SELECT count(reminder),count(DISTINCT reminder) FROM outbox")[0][:], (2, 1))

    def test_interrupt_before_claim_before_post_and_after_post_in_both_rounds(self):
        self.ask("subscribe")
        self.task("elm")
        ids = set()
        for table in ("outbox", "reminders"):
            for method, advance in (("_claim", 0), ("_send", RETRY[0]), ("_finish", RETRY[1])):
                with patch.object(self.h, method, side_effect=SystemExit), self.assertRaises(SystemExit):
                    self.h.deliver()
                self.assertEqual(len(self.sent), int(method == "_finish"))
                if method == "_send":
                    reserved = self.h._do(f"SELECT id FROM {table}")[0][0]
                self.restart()
                self.now += advance
            self.h.deliver()
            self.assertEqual([m["eventId"] for m, _, _ in self.sent], [reserved, reserved])
            ids.add(reserved)
            self.sent.clear()
            self.now += HOUR
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.told(), [])

    def test_even_seven_pre_post_interruptions_leave_one_reminder(self):
        self.ask("subscribe")
        self.task("elm")
        for delay in (*RETRY, HOUR):
            with patch.object(self.h, "_send", side_effect=SystemExit), self.assertRaises(SystemExit):
                self.h.deliver()
            self.restart()
            self.now += delay
        self.assertEqual(self.sent, [])
        self.assertEqual(self.told(), [("assigned", "T-1")])
        self.assertNotEqual(self.sent[0][0]["eventId"], self.h._do("SELECT id FROM outbox")[0][0])

    def test_each_terminal_refusal_allows_one_new_signal_only(self):
        for self.status in (410, 413):
            self.ask("subscribe")
            self.task("elm", title=str(self.status))
            self.assertEqual(len(self.told()), 1)
            first = self.sent[0][0]["eventId"]
            self.now += HOUR - 1
            self.assertEqual(self.told(), [])
            self.now += 1
            self.assertEqual(len(self.told()), 1)
            self.assertNotEqual(first, self.sent[0][0]["eventId"])
            self.now += 30 * DAY
            self.assertEqual(self.told(), [])
            self.h.forget("elm")

    def test_unsubscribe_and_forget_end_reminders(self):
        for stop in ("unsubscribe", "forget"):
            self.ask("subscribe")
            self.task("elm", title=stop)
            self.assertEqual(len(self.told()), 1)
            self.now += HOUR
            if stop == "unsubscribe":
                self.ask("unsubscribe")
            else:
                self.h.forget("elm")
            self.assertEqual(self.told(), [])
            self.ask("subscribe")
            self.assertEqual(self.told(), [])
            self.h.forget("elm")
            self.now += 1

    def test_a_resumed_subscription_keeps_its_one_reminder(self):
        self.ask("subscribe", ttlMs=HOUR * 1000)
        self.task("elm")
        self.assertEqual(len(self.told()), 1)
        first = self.sent[0][0]["eventId"]
        self.now += DAY
        self.assertEqual(self.told(), [])  # nothing is sent while expired
        self.ask("subscribe")
        self.assertEqual(self.told(), [("assigned", "T-1")])
        self.assertNotEqual(self.sent[0][0]["eventId"], first)
        self.now += 30 * DAY
        self.assertEqual(self.told(), [])

    def test_restore_disarms_an_inflight_group_and_holds_new_work(self):
        self.ask("subscribe")
        self.task("elm")
        self.assertEqual(len(self.told()), 1)
        self.now += HOUR
        self.status = 500
        self.assertEqual(len(self.told()), 1)
        recovery.prepare_restore(self.path, now=self.now, real_recovery=True)
        self.now += HOUR
        before = self.h._do("SELECT * FROM reminders")
        with closing(self.s._connect()) as db:
            version = db.execute("PRAGMA data_version").fetchone()[0]
            self.assertEqual(self.told(), [])
            self.assertEqual(db.execute("PRAGMA data_version").fetchone()[0], version)
        self.assertEqual(before, self.h._do("SELECT * FROM reminders"))
        self.assertIsNone(before[0]["due"])
        recovery.confirm_restore(self.path, now=self.now)
        self.task("elm", title="new")
        self.assertEqual(self.told(), [])
        self.h.read_inbox("elm")  # skip the separate recovery notice
        self.ask("subscribe")
        self.status = 200
        self.assertEqual(self.told(), [("assigned", "T-2")])
        self.now += DAY
        self.restart()
        self.assertEqual(self.told(), [("assigned", "T-2")])

    def test_old_completed_rows_wait_an_hour_and_coalesce_on_upgrade(self):
        self.ask("subscribe")
        refs = [self.task("elm", title=str(i))["id"] for i in range(8)]
        self.assertEqual(len(self.told()), 8)
        self.s.done("elm", refs[0], 1, "completed", "끝")
        self.h._do("ALTER TABLE outbox DROP COLUMN ended")
        self.h._do("ALTER TABLE outbox DROP COLUMN reminder")
        self.h._do("DROP TABLE reminders")
        self.h._do("ALTER TABLE recovery_notice DROP COLUMN gone")
        self.now += DAY
        self.restart()
        self.assertEqual(self.told(), [])
        self.now += HOUR - 1
        self.restart()
        self.assertEqual(self.told(), [])
        self.now += 1
        self.assertEqual(self.told(), [("assigned", refs[1])])
        self.assertEqual(self.h._do("SELECT count(reminder) FROM outbox")[0][0], 7)
        self.now += DAY
        self.restart()
        self.assertEqual(self.told(), [])

    def test_idle_work_does_not_walk_completed_outbox_history(self):
        sub = self.ask("subscribe")["result"]["id"]
        self.task("elm")
        self.told()
        with closing(self.s._connect()) as db:
            db.execute("""WITH RECURSIVE ids(i) AS (VALUES(2) UNION ALL SELECT i+1 FROM ids WHERE i<10001)
                          INSERT INTO outbox(id,sub,ref,turn,reason,at)
                          SELECT 'old'||i,?,i,1,'assigned',0 FROM ids""", (sub,))
        connect = self.s._connect
        steps = []

        def counted():
            db = connect()
            db.set_progress_handler(lambda: steps.append(1), 1000)
            return db

        with patch.object(self.s, "_connect", counted):
            self.assertEqual(self.told(), [])
        self.assertLess(len(steps), 10)  # fewer VM steps than rows, including subscription and recovery checks

    def test_outage_pauses_that_subscription_but_other_4xx_do_not(self):
        self.ask("subscribe")
        refs = [self.task("elm", title=str(i))["id"] for i in range(9)]
        for i, self.status in enumerate((500, 502, 503, 429, ConnectionRefusedError(), TimeoutError())):
            self.assertEqual(self.told(), [("assigned", refs[i])])
        self.status = 404
        self.assertEqual(self.told(), [("assigned", ref) for ref in refs[6:]])

    def test_recovery_notice_and_healthy_sub_survive_an_unexpected_post_error(self):
        self.ask("subscribe", who="spruce")
        self.task("spruce")
        self.restore()
        self.ask("subscribe")
        self.ask("subscribe", url=URL + "good")
        self.task("elm")

        def broken(url, *args):
            if url == URL and args[1]["X-MCP-Subscription-Id"] == bad:
                raise RuntimeError()
            return self.receive(url, *args)

        bad = self.ask("subscribe")["result"]["id"]
        self.h.post = broken
        self.assertCountEqual(self.told(), [("assigned", "T-1"), ("assigned", "T-2")])


class Plain:
    """Stands in for TLS, so that a synthetic receiver can trickle plain bytes at the real socket."""

    def wrap_socket(self, sock, server_hostname=None):
        return sock


def dialer(address):
    """socket.create_connection that reaches the loopback receiver whatever was looked up."""
    def connect(_, timeout=None):
        peer = socket.socket()
        peer.settimeout(timeout)
        try:
            peer.connect(address)
        except OSError:
            peer.close()
            raise
        return peer
    return connect


def refusing(target, allow, started=None):
    """Thread.start that runs out of memory for `target` threads after `allow` of them."""
    start, seen = threading.Thread.start, [] if started is None else started

    def go(thread):
        if getattr(thread._target, "__qualname__", "") == target:
            if len(seen) >= allow:
                raise RuntimeError("can't start new thread")
            seen.append(thread)
        start(thread)

    return go


def wait_until(check):
    end = time.monotonic() + 3
    while not check() and time.monotonic() < end:
        time.sleep(.01)
    return check()


class Deadline(unittest.TestCase):
    LIMIT = .4

    def setUp(self):
        patcher = patch.object(hooks, "POST_LIMIT", self.LIMIT)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.threads = threading.active_count()
        # runs after the cleanups that let stuck requests go: the next test starts with every place free
        self.addCleanup(wait_until, lambda: not getattr(hooks, "_flights", None))

    def post(self, ident="evt_test", url=URL):
        began = time.monotonic()
        try:
            return hooks.post(url, b"{}", {"webhook-id": ident})
        finally:
            self.took = time.monotonic() - began

    def receiver(self, answer):
        """A loopback receiver. Every callback address leads to it; `closed` counts connections the sender gave up."""
        server = socket.create_server(("127.0.0.1", 0))
        address = server.getsockname()
        self.closed = []

        def serve(peer):
            with peer:
                try:
                    answer(peer)
                except OSError:
                    pass
                self.closed.append(1)

        server.settimeout(.05)
        over = threading.Event()

        def accept():
            while not over.is_set():
                try:
                    peer = server.accept()[0]
                except TimeoutError:
                    continue
                threading.Thread(target=serve, args=(peer,), daemon=True).start()

        acceptor = threading.Thread(target=accept, daemon=True)
        acceptor.start()

        def stop():
            over.set()
            acceptor.join(2)
            server.close()

        self.addCleanup(stop)
        for target, name, value in (
                (hooks, "public", lambda address: True),
                (socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]),
                (socket, "create_connection", dialer(address))):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.threads = threading.active_count()

    def settled(self, connections):
        self.assertLess(self.took, self.LIMIT + .6)
        self.assertTrue(wait_until(lambda: len(self.closed) == connections), "the connection stayed open")
        self.assertTrue(wait_until(lambda: threading.active_count() <= self.threads), "a thread stayed")

    def test_a_tls_start_that_stalls(self):
        def silent(peer):
            while peer.recv(4096):
                pass

        self.receiver(silent)
        fds = len(os.listdir("/dev/fd"))
        for i in range(3):
            with self.assertRaises(TimeoutError):
                self.post()
            self.settled(i + 1)
        self.assertTrue(wait_until(lambda: len(os.listdir("/dev/fd")) <= fds), "a file descriptor stayed")

    def test_an_answer_that_trickles_in(self):
        heads = {"head": b"HTTP/1.1 200 OK\r\nX-Slow: ", "body": b"HTTP/1.1 200 OK\r\nContent-Length: 4096\r\n\r\n"}
        stage = []

        def trickle(peer):
            peer.recv(4096)
            peer.sendall(heads[stage[-1]])
            for _ in range(200):  # each byte well inside any per-read timeout
                peer.sendall(b"a")
                time.sleep(.03)

        self.receiver(trickle)
        fds = len(os.listdir("/dev/fd"))
        with patch.object(hooks.ssl, "create_default_context", Plain):
            for i, part in enumerate(heads):
                stage.append(part)
                with self.subTest(part=part):
                    with self.assertRaises(TimeoutError):
                        self.post("msg_verification_x")
                    self.settled(i + 1)
        self.assertTrue(wait_until(lambda: len(os.listdir("/dev/fd")) <= fds), "a file descriptor stayed")

    def test_an_answer_in_time_is_returned(self):
        def quick(peer):
            peer.recv(4096)
            peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

        self.receiver(quick)
        with patch.object(hooks.ssl, "create_default_context", Plain):
            self.assertEqual(self.post("msg_verification_x"), (200, b"ok"))
        self.settled(1)

    def test_a_refused_connection_keeps_its_own_error(self):
        closed = socket.create_server(("127.0.0.1", 0))
        address = closed.getsockname()
        closed.close()
        with patch.object(hooks, "public", lambda a: True), \
                patch.object(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 443))]), \
                patch.object(socket, "create_connection", dialer(address)), \
                self.assertRaises(ConnectionRefusedError):
            self.post()

    def test_a_slow_answer_keeps_the_whole_limit_with_many_addresses(self):
        def slow(peer):
            peer.recv(4096)
            time.sleep(self.LIMIT / 2)  # longer than one address's share of the connect time
            peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")

        self.receiver(slow)
        found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))] * 8
        with patch.object(socket, "getaddrinfo", lambda *a, **k: found), patch.object(hooks.ssl, "create_default_context", Plain):
            self.assertEqual(self.post(), (200, b""))
        self.settled(1)

    def test_a_dead_first_address_leaves_time_for_the_next(self):
        tried = []

        def connect(address, timeout=None):
            tried.append((address[0], timeout))
            if len(tried) == 1:
                time.sleep(timeout)  # as a blackholed address does
                raise TimeoutError()
            raise ConnectionRefusedError()

        found = [(2, 1, 6, "", (address, 443)) for address in ("1.1.1.1", "8.8.8.8")]
        with patch.object(socket, "getaddrinfo", lambda *a, **k: found), patch.object(socket, "create_connection", connect), \
                self.assertRaises(ConnectionRefusedError):
            self.post()
        self.assertEqual([address for address, _ in tried], ["1.1.1.1", "8.8.8.8"])
        self.assertLessEqual(tried[0][1], self.LIMIT / 2)

    def stalled_names(self):
        release, asked, connected = threading.Event(), [], []

        def resolve(*args, **kwargs):
            asked.append(1)
            release.wait(5)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]

        def connect(*args, **kwargs):
            connected.append(1)
            raise ConnectionRefusedError()

        for name, value in (("getaddrinfo", resolve), ("create_connection", connect)):
            patcher = patch.object(socket, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(release.set)
        return release, asked, connected

    def test_a_name_lookup_that_stalls_sends_nothing_later(self):
        release, asked, connected = self.stalled_names()
        with self.assertRaises(TimeoutError):
            self.post()
        self.assertLess(self.took, self.LIMIT + .6)
        release.set()
        self.assertTrue(wait_until(lambda: threading.active_count() <= self.threads), "a thread stayed")
        self.assertEqual(connected, [])

    def test_only_the_host_that_is_stuck_is_held_back(self):
        release, asked, connected = self.stalled_names()
        with self.assertRaises(TimeoutError):
            self.post()
        with self.assertRaises(hooks.Crowded):
            self.post()
        self.assertLess(self.took, self.LIMIT / 2)
        self.assertEqual(len(asked), 1)
        with self.assertRaises(TimeoutError) as other:
            self.post(url="https://other.example/")
        self.assertNotIsInstance(other.exception, hooks.Crowded)
        self.assertEqual(len(asked), 2)
        release.set()
        self.assertTrue(wait_until(lambda: not hooks._flights))
        with self.assertRaises(ConnectionRefusedError):
            self.post()

    def test_requests_made_at_once_stay_within_the_limit(self):
        release, asked, connected = self.stalled_names()
        refused = []

        def one(i):
            try:
                self.post(url=f"https://h{i}.example/")
            except TimeoutError as e:
                refused.append(isinstance(e, hooks.Crowded))

        with patch.object(hooks, "FLIGHTS", 4, create=True):
            with ThreadPoolExecutor(12) as pool:
                list(pool.map(one, range(12)))
            self.assertEqual((len(asked), sum(refused), len(refused)), (4, 8, 12))
            release.set()
            self.assertTrue(wait_until(lambda: not hooks._flights), "a place was not given back")
            with self.assertRaises(ConnectionRefusedError):
                self.post()

    def test_an_interrupted_reservation_leaves_no_place_or_thread(self):
        start = threading.Thread.start
        for came_up in (True, False):
            with self.subTest(came_up=came_up):
                made = []

                def interrupted(thread):
                    made.append(thread)
                    if came_up:
                        start(thread)
                    raise KeyboardInterrupt

                with patch.object(threading.Thread, "start", interrupted), self.assertRaises(KeyboardInterrupt), hooks.reserved(URL):
                    self.fail("nothing was to be reserved")
                self.assertEqual(hooks._flights, set())
                if not came_up:
                    start(made[0])  # it may yet come up, and then it ends at once
                made[0].join(2)
                self.assertFalse(made[0].is_alive())

    def test_the_limit_is_counted_from_the_send_not_from_the_reservation(self):
        with patch.object(hooks, "_https", lambda url, body, headers, flight: (flight.left() and 200, b"")), hooks.reserved(URL):
            time.sleep(self.LIMIT + .1)
            self.assertEqual(self.post(), (200, b""))

    def test_requests_to_a_healthy_host_run_side_by_side(self):
        together = threading.Barrier(2, timeout=.3)

        def transport(*args):
            together.wait()
            return 200, b""

        with patch.object(hooks, "_https", transport), ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(lambda _: self.post(), range(2))), [(200, b"")] * 2)


class Stopping(unittest.TestCase):
    def test_a_send_under_way_does_not_hold_the_process(self):
        code = """
import threading
from test_hooks import HooksCase
case = HooksCase()
case.setUp()
case.ask("subscribe")
case.task("elm")
entered = threading.Event()
def stuck(*args):
    entered.set()
    threading.Event().wait()
case.h.post = stuck
threading.Thread(target=case.h.deliver, daemon=True).start()
assert entered.wait(10)
print("leaving", flush=True)
"""
        child = subprocess.Popen([sys.executable, "-c", code], cwd=Path(__file__).parent, stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        for line in child.stdout:
            if line == "leaving\n":
                break
        else:
            self.fail("the child did not start sending")
        self.assertEqual(child.wait(2), 0)
