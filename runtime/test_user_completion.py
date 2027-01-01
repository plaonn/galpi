"""Synthetic tests for explicit user completion, separate from legacy archive."""

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from store import Refused, USER
from test_chat import ChatCase


class UserCompletion(ChatCase):
    def setUp(self):
        super().setUp()
        self.branch = self.c.start("elm", "합성 요청")["id"]

    def state(self):
        return self.c.completion_state(self.branch)

    def test_complete_resume_and_stale_undo(self):
        self.assertEqual(self.state(), {"completed": False, "version": 0, "at": None})
        first = self.c.set_completion(USER, self.branch, True, 0)
        self.assertTrue(first["completed"])
        self.assertGreater(first["version"], 0)
        self.assertIsNotNone(first["at"])
        resumed = self.c.set_completion(USER, self.branch, False, first["version"])
        second = self.c.set_completion(USER, self.branch, True, resumed["version"])
        self.refused("바뀌", self.c.set_completion, USER, self.branch, False, first["version"])
        self.assertEqual(self.state(), second)

    def test_assistant_cannot_complete_or_resume(self):
        self.refused("사용자", self.c.set_completion, "elm", self.branch, True, 0)
        done = self.c.set_completion(USER, self.branch, True, 0)
        self.refused("사용자", self.c.set_completion, "elm", self.branch, False, done["version"])
        self.assertEqual(self.state(), done)

    def test_two_tabs_cannot_both_change_the_same_version(self):
        barrier = Barrier(2)

        def attempt():
            barrier.wait()
            try:
                return self.c.set_completion(USER, self.branch, True, 0)
            except Refused:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertTrue(self.state()["completed"])

    def test_unanswered_and_active_work_are_not_modified(self):
        message = self.c.read(self.branch)["waiting"][0]["id"]
        task = self.c.reply("elm", self.branch, [message], "맡을게요", "taking", "합성 작업", "끝", self.at(3))["task"]["id"]
        self.c.say(self.branch, "답을 기다리는 합성 메시지")
        with closing(self.s._connect()) as db:
            before = {t: list(map(tuple, db.execute(f"SELECT * FROM {t}"))) for t in ("messages", "tasks", "contacts", "decisions")}
        done = self.c.set_completion(USER, self.branch, True, 0)
        self.assertTrue(done["completed"])
        self.assertEqual(self.s.get(task)["state"], "open")
        self.assertTrue(self.c.read(self.branch)["waiting"])
        with closing(self.s._connect()) as db:
            self.assertEqual(before, {t: list(map(tuple, db.execute(f"SELECT * FROM {t}"))) for t in before})

    def test_legacy_archive_is_not_completion_and_records_are_untouched(self):
        self.c.change(USER, self.branch, archived=True, anyway=True,
                      unanswered=[m["id"] for m in self.c.read(self.branch)["waiting"]])
        with closing(self.s._connect()) as db:
            before = {t: list(map(tuple, db.execute(f"SELECT * FROM {t}"))) for t in ("chats", "messages", "tasks", "contacts", "decisions")}
        self.assertEqual(self.state(), {"completed": False, "version": 0, "at": None})
        self.c.set_completion(USER, self.branch, True, 0)
        with closing(self.s._connect()) as db:
            after = {t: list(map(tuple, db.execute(f"SELECT * FROM {t}"))) for t in before}
        self.assertEqual(before, after)
