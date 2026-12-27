"""The screens read without keeping anybody from writing, one at a time. Everything here is made up."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
import json
import random
import sqlite3
import threading
import time
import unittest
from unittest import mock

from chat import Chats
import recovery
from store import KST, Store
from test_cards import CardCase
from test_store import HOUR
from turns import Crowded, Turns


def plain(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class Reading(CardCase):
    def setUp(self):
        super().setUp()
        self.c.state()  # the base conversations are there from here on
        self.writes = []
        run = Store._run
        patch = mock.patch.object(Store, "_run", lambda s, work, told=None: self.writes.append(1) or run(s, work, told))
        patch.start()
        self.addCleanup(patch.stop)

    def screens(self, c):
        state = c.state()
        with closing(c.s._connect()) as db:
            tasks = [f"T-{r[0]}" for r in db.execute("SELECT id FROM tasks")]
        return {"state": state, **{x["id"]: c.show(x["id"]) for x in state["chats"]}, **{t: c.task(t) for t in tasks}}

    def records(self, store):
        with closing(store._connect()) as db:
            return [line for line in db.iterdump() if '"file_journal"' not in line]  # each file has a journal of its own

    def settled_once(self, *events):
        """The next read settles what is due, exactly as a write would, and the ones after it only read."""
        with closing(self.s._connect()) as db:
            was = db.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0]
            self.writes.clear()
            first = self.c.state()
            self.assertEqual(len(self.writes), 1)
            self.assertEqual([r[0] for r in db.execute("SELECT action FROM events WHERE id>? ORDER BY id", (was,))], list(events))
        was = self.records(self.s)
        self.writes.clear()
        for _ in range(100):
            again = self.c.state()
        self.c.show(self.h)
        self.assertEqual(self.writes, [])
        self.assertEqual(plain(first), plain(again))
        self.assertEqual(self.records(self.s), was)

    def beside(self, n):
        """The same records in a file of their own, read the way it was done before: as a write."""
        folder = self.path.parent / f"beside-{n}"
        folder.mkdir()
        with closing(self.s._connect()) as db, closing(sqlite3.connect(folder / "t.sqlite3")) as copy:
            db.backup(copy)
        c = Chats(Store(folder / "t.sqlite3", self.s.members, self.s.clock))
        c._read = c._run
        return c

    def test_what_is_read_alone_is_what_a_write_would_have_answered_and_recorded(self):
        rnd = random.Random(20261227)
        chats, tasks = [self.h, self.c.start("elm", "갈라진 말", title="갈래")["id"]], []

        def step(kind):
            chat = rnd.choice(chats)
            if kind == "task" or not tasks:
                self.c.say(chat, f"일 {self.now}", cards=[])
                asked = self.c.read(chat, me="elm")["waiting"][-1]["id"]
                due = datetime.fromtimestamp(self.now, KST) + timedelta(hours=rnd.randrange(1, 60))
                tasks.append(self.c.reply("elm", chat, [asked], "네", "taking", f"일 {self.now}", "끝", due)["task"]["id"])
            elif kind == "words":
                self.words(f"말 {self.now}", chat=chat)
            elif kind == "answer":
                waiting = [m["id"] for m in self.c.read(chat, me="elm")["waiting"]]
                if waiting:
                    self.c.reply("elm", chat, waiting, "네.", "answered")
            elif kind == "done":
                self.c.done("elm", tasks.pop(rnd.randrange(len(tasks))), 1, rnd.choice(("completed", "not_completed")), "결과", ["근거"])
            elif kind == "watch":
                until = datetime.fromtimestamp(self.now, KST) + timedelta(hours=rnd.randrange(1, 40))
                self.s.start_watch("elm", f"추적 {self.now}", f"대상 {self.now}", "변경", 10, until, 20)
            elif kind == "hand on":
                self.s.reassign("elm", tasks.pop(rnd.randrange(len(tasks))), "lark", "바꿈", "여기까지")
            self.now += rnd.choice((1, 60, HOUR, 30 * HOUR))

        for n in range(80):
            kind = rnd.choice(("task", "words", "answer", "done", "watch", "hand on", "time"))
            step(kind)
            with self.subTest(n=n, kind=kind):
                before = self.beside(n)
                alone, was = self.screens(self.c), self.screens(before)
                self.assertEqual({k: plain(v) for k, v in alone.items()}, {k: plain(v) for k, v in was.items()})
                self.assertEqual(self.records(self.s), self.records(before.s))

    def test_an_assistant_that_is_new_gets_its_conversation_from_the_first_read(self):
        self.names = {*self.names, "fern"}
        self.settled_once()
        self.assertIn("fern", {c["who"] for c in self.c.state()["chats"] if c["base"]})

    def test_a_task_goes_to_the_conversation_of_its_new_worker_with_the_first_read(self):
        t = self.work("넘길 일")
        with closing(self.s._connect()) as db:  # as an older program leaves it: the worker changed, the place not yet
            db.execute("UPDATE tasks SET worker='lark',holder='lark' WHERE id=?", (int(t[2:]),))
        self.settled_once()
        self.assertEqual(self.c.task(t)["chat"], self.home["lark"])

    def test_a_watch_is_settled_once_when_it_fails_fails_again_and_ends(self):
        self.s.start_watch("elm", "추적", "대상", "변경", 60, self.at(100), 120, None, False, "")
        self.writes.clear()
        self.c.state()
        self.assertEqual(self.writes, [])
        self.now += 3 * HOUR
        self.settled_once("요청")  # and a hundred more reads while it goes on failing write nothing
        self.s.report_check("elm", "W-1", True)
        self.writes.clear()
        self.c.state()
        self.assertEqual(self.writes, [])
        self.now += 3 * HOUR
        self.writes.clear()
        self.c.state()
        self.assertEqual(len(self.writes), 1)
        self.writes.clear()
        self.c.state()
        self.assertEqual(self.writes, [])
        self.now += 200 * HOUR
        self.writes.clear()
        self.c.state()
        self.assertEqual(len(self.writes), 1)
        self.assertFalse(self.s.get("W-1")["run"]["running"])
        self.writes.clear()
        self.c.state()
        self.assertEqual(self.writes, [])

    def test_a_restored_copy_that_nobody_confirmed_is_left_as_it_is(self):
        self.s.start_watch("elm", "추적", "대상", "변경", 60, self.at(1), 120, None, False, "")
        self.now += 50 * HOUR
        was = self.records(self.s)
        with mock.patch.object(recovery, "is_quarantined", return_value=True):
            self.writes.clear()
            self.c.state()
            self.assertEqual(self.writes, [])
        self.assertEqual(self.records(self.s), was)

    def test_what_was_answered_as_saved_is_in_every_read_after_it(self):
        chats = [self.c.start("elm", f"갈래 {n}", title=f"갈래 {n}")["id"] for n in range(4)]
        missed = []

        def one(chat):
            for n in range(25):
                said = f"{chat} {n}"
                self.c.say(chat, said)
                if self.c.show(chat)["messages"][-1]["text"] != said:
                    missed.append(said)
                self.c.state()

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, chats))
        self.assertEqual(missed, [])

    def test_a_slow_read_keeps_no_write_waiting(self):
        reading, go = threading.Event(), threading.Event()
        ordered = self.c._ordered_chats

        def slow(db):
            reading.set()
            go.wait(10)
            return ordered(db)

        with mock.patch.object(self.c, "_ordered_chats", slow):
            reader = threading.Thread(target=self.c.state)
            reader.start()
            self.assertTrue(reading.wait(5))
            began = time.monotonic()
            self.c.say(self.h, "읽는 동안 쓴 말")
            took = time.monotonic() - began
            self.assertTrue(reader.is_alive())
            go.set()
            reader.join(10)
        self.assertLess(took, 2)
        self.assertEqual(self.c.show(self.h)["messages"][-1]["text"], "읽는 동안 쓴 말")

    def test_whether_a_sending_was_saved_waits_for_the_one_being_saved(self):
        once = "ab" * 16
        asked, answer = threading.Event(), []

        def ask():
            asked.set()
            answer.append(self.c.sent(once)["message"]["text"])

        with closing(self.s._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            ident = db.execute("INSERT INTO messages(chat,sender,text,at) VALUES(?,'user','보내는 중',?)", (int(self.h[2:]), self.now)).lastrowid
            db.execute("INSERT INTO said(once,message,ended) VALUES(?,?,'[]')", (once, ident))
            asking = threading.Thread(target=ask)
            asking.start()
            self.assertTrue(asked.wait(5))
            asking.join(0.3)
            self.assertTrue(asking.is_alive())
            db.execute("COMMIT")
            asking.join(10)
        self.assertEqual(answer, ["보내는 중"])


class Taking(unittest.TestCase):
    def go(self, work):
        return asyncio.run(asyncio.wait_for(work, 10))

    def test_one_at_a_time_what_was_opened_first_and_then_in_order(self):
        async def main():
            turns, done, on = Turns(), [], 0

            async def one(name, rank):
                nonlocal on
                async with turns.turn(rank):
                    on += 1
                    self.assertEqual(on, 1)
                    await asyncio.sleep(0.01)
                    on -= 1
                    done.append(name)

            await asyncio.gather(*(one(name, rank) for name, rank in (("a", 2), ("list", 2), ("list 2", 2), ("chat", 0), ("task", 1), ("chat 2", 0))))
            self.assertEqual(done, ["a", "chat", "chat 2", "task", "list", "list 2"])
            self.assertEqual((turns.running, turns.line), (0, {}))

        self.go(main())

    def test_the_list_is_not_kept_out_by_conversations_without_end(self):
        async def main():
            turns, served, others = Turns(patience=5, overdue=0.05), asyncio.Event(), 0

            async def conversations():
                nonlocal others
                while not served.is_set():
                    async with turns.turn(0):
                        others += 1
                        await asyncio.sleep(0.005)

            async def the_list():
                async with turns.turn(2):
                    served.set()

            await asyncio.gather(conversations(), conversations(), the_list())
            self.assertGreater(others, 5)  # they did go first until then
            self.assertEqual((turns.running, turns.line), (0, {}))

        self.go(main())

    def test_none_waits_for_ever_and_nobody_joins_a_full_line(self):
        async def main():
            turns, hold = Turns(patience=0.05, waiting=1), asyncio.Event()

            async def held():
                async with turns.turn():
                    await hold.wait()

            async def late():
                async with turns.turn():
                    self.fail("no turn came")

            first = asyncio.create_task(held())
            await asyncio.sleep(0)
            waiting = asyncio.create_task(late())
            await asyncio.sleep(0)
            with self.assertRaises(Crowded):
                await late()
            with self.assertRaises(Crowded):
                await waiting
            hold.set()
            await first
            async with turns.turn():
                self.assertEqual(turns.running, 1)
            self.assertEqual((turns.running, turns.line), (0, {}))

        self.go(main())

    def test_a_turn_that_fails_or_is_given_up_goes_to_the_next(self):
        async def main():
            turns, got = Turns(), []

            async def one(name, fail=False):
                async with turns.turn():
                    await asyncio.sleep(0.01)
                    if fail:
                        raise KeyError(name)
                    got.append(name)

            tasks = [asyncio.create_task(one(name, name == "breaks")) for name in ("breaks", "leaves", "called and leaves", "stays")]
            await asyncio.sleep(0)
            tasks[1].cancel()
            await asyncio.wait({tasks[0]})
            tasks[2].cancel()  # its turn was just given to it
            await asyncio.gather(*tasks, return_exceptions=True)
            self.assertEqual(got, ["stays"])
            self.assertEqual((turns.running, turns.line), (0, {}))

        self.go(main())


if __name__ == "__main__":
    unittest.main()
