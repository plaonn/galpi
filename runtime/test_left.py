"""What is left of a branch: `left`, the wake for steps left to nobody, and putting away. Made-up conversations only."""

from contextlib import closing
import json
import sqlite3
import unittest

from hooks import Hooks, RETRY
from store import Refused, USER
from test_hooks import URL, KEY, whsec, EVENT
from test_steps import ADD
from test_store import HOUR
from test_inbox_order import QueueCase


class LeftCase(QueueCase):
    def setUp(self):
        super().setUp()
        self.sent = []
        self.h = Hooks(self.s, "https://h.example", self.receive)
        for who in ("elm", "lark"):
            params = {"name": EVENT, "arguments": {}, "delivery": {"mode": "webhook", "url": f"{URL}&w={who}", "secret": whsec(KEY)}}
            self.h.answer(who, {"id": 1, "method": "events/subscribe", "params": params})

    def receive(self, url, body, headers):
        message = json.loads(body)
        if message.get("type") == "verification":
            return 200, json.dumps({"challenge": message["challenge"]}).encode()
        self.sent.append((url.rsplit("=", 1)[1], message["data"]))
        return 200, b""

    def signals(self):
        """(who, reason) of what was told about a branch since the last look."""
        self.sent.clear()
        self.h.deliver()
        return [(who, d["reason"], d["ref"]) for who, d in self.sent if d["ref"].startswith("H-")]

    def due(self, chat=None, who="elm"):
        return [(who, "due", chat or self.branch)]

    def plan(self, *texts, chat=None, **more):
        out = self.change(*(ADD(t, **more) for t in texts), chat=chat)
        return [s["step"] for s in out["steps"] if s["text"] in texts]

    def own(self, step, task, chat=None):
        self.change({"do": "own", "step": step, "task": task}, chat=chat)

    def submit(self, task):
        self.s.done("elm", task, self.s.get(task)["turn"], "completed", "초안", ["파일"], ["표"], "표가 맞으면")

    def accept(self, task):
        self.c.act(task, self.s.get(task)["turn"], "accept")

    def accepted(self, step=None, chat=None, title="초안"):
        task = self.work(title, chat=chat)
        if step:
            self.own(step, task, chat)
        self.submit(task)
        self.accept(task)
        return task

    def orphaned(self):
        first, second = self.plan("초안", "보내기")
        self.accepted(first)
        return first, second

    def status(self, step, status, chat=None):
        self.change({"do": "status", "step": step, "status": status, "evidence": "합성 근거"}, chat=chat)

    def left(self, who="elm", chat=None):
        return self.c.left(who, chat or self.branch)

    def screen(self):
        return [(o["chat"], o["steps"]) for o in self.c.state()["orphans"]]


class Left(LeftCase):
    def whole(self, chat=None):
        out = self.left(chat=chat)
        self.assertEqual(sorted(out), ["later", "mine", "note", "now", "one_step", "user", "version"])
        self.assertIn("실행 허가가 아닙니다", out["note"])
        return tuple(out[k] for k in ("version", "now", "later", "mine", "user", "one_step"))

    def test_01_my_conversation_with_nothing_recorded_has_an_empty_left(self):
        for chat in (self.branch, self.base):
            self.assertEqual(self.whole(chat), (0, [], 0, [], [], []))

    def test_02_the_base_conversation_has_tasks_and_no_steps(self):
        task = self.work(chat=self.base)
        self.assertEqual(self.whole(self.base), (0, [], 0, [task], [], []))

    def test_03_now_is_steps_and_mine_is_tasks(self):
        first, second = self.plan("초안", "보내기")
        task = self.work()
        self.own(first, task)
        version, now, later, mine, user, one_step = self.whole()
        self.assertEqual((now, later, mine, user, one_step), ([first], 1, [task], [], []))
        self.assertEqual(version, self.version())

    def test_04_one_step_is_every_task_with_only_the_default_step_until_amended(self):
        a, b = self.work("가"), self.work("나")
        self.assertEqual((self.whole()[3], self.whole()[5]), ([a, b], [a, b]))
        step = self.c.steps("elm", self.branch)["steps"][0]["step"]
        self.status(step, "doing")
        self.assertEqual((self.whole()[3], self.whole()[5]), ([a, b], [b]))

    def test_05_the_user_has_decisions_questions_and_reviews(self):
        a, b, c = self.work("결정할 일"), self.work("물을 일"), self.work("검수할 일")
        decision = self.c.propose("elm", a, "어느 안?", ["가", "나"], "가", "합성")
        self.c.contact("elm", "question", "확인", "이대로 둘까요?", ref=b)
        self.submit(c)
        mine, user = self.whole()[3:5]
        self.assertEqual(mine, [a, b])
        self.assertEqual(sorted(x[0] for x in user), ["C", "D", "T"], decision)
        self.assertIn(c, user)

    def test_06_another_assistant_reads_nothing_and_gets_the_answer_as_it_was(self):
        self.orphaned()
        self.assertIsNone(self.left("lark"))
        answer = {"ok": 1}
        self.assertIs(self.c.with_left("lark", answer, chat=self.branch), answer)

    def test_07_steps_nobody_took_are_told_after_a_quiet_hour_without_any_acceptance(self):
        self.plan("초안", "보내기")
        self.now += HOUR - 1
        self.assertEqual(self.signals(), [])
        self.now += 1
        self.assertEqual(self.signals(), self.due())

    def test_08_after_an_acceptance_it_is_told_at_once(self):
        self.orphaned()
        self.assertEqual(self.signals(), self.due())

    def test_09_one_signal_one_reminder_and_no_more(self):
        self.orphaned()
        self.assertEqual(self.signals(), self.due())
        self.now += HOUR - 1
        self.assertEqual(self.signals(), [])
        self.now += 1
        self.assertEqual(self.signals(), self.due())
        for _ in range(4):
            self.now += 5 * HOUR
            self.assertEqual(self.signals(), [])

    def test_10_another_acceptance_within_the_hour_is_the_same_signal_and_a_later_one_is_not(self):
        a, b, c = self.plan("초안", "표", "그림", sequence=1)
        self.accepted(a)
        self.assertEqual(self.signals(), self.due())
        self.now += 600
        self.accepted(b, title="표")
        self.assertEqual(self.signals(), [])
        self.status(a, "done")
        self.status(b, "done")
        self.now += 2 * HOUR
        self.accepted(c, title="그림")
        self.assertEqual(self.signals(), self.due())

    def test_11_other_work_questions_and_words_cover_no_sibling_step(self):
        one, two = self.plan("가", "나", sequence=1)
        task = self.work("가")
        self.own(one, task)
        other = self.work("따로 하는 일")
        self.c.propose("elm", other, "어느 안?", ["가", "나"], "가", "합성")
        self.say("어디까지 했어?", chat=self.branch)
        self.now += HOUR
        self.assertIn(self.due()[0], self.signals())
        self.assertEqual(self.c.with_orphans("elm", self.s.inbox("elm"))["orphans"], [{"chat": self.branch, "steps": [two]}])

    def test_12_a_step_whose_own_work_has_a_time_or_is_the_users_waits(self):
        first, _ = self.plan("회신 받기", "보내기")
        task = self.work("회신 기다리기")
        self.own(first, task)
        self.now += 3 * HOUR
        self.assertEqual((self.signals(), self.screen()), ([], []))
        self.submit(task)
        self.now += 3 * HOUR
        self.assertEqual((self.signals(), self.screen()), ([], []))

    def test_13_work_handed_on_that_nobody_took_covers_nothing_and_taken_work_does(self):
        first, _ = self.plan("조사", "정리")
        peer = self.s.create_task("elm", "조사", "g", "d", "lark")["task"]["id"]
        self.change({"do": "link", "step": first, "task": peer})
        self.now += HOUR
        self.assertEqual(self.signals(), self.due())
        self.s.ack("lark", peer, 1, self.at(72))
        self.now += 3 * HOUR
        self.assertEqual((self.signals(), self.screen()), ([], []))

    def test_14_later_steps_wait_for_the_current_ones(self):
        first, _ = self.plan("초안", "보내기")
        task = self.work()
        self.own(first, task)
        self.now += 3 * HOUR
        self.assertEqual(self.signals(), [])

    def test_15_doing_or_giving_up_the_steps_ends_the_signal_and_its_reminder(self):
        first, second = self.orphaned()
        self.assertEqual(self.signals(), self.due())
        self.status(first, "done")
        self.status(second, "dropped")
        self.now += 3 * HOUR
        self.assertEqual((self.signals(), self.screen()), ([], []))

    def test_16_the_full_inbox_names_them_and_marks_nothing(self):
        inbox = lambda: self.c.with_orphans("elm", self.s.inbox("elm"))
        self.assertNotIn("orphans", inbox())
        first, second = self.orphaned()

        def dump():
            with closing(sqlite3.connect(self.path)) as db:
                return list(db.iterdump())

        before = dump()
        out = inbox()
        self.assertEqual(out["orphans"], [{"chat": self.branch, "steps": [first]}])
        self.assertEqual({k: v for k, v in out.items() if k != "orphans"}, self.s.inbox("elm"))
        self.left()
        self.c.state()
        self.assertEqual(dump(), before)

    def test_17_only_the_assistant_is_kept_from_putting_the_branch_away(self):
        self.orphaned()
        with self.assertRaises(Refused):
            self.c.change("elm", self.branch, archived=True)
        self.c.change(USER, self.branch, archived=True)
        self.assertEqual((self.signals(), self.screen()), ([], []))

    def test_18_moving_the_branch_is_not_a_new_signal(self):
        self.orphaned()
        self.assertEqual(self.signals(), self.due())
        parent = self.under(self.base, "다른 곳")
        self.c.move(self.branch, parent, self.base, 0, me="elm")
        self.assertEqual(self.signals(), [])

    def test_19_an_ordinary_answer_is_taken_as_before(self):
        self.orphaned()
        _, message = self.say("고마워", chat=self.branch)
        self.c.reply("elm", self.branch, [message], "네.", "answered")
        self.assertEqual(self.c.read(self.branch)["waiting"], [])

    def test_20_held_is_not_begun(self):
        task = self.work()
        step = lambda: self.c.steps("elm", self.branch)["steps"][0]
        self.assertEqual((step()["status"], step()["begun"]), ("doing", False))
        self.s.note("elm", task, "자료를 열어 봄", evidence=["합성 근거"])
        self.assertTrue(step()["begun"])

    def test_21_the_screen_shows_it_once_both_signals_were_delivered(self):
        self.orphaned()
        self.assertEqual((self.signals(), self.screen()), (self.due(), []))
        self.now += HOUR
        self.assertEqual(self.screen(), [])
        self.assertEqual(self.signals(), self.due())
        self.assertEqual(self.screen(), [(self.branch, 1)])
        self.assertTrue(self.c.state()["orphans"][0]["delivered"])
        self.assertNotIn("steps", [s["kind"] for s in self.c.state()["stalled"]])  # an older page reads `stalled` as messages

    def test_22_without_a_delivery_it_says_so_after_the_same_time(self):
        self.h = None
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM subs")
        self.orphaned()
        self.now += 2 * HOUR - 1
        self.assertEqual(self.screen(), [])
        self.now += 1
        self.assertEqual(self.screen(), [(self.branch, 1)])
        self.assertFalse(self.c.state()["orphans"][0]["delivered"])

    def both_signals(self, *statuses):
        """The signal and its reminder, the receiver answering with these in turn; then what the screen says of delivery."""
        self.orphaned()
        answers = list(statuses)
        self.h.post = lambda url, body, headers: (answers.pop(0) if len(answers) > 1 else answers[0], b"")
        for wait in (0, *RETRY, HOUR, *RETRY):
            self.now += wait
            self.h.deliver()
        return [o["delivered"] for o in self.c.state()["orphans"]]

    def test_23_only_a_receiver_that_took_both_counts_as_delivered(self):
        self.assertEqual(self.both_signals(200), [True])

    def test_24_a_refusal_as_gone_is_not_a_delivery(self):
        self.assertEqual(self.both_signals(410), [False])

    def test_25_a_refusal_as_too_large_is_not_a_delivery(self):
        self.assertEqual(self.both_signals(413), [False])

    def test_26_every_try_failing_is_not_a_delivery(self):
        self.assertEqual(self.both_signals(500), [False])

    def test_27_taken_after_a_retry_is_a_delivery(self):
        self.assertEqual(self.both_signals(500, 200), [True])

    def test_28_a_reminder_refused_after_a_taken_signal_is_one_delivery_only(self):
        self.assertEqual(self.both_signals(200, 410), [False])

    def test_29_a_retry_that_was_disarmed_is_not_a_delivery_and_nothing_is_sent_twice(self):
        self.orphaned()
        self.h.post = lambda url, body, headers: (500, b"")
        self.h.deliver()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE outbox SET due=NULL")  # what a restore does to what was waiting
        self.h.post = self.receive
        self.now += HOUR
        self.h.deliver()  # the end is noticed
        self.now += HOUR
        self.assertEqual(self.signals(), self.due())
        self.assertEqual([o["delivered"] for o in self.c.state()["orphans"]], [False])
        self.now += 5 * HOUR
        self.assertEqual(self.signals(), [])

    def test_30_a_question_about_a_steps_own_work_covers_that_step_and_no_other(self):
        one, two = self.plan("가", "나", sequence=1)
        peer = self.s.create_task("elm", "가", "g", "d", "lark")["task"]["id"]
        self.change({"do": "link", "step": one, "task": peer})
        uncovered = lambda: [o["steps"] for o in self.c.with_orphans("elm", self.s.inbox("elm")).get("orphans", [])]
        self.now += HOUR
        self.assertEqual(uncovered(), [[one, two]])
        self.s.contact_user("lark", "question", "확인", "어느 쪽인가요?", ref=peer)
        self.assertEqual(uncovered(), [[two]])

    def receipts(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [db.execute(f"SELECT tries,received_at IS NOT NULL FROM {table} ORDER BY at").fetchall() for table in ("outbox", "reminders")]

    def test_31_a_receipt_is_a_time_of_its_own_and_tries_stay_a_count(self):
        self.assertEqual(self.both_signals(500, 200), [True])
        self.assertEqual(self.receipts(), [[(2, 1)], [(1, 1)]])

    def test_32_a_refusal_leaves_the_count_and_no_receipt(self):
        self.assertEqual(self.both_signals(410), [False])
        self.assertEqual(self.receipts(), [[(1, 0)], [(1, 0)]])

    def test_33_rows_from_before_the_column_are_not_known_and_are_not_filled_in(self):
        self.assertEqual(self.both_signals(200), [True])
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("outbox", "reminders"):
                db.execute(f"ALTER TABLE {table} DROP COLUMN received_at")
        self.assertEqual([o["delivered"] for o in self.c.state()["orphans"]], [False])  # read before any sender adds it
        Hooks(self.s, "https://h.example", self.receive)
        self.assertEqual(self.receipts(), [[(1, 0)], [(1, 0)]])
        self.assertEqual([o["delivered"] for o in self.c.state()["orphans"]], [False])


if __name__ == "__main__":
    unittest.main()
