"""Synthetic tests for explicit user completion, separate from legacy archive."""

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Barrier

from store import Refused, USER
from test_chat import ChatCase
from test_store import HOUR


class UserCompletion(ChatCase):
    def setUp(self):
        super().setUp()
        self.branch = self.c.start("elm", "합성 요청")["id"]

    def state(self):
        return self.c.completion_state(self.branch)

    def work(self):
        message = self.c.read(self.branch)["waiting"][0]["id"]
        return self.c.reply("elm", self.branch, [message], "맡을게요", "taking", "합성 작업", "끝", self.at(3))["task"]["id"]

    def test_complete_resume_and_stale_undo(self):
        self.assertEqual(self.state(), {"completed": False, "version": 0, "at": None})
        first = self.c.set_completion(USER, self.branch, True, 0)
        self.assertTrue(first["completed"])
        self.assertGreater(first["version"], 0)
        self.assertIsNotNone(first["at"])
        with closing(self.s._connect()) as db:
            event = db.execute("SELECT actor,action,at,data FROM events WHERE id=?", (first["version"],)).fetchone()
        self.assertEqual((event["actor"], event["action"], event["at"], json.loads(event["data"])["previous"]),
                         (USER, "사용자 갈래 완료", first["at"], 0))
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
        legacy = self.state()
        self.assertFalse(legacy["completed"])
        self.assertIsNone(legacy["at"])
        self.c.set_completion(USER, self.branch, True, legacy["version"])
        with closing(self.s._connect()) as db:
            after = {t: list(map(tuple, db.execute(f"SELECT * FROM {t}"))) for t in before}
        self.assertEqual(before, after)

    def test_archive_from_an_older_store_is_not_a_user_completion(self):
        with closing(self.s._connect()) as db:
            db.execute("UPDATE chats SET archived_at=? WHERE id=?", (self.now, int(self.branch[2:])))
            db.commit()
        self.assertEqual(self.state(), {"completed": False, "version": 0, "at": None})
        shown = self.c.show(self.branch)["chat"]
        self.assertTrue(shown["archived"])
        self.assertFalse(shown["completion"]["completed"])
        self.assertEqual([m["text"] for m in self.c.completion_preview(self.branch)["waiting"]], ["합성 요청"])

    def test_new_question_and_result_reopen_with_a_new_version(self):
        task = self.work()
        done = self.c.set_completion(USER, self.branch, True, 0)
        question = self.c.contact("elm", "question", "공개 여부", "공개해도 될까요?", task, asks="permission")["contact"]
        resumed = self.state()
        self.assertFalse(resumed["completed"])
        self.assertGreater(resumed["version"], done["version"])
        self.assertEqual(self.s.get(question)["status"], "open")
        self.refused("바뀌", self.c.set_completion, USER, self.branch, False, done["version"])

    def test_result_reopens_and_pending_review_survives_later_completion(self):
        task = self.work()
        self.classify(task, "hold")
        first = self.c.set_completion(USER, self.branch, True, 0)
        self.c.done("elm", task, 1, "completed", "합성 결과", ["합성 근거"])
        resumed = self.state()
        self.assertFalse(resumed["completed"])
        self.assertGreater(resumed["version"], first["version"])
        before = self.c.task(task)
        self.assertEqual(before["view"], "review")
        self.c.set_completion(USER, self.branch, True, resumed["version"])
        after = self.c.task(task)
        self.assertEqual((after["view"], after["state"]), (before["view"], before["state"]))
        self.assertTrue(any(x.get("task", {}).get("id") == task for x in self.c.state()["mine"]))

    def test_completion_does_not_choose_a_permission_decision(self):
        task = self.work()
        decision = self.c.propose("elm", task, "합성 권한", ["허용", "거절"], "", "합성 확인", "permission", effects=["grant", "deny"])["decision"]["id"]
        before = next(d for d in self.c.about(task)["decisions"] if d["id"] == decision)
        self.assertEqual(before["status"], "open")
        self.c.set_completion(USER, self.branch, True, 0)
        after = next(d for d in self.c.about(task)["decisions"] if d["id"] == decision)
        self.assertEqual(after, before)
        self.assertTrue(any(item.get("kind") == "decision" for item in self.c.state()["mine"]))

    def test_completion_does_not_reconcile_an_unrelated_task(self):
        task = self.work()
        with closing(self.s._connect()) as db:
            db.execute("UPDATE tasks SET worker='lark' WHERE id=?", (int(task[2:]),))
            db.commit()
            before = tuple(db.execute("SELECT * FROM tasks WHERE id=?", (int(task[2:]),)).fetchone())
        preview = self.c.completion_preview(self.branch)
        self.c.set_completion(USER, self.branch, True, preview["completion"]["version"], preview["witness"])
        with closing(self.s._connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT * FROM tasks WHERE id=?", (int(task[2:]),)).fetchone()), before)

    def test_completion_does_not_settle_an_overdue_watch(self):
        self.s.start_watch("elm", "합성 추적", "합성 대상", "변화", 60, self.at(1))
        self.now += 2 * HOUR
        def records(db, now):
            return {t: list(map(tuple, db.execute(f"SELECT * FROM {t} ORDER BY id"))) for t in ("runs", "watches", "tasks")}
        before = self.s._look(records)
        self.c.set_completion(USER, self.branch, True, 0)
        self.assertEqual(self.s._look(records), before)
        self.s._run(lambda db, now: None)  # negative control: normal writes settle the overdue run
        self.assertNotEqual(self.s._look(records), before)

    def test_assistant_archive_denied_but_title_change_allowed(self):
        self.refused("사용자만", self.c.change, "elm", self.branch, archived=True)
        self.refused("사용자만", self.c.change, "elm", self.branch, archived=False)
        self.assertEqual(self.c.change("elm", self.branch, title="합성 새 제목")["title"], "합성 새 제목")

    def test_unrelated_activity_does_not_invalidate_preview(self):
        preview = self.c.completion_preview(self.branch)
        other = self.c.start("elm", "다른 합성 요청")["id"]
        self.c.set_completion(USER, other, True, 0)
        done = self.c.set_completion(USER, self.branch, True, preview["completion"]["version"], preview["witness"])
        self.assertTrue(done["completed"])

    def test_registration_change_invalidates_preview(self):
        original = self.s.members
        self.s.members = lambda: {"lark"}
        preview = self.c.completion_preview(self.branch)
        self.s.members = original
        self.refused("새 소식", self.c.set_completion, USER, self.branch, True, preview["completion"]["version"], preview["witness"])

    def test_question_after_preview_invalidates_confirmation(self):
        task = self.work()
        preview = self.c.completion_preview(self.branch)
        self.c.contact("elm", "question", "합성 질문", "답해 주세요", task, asks="answer")
        self.refused("새 소식", self.c.set_completion, USER, self.branch, True,
                     preview["completion"]["version"], preview["witness"])
        self.assertFalse(self.state()["completed"])

    def test_completion_and_arrival_advance_conversation_signal(self):
        ident = int(self.branch[2:])
        self.c.show(self.branch)
        before = self.c.view_signals([ident])[self.branch]
        self.c.set_completion(USER, self.branch, True, 0)
        after = self.c.view_signals([ident])[self.branch]
        self.assertNotEqual(before, after)
        self.c.show(self.branch)
        self.c.say(self.branch, "합성 새 말")
        self.assertNotEqual(after, self.c.view_signals([ident])[self.branch])

    def test_legacy_archive_cycle_invalidates_stale_completion_undo(self):
        message = self.c.read(self.branch)["waiting"][0]["id"]
        done = self.c.set_completion(USER, self.branch, True, 0)
        archive = self.c.change(USER, self.branch, archived=True, unanswered=[message], seen=message)
        self.c.change(USER, self.branch, archived=False, put_away=archive["put_away"])
        self.assertTrue(self.state()["completed"])
        self.refused("바뀌", self.c.set_completion, USER, self.branch, False, done["version"])

    def test_resume_clears_concurrent_legacy_archive_with_current_version(self):
        message = self.c.read(self.branch)["waiting"][0]["id"]
        done = self.c.set_completion(USER, self.branch, True, 0)
        self.c.change(USER, self.branch, archived=True, unanswered=[message], seen=message)
        current = self.state()
        self.refused("바뀌", self.c.set_completion, USER, self.branch, False, done["version"])
        resumed = self.c.set_completion(USER, self.branch, False, current["version"])
        self.assertFalse(resumed["completed"])
        self.assertFalse(self.c.show(self.branch)["chat"]["archived"])
        self.assertEqual(self.c.read(self.branch)["waiting"][0]["id"], message)

    def test_project_lists_completion_as_past_without_changing_archive(self):
        project = self.c.project("elm", "합성 프로젝트")["id"]
        branch = self.c.start("elm", "합성 일", project=project)["id"]
        project_view = lambda: next(p for p in self.c.state()["projects"] if p["id"] == project)
        self.assertIn(branch, project_view()["open"])
        done = self.c.set_completion(USER, branch, True, 0)
        self.assertIn(branch, project_view()["past"])
        self.assertFalse(self.c.show(branch)["chat"]["archived"])
        self.c.set_completion(USER, branch, False, done["version"])
        self.assertIn(branch, project_view()["open"])

    def test_completed_branch_below_is_not_counted_as_open(self):
        child = self.c.start("elm", "하위 합성 요청", parent=self.branch)["id"]
        self.assertEqual(self.c.completion_preview(self.branch)["below"], 1)
        self.c.set_completion(USER, child, True, 0)
        self.assertEqual(self.c.completion_preview(self.branch)["below"], 0)

    def test_open_branch_under_a_completed_one_still_counts(self):
        child = self.c.start("elm", "하위 합성 요청", parent=self.branch)["id"]
        self.c.start("elm", "손자 합성 요청", parent=child)
        self.c.set_completion(USER, child, True, 0)
        self.assertEqual(self.c.completion_preview(self.branch)["below"], 1)

    def test_nothing_new_is_placed_below_or_into_a_completed_branch(self):
        task = self.work()
        other = self.c.start("elm", "다른 합성 요청")["id"]
        done = self.c.set_completion(USER, other, True, 0)
        mine = next(c for c in self.c.state()["chats"] if c["id"] == self.branch)
        self.refused("완료한", self.c.move, self.branch, other, mine["parent"], 0)
        self.refused("완료한", self.c.shift, task, other, self.branch, 1, 0)
        self.refused("완료한", self.c.start, "elm", "아래 합성 요청", parent=other)
        self.assertEqual(self.state()["completed"], False)
        self.assertEqual(self.c.completion_state(other), done)

    def test_completed_destination_refuses_new_work_and_standing(self):
        message = self.c.read(self.branch)["waiting"][0]["id"]
        destination = self.c.start("elm", "합성 목적지", message=message)["id"]
        done = self.c.set_completion(USER, destination, True, 0)
        self.refused("완료한", self.c.reply, "elm", self.branch, [message], "맡을게요", "taking",
                     "합성 작업", "끝", self.at(3), destination=destination)
        self.refused("완료한", self.c.register, "elm", [message], "합성 작업", "목적", "끝", "elm",
                     next_check=self.at(3), destination=destination)
        self.refused("완료한", self.c.standing_create, USER, destination, "합성 역할", "합성 설명", user_direct=True)
        self.assertEqual(self.c.completion_state(destination), done)
        self.assertEqual(self.c.read(self.branch)["waiting"][0]["id"], message)
        self.c.set_completion(USER, destination, False, done["version"])
        self.assertTrue(self.c.register("elm", [message], "합성 작업", "목적", "끝", "elm",
                                        next_check=self.at(3), destination=destination)["created"])

    def test_new_archive_contracts_are_refused(self):
        message = self.c.read(self.branch)["waiting"][0]["id"]
        self.refused("responsibility", self.c.reply, "elm", self.branch, [message], "보관할게요", "answered",
                     contract={"v": 1, "responsibility": "archive"})
        self.refused("responsibility", self.c.contact, "elm", "notice", "합성", "보관할게요",
                     chat=self.branch, contract={"v": 1, "responsibility": "archive"})

    def test_completed_branch_refuses_standing_conversion(self):
        task = self.work()
        done = self.c.set_completion(USER, self.branch, True, 0)
        self.refused("완료한", self.c.standing_convert, USER, task, 1, user_direct=True)
        self.assertEqual(self.c.completion_state(self.branch), done)
        self.assertEqual(self.s.get(task)["state"], "open")

    def test_result_of_a_task_without_a_conversation_can_still_be_handed_in(self):
        def unplaced():  # a record from before tasks had a conversation
            task = self.s.create_task("lark", "미배치 합성 작업", "끝", "결과", "elm", review=True)["task"]["id"]
            with closing(self.s._connect()) as db:
                db.execute("UPDATE tasks SET requester=? WHERE id=?", (USER, int(task[2:])))
                db.commit()
            return task

        old, held, plain = unplaced(), unplaced(), unplaced()
        self.c.act(held, 1, "review_term", term="hold")  # the user's button: they judge this one
        for out in (self.handed_in("elm", old, 1, "completed", "합성 결과", ["합성 근거"]),  # as records already hold it
                    self.c.done("elm", held, 1, "completed", "합성 결과", ["합성 근거"])):
            self.assertEqual((out["task"]["holder"], out["task"]["state"]), (USER, "open"))
        out = self.c.done("elm", plain, 1, "completed", "합성 결과", ["합성 근거"])
        self.assertEqual(out["task"]["result"], "completed")  # told, in the conversation such work is read in
        self.assertEqual(self.c.show(self.home["elm"])["messages"][-1]["id"], out["message"])

    def test_screen_script_still_starts_in_strict_mode(self):
        lines = (Path(__file__).parent / "ui" / "ui.js").read_text().splitlines()
        first = next(line for line in lines if line.strip() and not line.startswith("//"))
        self.assertEqual(first, '"use strict";')
