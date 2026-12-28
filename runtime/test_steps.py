"""The list of steps of a branch (steps.py). Made-up conversations only."""

from contextlib import closing
import sqlite3
import threading
import unittest

from chat import Chats
from store import Refused, USER
from test_chat import ChatCase

ADD = lambda text, **more: {"do": "add", "text": text, **more}


class StepCase(ChatCase):
    def setUp(self):
        super().setUp()
        self.branch = self.open("여행 준비")

    def open(self, title, who="elm"):
        return self.c.open(who, title)["id"]

    def change(self, *changes, chat=None, who="elm", version=None, reason="계획 정리"):
        chat = chat or self.branch
        version = self.version(chat, who) if version is None else version
        return self.c.change_steps(who, chat, version, reason, list(changes))

    def version(self, chat=None, who="elm"):
        return self.c.steps(who, chat or self.branch)["version"]

    def texts(self, out):
        return [s["text"] for s in out["steps"]]

    def statuses(self, out):
        return [s["status"] for s in out["steps"]]

    def row(self, chat=None):
        return next(c for c in self.c.state()["chats"] if c["id"] == (chat or self.branch))

    def rows(self, sql, *args):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, args)]

    def work(self, title="숙소 예약", chat=None, who="elm"):
        """A task of the assistant that belongs to a conversation, asked for there by the user."""
        chat = chat or self.branch
        _, m = self.say(f"{title} 해 줘", who, chat)
        return self.c.reply(who, chat, [m], "맡을게요.", "taking", title, "끝냄", self.at(48))["task"]["id"]


class Listing(StepCase):
    def test_no_list_is_not_an_empty_list(self):
        self.assertEqual(self.c.steps("elm", self.branch), {"chat": self.branch, "version": 0, "exists": False})
        self.assertNotIn("steps", self.c.read(self.branch, me="elm"))
        self.assertNotIn("steps", self.c.show(self.branch))
        self.assertNotIn("steps", self.row())
        out = self.change(ADD("표 사기"))
        out = self.change({"do": "remove", "step": out["steps"][0]["step"]}, reason="안 가기로 함")
        self.assertEqual((out["exists"], out["state"], out["steps"], out["counts"]), (True, "none", [], {"doing": 0, "remaining": 0, "done": 0}))
        self.assertEqual(self.row()["steps"], {"state": "none", "doing": 0, "remaining": 0, "done": 0})
        self.assertEqual([(r["text"], r["reason"]) for r in out["removed"]], [("표 사기", "안 가기로 함")])

    def test_order_insert_and_move(self):
        out = self.change(ADD("가"), ADD("다"))
        first, last = (s["step"] for s in out["steps"])
        out = self.change(ADD("나", after=first), ADD("처음", after=0))
        self.assertEqual((self.texts(out), out["version"]), (["처음", "가", "나", "다"], 2))
        out = self.change({"do": "move", "step": last, "after": 0})
        self.assertEqual(self.texts(out), ["다", "처음", "가", "나"])
        self.assertFalse(self.change({"do": "move", "step": last, "after": 0})["changed"])  # where it is already
        for after in (last, 999):
            self.refused("after", self.change, {"do": "move", "step": last, "after": after})
        self.assertEqual(self.version(), 3)

    def test_doing_and_done_say_what_was_really_begun_or_done(self):
        step = self.change(ADD("표 사기"))["steps"][0]["step"]
        for status in ("doing", "done"):
            self.refused("evidence", self.change, {"do": "status", "step": step, "status": status})
            self.refused("evidence", self.change, {"do": "status", "step": step, "status": status, "evidence": "  "})
            self.refused("evidence", self.change, ADD("다른 것", status=status))
        out = self.change({"do": "status", "step": step, "status": "doing", "evidence": "예매 화면을 엶"})
        self.assertEqual((out["state"], out["steps"][0]["evidence"]), ("doing", "예매 화면을 엶"))
        out = self.change({"do": "status", "step": step, "status": "done", "evidence": "예매 번호를 받음"})
        self.assertEqual((out["state"], self.statuses(out)), ("none", ["done"]))
        out = self.change({"do": "status", "step": step, "status": "todo"}, reason="예약이 취소됨")
        self.assertEqual((out["state"], self.statuses(out)), ("remaining", ["todo"]))
        self.assertNotIn("evidence", out["steps"][0])

    def test_what_a_change_would_pass_over_is_refused_and_nothing_of_the_call_stays(self):
        step = self.change(ADD("표 사기"))["steps"][0]["step"]
        for bad in ({"do": "edit", "step": step, "text": "새", "status": "done"}, {"do": "remove", "step": step, "text": "x"}, {"do": "edit", "step": step},
                    {"do": "move", "step": step}, {"do": "nope"}, ADD(""), ADD("  "), ADD("가" * 201), {"do": "edit", "step": 999, "text": "새"}):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                self.change(ADD("앞의 것"), bad)
        self.assertEqual(self.texts(self.c.steps("elm", self.branch)), ["표 사기"])
        self.refused("이유", self.change, ADD("x"), reason=" ")
        self.refused("비밀번호", self.change, ADD("AKIA" + "A" * 16))
        self.refused("1~30", self.change)
        self.refused("1~30", self.change, *[ADD(str(i)) for i in range(31)])
        self.assertEqual(self.version(), 1)

    def test_one_line_each(self):
        self.assertEqual(self.texts(self.change(ADD("  표를\n  산다  "))), ["표를 산다"])

    def test_who_when_why_and_what_was_there_before_stay(self):
        step = self.change(ADD("표 사기"))["steps"][0]["step"]
        self.now += 60
        self.change({"do": "edit", "step": step, "text": "기차표 사기"}, reason="교통편을 정함")
        log = self.rows("SELECT * FROM step_log ORDER BY id")
        self.assertEqual([(r["actor"], r["action"], r["reason"], r["version"]) for r in log], [("elm", "add", "계획 정리", 1), ("elm", "edit", "교통편을 정함", 2)])
        self.assertEqual((log[1]["was"], log[1]["now"], log[1]["at"] - log[0]["at"]), ('{"text": "표 사기"}', '{"text": "기차표 사기"}', 60))
        for sql in ("UPDATE step_log SET reason='x'", "DELETE FROM step_log"):
            with self.subTest(sql), self.assertRaises(sqlite3.IntegrityError), closing(sqlite3.connect(self.path)) as db:
                db.execute(sql)

    def test_a_stale_version_is_refused_and_the_same_call_again_counts_once(self):
        first = self.change(ADD("표 사기"), version=0)
        again = self.change(ADD("표 사기"), version=0)
        self.assertEqual((first["changed"], again["changed"], again["version"], self.texts(again)), (True, False, 1, ["표 사기"]))
        self.refused("version 1", self.change, ADD("숙소"), version=0)
        self.change(ADD("숙소"), version=1)
        self.refused("version 2", self.change, ADD("표 사기"), version=0)  # something came in between: read again
        self.refused("version 2", self.change, ADD("x"), version=7)
        self.assertEqual(self.texts(self.c.steps("elm", self.branch)), ["표 사기", "숙소"])

    def test_two_at_once_with_the_same_version_only_one_is_taken(self):
        self.change(ADD("처음"))
        start, out = threading.Barrier(6), []

        def add(i):
            start.wait()
            try:
                out.append(self.c.change_steps("elm", self.branch, 1, "동시에", [ADD(f"걸음 {i}")])["changed"])
            except Refused:
                out.append(None)

        threads = [threading.Thread(target=add, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(out, key=str), [None] * 5 + [True])
        self.assertEqual(len(self.c.steps("elm", self.branch)["steps"]), 2)


class Whose(StepCase):
    def test_only_the_assistant_of_the_branch_writes_or_reads_it(self):
        self.change(ADD("표 사기"))
        for who in ("lark", "spruce", USER):
            with self.subTest(who):
                self.refused("elm의 대화", self.c.change_steps, who, self.branch, 1, "r", [ADD("x")])
                self.refused("elm의 대화", self.c.steps, who, self.branch)
        self.refused("내 대화가 아닙니다", self.c.read, self.branch, me="lark")
        self.assertNotIn("steps", self.c.read(self.branch))
        self.assertEqual(self.version(), 1)

    def test_the_walk_of_a_row_is_over_every_live_step_as_the_list_says_it(self):
        self.assertNotIn("walk", self.row())  # no list
        step = self.change(ADD("표 사기"))["steps"][0]["step"]
        for status, walk in (("todo", "todo"), ("doing", "doing"), ("done", "done")):
            if status != "todo":
                self.change({"do": "status", "step": step, "status": status, "evidence": "확인"})
            self.assertEqual(self.row()["walk"], walk)
        self.change({"do": "remove", "step": step})
        self.assertNotIn("walk", self.row())  # a list with nothing left on it
        self.assertNotIn("walk", self.row(self.home["elm"]))

    def test_the_base_conversation_has_none(self):
        self.refused("기본 대화", self.c.change_steps, "elm", self.home["elm"], 0, "r", [ADD("x")])

    def test_writing_it_says_nothing_asks_nothing_and_makes_no_work(self):
        _, m = self.say("표 알아봐 줘", "elm", self.branch)
        count = lambda: {t: len(self.rows(f"SELECT * FROM {t}")) for t in ("messages", "tasks", "events", "contacts", "decisions", "reads")}
        before, waiting, row = count(), self.c.waiting("elm"), self.row()
        self.change(ADD("표 사기", status="doing", evidence="예매 화면을 엶"))
        self.assertEqual((count(), self.c.waiting("elm")), (before, waiting))
        after = self.row()
        self.assertEqual({k: v for k, v in after.items() if k not in ("steps", "walk")}, row)  # unread, turns, active and the rest are as they were
        self.assertEqual(self.c.state()["stalled"], [])

    def test_editing_a_branch_put_away_does_not_bring_it_back(self):
        self.change(ADD("표 사기"))
        self.c.change(USER, self.branch, archived=True)
        out = self.change(ADD("숙소"))
        self.assertTrue(out["changed"])
        self.assertTrue(self.row()["archived"])


class Carried(StepCase):
    def test_it_goes_where_the_branch_goes_and_no_branch_below_has_it(self):
        self.change(ADD("표 사기"))
        _, m = self.say("더 자세히", "elm", self.branch)
        child = self.c.open("elm", "세부", message=m)["id"]
        self.assertEqual(self.c.steps("elm", child)["exists"], False)
        other = self.open("다른 일")
        self.c.move(self.branch, other, self.home["elm"], 0)
        self.assertEqual((self.texts(self.c.steps("elm", self.branch)), self.c.steps("elm", other)["exists"]), (["표 사기"], False))
        self.assertEqual(self.row()["parent"], other)

    def test_it_goes_to_another_assistant_only_with_a_branch_that_goes(self):
        chat = self.c.start("elm", "예약해 줘")["id"]  # nothing but this request, so the branch goes where the work goes
        task = self.c.reply("elm", chat, [self.c.read(chat)["waiting"][0]["id"]], "맡을게요", "taking", "예약", "끝", self.at(3))["task"]["id"]
        self.change(ADD("예약", task=task), ADD("확인"), chat=chat)
        self.c.act(task, 1, "move", to="lark")
        self.assertEqual((self.row(chat)["who"], self.texts(self.c.steps("lark", chat))), ("lark", ["예약", "예약", "확인"]))
        self.refused("lark의 대화", self.c.steps, "elm", chat)
        self.change({"do": "remove", "step": self.c.steps("lark", chat)["steps"][-1]["step"]}, chat=chat, who="lark")
        self.assertEqual([r["actor"] for r in self.rows("SELECT actor FROM step_log ORDER BY id")], ["system", "elm", "elm", "lark"])
        self.say("다른 얘기", "elm", self.branch)  # a branch with other things in it stays, and so does its list
        kept = self.work("남는 갈래의 일")
        self.change(ADD("남는 것", task=kept))
        self.c.act(kept, 1, "move", to="lark")
        self.assertEqual((self.row()["who"], self.texts(self.c.steps("elm", self.branch))), ("elm", ["남는 것"]))

    def test_what_is_there_already_is_kept_when_the_tables_come(self):
        task = self.work()
        with closing(sqlite3.connect(self.path)) as db:  # as a file of the version before
            db.executescript("DROP TABLE step_homes; DROP TABLE step_log; DROP TABLE steps; DROP TABLE step_lists;")
        dump = lambda: {t: self.rows(f"SELECT * FROM {t} ORDER BY rowid") for t in ("chats", "messages", "tasks", "events", "asked")}
        before = dump()
        self.c = Chats(self.s)
        self.assertEqual(dump(), before)
        self.assertEqual(self.change(ADD("표 사기", task=task))["steps"][-1]["task"], task)


class Linked(StepCase):
    def step(self, out=None):
        return next(s for s in (out or self.c.steps("elm", self.branch))["steps"] if "task" in s)

    def test_legacy_reference_tracks_the_task_until_explicit_progress(self):
        task = self.work()
        step = self.step(self.change(ADD("숙소 예약", task=task)))
        self.assertEqual((step["task"], step["status"], step["task_now"]["state"]), (task, "doing", "open"))
        self.c.done("elm", task, 1, "completed", "예약함", check=["예약 번호"], accept_if="번호가 있으면")
        step = self.step()
        self.assertEqual((step["status"], step["task_now"]["holder"], self.row()["steps"]["state"]), ("todo", USER, "remaining"))  # handed in is not done
        turns = self.row()["turns"]
        self.assertEqual(turns, 1)  # the badge of the user's turn stays beside it
        self.c.act(task, 2, "accept")
        self.assertEqual((self.step()["status"], self.row()["steps"]["state"]), ("done", "none"))

    def test_not_taken_yet_late_cancelled_and_failed(self):
        task = self.s.create_task("elm", "비교", "비교한다", "표", "elm", False)["task"]["id"]
        self.change(ADD("비교", task=task))
        self.assertEqual((self.step()["status"], self.step()["task_now"]["acked"]), ("todo", False))
        self.s.ack("elm", task, 1, self.at(1))
        self.assertEqual(self.step()["status"], "doing")
        self.now += 7200
        self.assertEqual((self.step()["status"], self.step()["task_now"]["stalled"]), ("doing", "다음 확인 시각이 지남"))
        self.s.done("elm", task, 1, "not_completed", "자료가 없음")
        self.assertEqual((self.step()["status"], self.row()["steps"]), ("stopped", {"state": "none", "doing": 0, "remaining": 0, "done": 0}))
        other = self.work("다른 것")
        self.change(ADD("그만둘 것", task=other))
        self.c.act(other, 1, "stop")
        self.assertEqual(self.statuses(self.c.steps("elm", self.branch)), ["stopped", "dropped", "stopped"])

    def test_multiple_references_in_the_same_or_other_lists_never_move_the_home(self):
        task = self.work()
        step = self.step(self.change(ADD("숙소", task=task)))["step"]
        out = self.change(ADD("또", task=task), ADD("딴 것"))
        out = self.change({"do": "link", "step": out["steps"][-1]["step"], "task": task})
        self.assertEqual([s["task"] for s in out["steps"] if s.get("reference")], [task] * 3)
        self.assertEqual([s["owned_tasks"] for s in out["steps"] if s["owned_tasks"]], [[task]])
        other = self.open("다른 일")
        out = self.change(ADD("같은 작업을 여기서도", task=task), chat=other)
        self.assertEqual((out["steps"][0]["task"], out["steps"][0]["task_chat"]), (task, self.branch))
        self.change({"do": "remove", "step": step}, reason="다시 적음")
        self.assertEqual(self.change(ADD("다시", task=task))["steps"][-1]["task"], task)

    def test_only_work_of_its_own(self):
        theirs = self.s.create_task("lark", "남의 일", "g", "d", "spruce", False)["task"]["id"]
        self.refused("내가 맡았거나 맡긴", self.change, ADD("남의 것", task=theirs))
        asked = self.s.create_task("elm", "맡긴 일", "g", "d", "lark", False)["task"]["id"]
        step = self.step(self.change(ADD("나래에게", task=asked)))
        self.assertEqual((step["status"], step["task_now"]["worker"]), ("todo", "lark"))
        self.refused("없는 기록", self.change, ADD("없는 것", task="T-999"))
        shown = self.c.show(self.branch)  # work between assistants has no conversation, and the screen still gets it
        self.assertEqual((shown["tasks"][asked]["chat"], shown["steps"]["steps"][0]["task"], shown["own"]), (None, asked, []))
        self.assertEqual(self.row()["steps"]["remaining"], 1)

    def test_taking_the_task_off_never_leaves_a_step_done(self):
        task = self.work()
        step = self.step(self.change(ADD("숙소", task=task)))["step"]
        self.c.done("elm", task, 1, "completed", "예약함")
        self.c.act(task, 2, "accept")
        out = self.change({"do": "link", "step": step, "task": ""}, reason="작업과 별개로 봄")
        self.assertEqual((self.statuses(out), "task" in out["steps"][-1]), (["done", "todo"], False))
        self.assertIn('"task": "' + task + '"', self.rows("SELECT was FROM step_log ORDER BY id DESC LIMIT 1")[0]["was"])

    def test_a_moved_task_keeps_where_the_step_was_pointed_at_it(self):
        task = self.work()
        self.change(ADD("숙소", task=task))
        other = self.open("다른 일")
        self.c.shift(task, other, self.branch, 1, 0)
        step = self.step()
        self.assertEqual((step["task_chat"], step["linked_in"], step["status"]), (other, self.branch, "doing"))
        self.assertIn(task, self.c.show(self.branch)["tasks"])  # the screen has what to show it with

    def test_a_task_given_to_another_shows_the_other(self):
        task = self.work()
        self.change(ADD("숙소", task=task))
        self.s.reassign("elm", task, "lark", "바쁨", "이어서")
        self.refused("lark의 대화", self.c.steps, "elm", self.branch)
        step = self.step(self.c.steps("lark", self.branch))
        self.assertEqual((step["status"], step["task_now"]["worker"]), ("todo", "lark"))


class Homes(StepCase):
    def owned(self, chat, who="elm"):
        return [ref for step in self.c.steps(who, chat).get("steps", []) for ref in step["owned_tasks"]]

    def snapshot(self, tables):
        return {name: self.rows(f"SELECT * FROM {name} ORDER BY rowid") for name in tables.split()}

    def test_legacy_migration_is_atomic_repeatable_and_not_capped(self):
        # Exercise historical placement, including a reference left at the old location.
        old = self.open("예전 갈래")
        moved = self.work("옮길 일", old)
        self.change(ADD("원래 참조", task=moved), chat=old)
        self.c.shift(moved, self.branch, old, 1, 0)
        tasks = [moved] + [self.work(f"준비 {i}") for i in range(34)]
        self.c.track(tasks[1], 1, True)
        self.c.act(tasks[2], 1, "stop")
        self.c.done("elm", tasks[3], 1, "completed", "결과")
        self.c.act(tasks[3], 2, "accept")
        self.c.done("elm", tasks[4], 1, "completed", "검수 요청")
        self.c.propose("elm", tasks[5], "어느 날?", ["오늘", "내일"], "", "결정 이유")
        self.change(ADD("같은 갈래 참조", task=moved), *[ADD(f"계획 {i}") for i in range(29)])
        self.c.change(USER, self.branch, archived=True, anyway=True)
        other = self.open("인계")
        handed = self.work("인계할 일", other)
        self.s.reassign("elm", handed, "lark", "교체", "요약")
        direct = self.take()["id"]
        # Reconstruct pre-membership tables in the disposable file only.
        with closing(self.s._connect()) as db:
            db.executescript("""
                DROP TABLE step_homes;
                DROP TRIGGER step_log_kept;
                DELETE FROM step_log WHERE action='home';
                DELETE FROM steps WHERE mode='auto';
                ALTER TABLE steps DROP COLUMN mode;
                DROP INDEX steps_one_link;
                CREATE UNIQUE INDEX steps_one_link ON steps(chat,task) WHERE task IS NOT NULL AND removed_at IS NULL;
                DELETE FROM step_lists WHERE chat NOT IN (SELECT chat FROM steps);
                CREATE TRIGGER fake_failure BEFORE INSERT ON steps WHEN NEW.text='준비 9'
                BEGIN SELECT RAISE(ABORT, 'test interruption'); END;
            """)
        records = "tasks events messages asked decisions task_moves chats kinds reads"
        before = self.snapshot(records)
        history = self.snapshot("steps step_log step_lists")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "test interruption"):
            Chats(self.s)
        self.assertEqual(self.snapshot("steps step_log step_lists"), history)
        self.assertFalse(self.rows("SELECT 1 FROM sqlite_master WHERE name='step_homes'"))
        self.assertEqual(self.snapshot(records), before)
        with closing(self.s._connect()) as db:
            db.execute("DROP TRIGGER fake_failure")
        self.c = Chats(self.s)
        once = self.snapshot("steps step_log step_lists step_homes")
        self.c = Chats(self.s)
        self.assertEqual(self.snapshot("steps step_log step_lists step_homes"), once)
        self.assertEqual(self.snapshot(records), before)
        self.assertEqual(once["step_log"][:len(history["step_log"])], history["step_log"])
        self.assertEqual([{k: s[k] for k in history["steps"][0]} for s in once["steps"][:len(history["steps"])]], history["steps"])
        self.assertFalse(self.rows("PRAGMA foreign_key_check"))
        self.assertCountEqual(self.owned(self.branch), tasks)
        self.assertEqual(self.owned(old), [])
        self.assertEqual(self.owned(other, "lark"), [handed])
        self.assertNotIn("home_step", self.c.task(direct))
        view = self.c.show(self.branch)
        self.assertTrue(view["chat"]["archived"])
        self.assertEqual(len(view["steps"]["steps"]), 65)
        self.assertEqual(view["tasks"][tasks[4]]["holder"], USER)
        states = {t: s["status"] for s in view["steps"]["steps"] for t in s["owned_tasks"]}
        self.assertEqual((states[tasks[2]], states[tasks[3]]), ("dropped", "done"))
        self.assertTrue(self.c.about(tasks[1])["tracking"])
        self.assertTrue(self.change(ADD("계속 정리"))["changed"])
        self.assertEqual(self.snapshot(records), before)

    def test_progress_and_ownership_are_independent_of_turns_and_review(self):
        a, b = self.work("하나"), self.work("둘")
        self.c.done("elm", b, 1, "completed", "확인해 주세요")
        out = self.change(ADD("준비", sequence=1), ADD("검토", sequence=1), ADD("전달", sequence=2))
        one, two, last = [s["step"] for s in out["steps"] if not s.get("automatic")]
        action = lambda t, step: dict(do="own", task=t, step=step)
        group = [action(a, one), action(b, one), dict(do="link", step=two, task=a)]
        changed = self.change(*group, version=out["version"])
        self.assertFalse(self.change(*group, version=out["version"])["changed"])
        self.assertEqual([s["owned_tasks"] for s in changed["steps"]], [[a, b], [], []])
        self.refused("소속", self.change, action(a, last), dict(do="remove", step=one))
        self.assertEqual(self.c.about(a)["home_step"], one)
        self.refused("이 갈래", self.change, action(self.work("다른 곳", self.open("다른 곳")), one))
        self.assertEqual(self.owned(self.branch), [a, b])
        before = self.snapshot("tasks events decisions messages asked chats")
        finish = lambda step: dict(do="status", step=step, status="done", evidence="확인함")
        self.refused("먼저", self.change, finish(last))
        self.assertEqual(self.change(finish(one))["current_sequence"], 1)
        self.refused("먼저", self.change, dict(do="status", step=last, status="doing", evidence="시작"))
        out = self.change(dict(do="status", step=two, status="dropped"))
        self.assertEqual((out["current_sequence"], out["steps"][1]["status"]), (2, "dropped"))
        self.assertEqual(self.c.read(self.branch, me="elm")["steps"]["next_step"]["step"], last)
        self.assertEqual(self.snapshot("tasks events decisions messages asked chats"), before)
        self.assertEqual(self.c.task(b)["holder"], USER)
        self.assertIn(b, [i["task"]["id"] for i in self.c.state()["mine"]])
        self.c.act(b, 2, "accept")
        self.change(action(b, last))
        self.assertEqual(self.c.task(b)["state"], "closed")
        self.assertEqual(self.owned(self.branch), [a, b])

    def test_moved_again_and_back_to_base_never_reuses_an_old_reference(self):
        task = self.work()
        original = self.c.about(task)["home_step"]
        second = self.open("다른 갈래")
        self.change(ADD("참조", task=task), chat=second)
        self.c.shift(task, second, self.branch, 1, 0)
        self.assertEqual((self.owned(self.branch), self.owned(second)), ([], [task]))
        ref, home = self.c.steps("elm", second)["steps"]
        self.assertEqual((ref["owned_tasks"], home["owned_tasks"]), ([], [task]))
        self.c.shift(task, self.home["elm"], second, 1, 1)
        self.assertNotIn("home_step", self.c.about(task))
        self.assertEqual(self.owned(second), [])
        self.c.shift(task, self.branch, self.home["elm"], 1, 2)
        self.assertNotEqual(self.c.about(task)["home_step"], original)
        self.assertEqual(self.owned(self.branch), [task])
        self.s.reassign("elm", task, "lark", "교체", "요약")
        self.assertEqual(self.owned(self.branch), [])
        self.assertEqual(self.c.about(task)["chat"], self.home["lark"])


class Seen(StepCase):
    def test_priority_doing_then_remaining_then_none(self):
        out = self.change(ADD("가", status="done", evidence="e"))
        self.assertEqual(out["state"], "none")
        self.assertEqual(self.change(ADD("나"))["state"], "remaining")
        self.assertEqual(self.change(ADD("다", sequence=2, status="doing", evidence="e"))["state"], "doing")

    def test_read_chat_carries_only_a_little(self):
        self.change(*[ADD(f"{i} " + "가" * 150, sequence=1, status="doing", evidence="e") for i in range(10)], *[ADD(f"남은 {i}") for i in range(10)])
        label = self.c.read(self.branch, me="elm")["steps"]
        self.assertEqual((label["state"], label["doing_count"], len(label["doing"]), label["remaining"], label["current_sequence"]), ("doing", 10, 3, 10, 1))
        self.assertNotIn("next_step", label)
        self.assertTrue(all(len(d["text"]) <= 81 for d in label["doing"]))
        self.assertLess(len(str(label)), 700)
        self.assertNotIn("steps", self.c.read(self.branch, before=10, me="elm"))


if __name__ == "__main__":
    unittest.main()
