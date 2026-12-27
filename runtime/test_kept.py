"""The list is made once for all who ask while it is still so, and never told when it is not. Everything here is made up."""

from datetime import datetime, timedelta
import json
import random
import unittest

from kept import Kept
from store import KST, REPLY_STALL, RESULT_WINDOW, UNACKED_STALL
from test_cards import CardCase
from test_store import HOUR


def told(state):
    return json.dumps({k: v for k, v in state.items() if k != "now"}, ensure_ascii=False, sort_keys=True)


class Until(CardCase):
    def test_nothing_is_told_differently_before_the_moment_it_names(self):
        rnd, tasks = random.Random(20261227), []
        edges = [REPLY_STALL, UNACKED_STALL, RESULT_WINDOW, 1200, HOUR, 0]
        for n in range(45):
            kind = rnd.choice(("task", "words", "give", "done", "watch", "ask"))
            self.c.say(self.h, f"말 {n}", cards=[])
            asked = self.c.read(self.h, me="elm")["waiting"][-1]["id"]
            later = lambda least: datetime.fromtimestamp(self.now + rnd.randrange(least, 90), KST) + timedelta(seconds=rnd.choice(edges))
            if kind == "task":
                tasks.append(self.c.reply("elm", self.h, [asked], "네", "taking", f"일 {n}", "끝", later(1))["task"]["id"])
            elif kind == "give":
                self.c.give("elm", f"맡김 {n}", f"맡긴 일 {n}")
            elif kind == "done" and tasks:
                self.c.done("elm", tasks.pop(0), 1, "completed", "결과", ["근거"])
            elif kind == "watch":
                self.s.start_watch("elm", f"추적 {n}", f"대상 {n}", "변경", 10, later(1) + timedelta(hours=1), 20)
            elif kind == "ask":
                self.s.create_task("elm", f"부탁 {n}", "목적", "기준", "lark", False)
            # to just before something that was put down becomes late, ends or goes away
            self.now += rnd.choice((1, 20, 60, *(e - rnd.randrange(0, 50) for e in edges if e)))
            self.c.state()  # what is due is settled first
            first = self.c.state()
            start, end, first = self.now, first.holds, told(first)
            self.assertTrue(start < end <= start + 60)
            with self.subTest(n=n, kind=kind):
                for self.now in {start, end - 1, *(rnd.randrange(start, end) for _ in range(6))}:
                    self.assertEqual(told(self.c.state()), first, (start, self.now, end))
            self.now = start

    def test_each_thing_that_turns_late_is_named_to_the_second(self):
        holds = lambda: self.c.state().holds
        minute = lambda: (self.now // 60 + 1) * 60
        self.assertEqual(holds(), minute())
        self.now = minute()  # on a whole minute, so that the next one is far enough
        self.c.say(self.h, "답을 기다리는 말")
        self.now += REPLY_STALL - 10
        self.assertEqual(holds(), min(minute(), self.now + 11))
        was = told(self.c.state())
        self.now += 11
        self.assertNotEqual(told(self.c.state()), was)

    def test_what_nobody_took_and_what_goes_out_of_the_list_are_named_to_the_second(self):
        task = self.c.give("elm", "맡김", "맡긴 일")["task"]
        for wait, late in ((REPLY_STALL, 1), (RESULT_WINDOW, 0)):
            with self.subTest(wait=wait):
                began = self.now
                self.now = began + wait + late - 1
                self.now += 0 if self.now % 60 != 59 else -1  # so that it is not the minute alone that ends here
                left = began + wait + late - self.now
                first = self.c.state()
                self.assertEqual(first.holds, self.now + left)
                self.now += left
                self.assertNotEqual(told(self.c.state()), told(first))
            if not late:
                break
            self.c.done("elm", task, 1, "completed", "결과", ["근거"])
            if self.s.get(task)["state"] != "closed":
                self.c.act(task, 2, "accept")

    def test_the_keeper_gives_only_what_is_still_so(self):
        clock = [0.0]
        kept = Kept(10, lambda: clock[0])
        self.assertIsNone(kept.get("a.1", {"elm"}, 5))
        kept.put("a.1", {"elm"}, 60, {"x": 1})
        self.assertEqual(kept.get("a.1", {"elm"}, 59), ("a.1", {"x": 1}))
        for version, members, now in (("a.2", {"elm"}, 59), ("b.1", {"elm"}, 59), ("a.1", {"elm", "lark"}, 59), ("a.1", {"elm"}, 60)):
            self.assertIsNone(kept.get(version, members, now), (version, members, now))
        clock[0] = 10
        self.assertIsNone(kept.get("a.1", {"elm"}, 59))


if __name__ == "__main__":
    unittest.main()
