"""The one-time change of form of old review records, on synthetic records only."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
from unittest.mock import patch

import chat
import review
import review_cutover as tool
import review_migration as migration
import test_contracts as ct
import test_review_v2 as v2
from store import Refused, USER
from test_cards import CardCase

TOOL = Path(migration.__file__).with_name("review_cutover.py")


class Forms(CardCase):
    before_cutover = v2.Snapshot.before_cutover
    rows_for = v2.Snapshot.rows_for
    propose = v2.Snapshot.propose
    press = v2.Snapshot.press

    def cut(self):
        self.before_cutover()
        migration.Snapshot(self.s).freeze()
        self.c = chat.Chats(self.s)

    def spoken(self, name, text=None):
        """Old work held by what the user said of it, with no work contract."""
        t = self.work(name)
        m, _ = self.words(text or f"검수 필요 {name}", task=t)
        self.answer(m)
        return t

    def listed(self):
        return self.look(lambda db: list(migration.forms(self.s, db)))

    def movable(self, *tasks):
        return [x for x in self.listed() if x["kind"] != "stays" and (not tasks or x["task"] in tasks)]

    def card(self, manifest, choice=None, who="elm", task=None):
        if not task:
            self.cards_on = getattr(self, "cards_on", None) or self.work("이관 승인 받기")
            task = self.cards_on
        card = migration.form_card(manifest)
        ref = self.c.propose(who, task, card["title"], card["options"], card["advice"], card["reason"], card["kind"],
                             effects=card["effects"])["decision"]["id"]
        return self.press(ref, choice or card["options"][0])

    def state(self, task):
        """As the server evaluates it, also of ended work, which shows none until a term is on record."""
        def get(db):
            t = db.execute("SELECT * FROM tasks WHERE id=?", (int(task[2:]),)).fetchone()
            terms = self.c._review_terms_eval(db, t)
            return terms["state"], terms["origin"], terms["alarm"], [p.get("source_message") for p in review.pending(db, t, terms, None)]
        return self.look(get)

    def untouched(self, why, call, *args):
        before = self.rows()
        self.refused(why, call, *args)
        self.assertEqual(before, self.rows())

    def mixed(self):
        """Held by words, held by a field of the work (nothing to quote), released before the cutover, ended, and new work."""
        held = self.spoken("표")
        field = self.work("검수 필요", ask="색 정리")
        m, _ = self.words("이것도 검수 필요", task=held)  # two holds on one piece of work
        self.answer(m)
        released = self.spoken("목록")
        self.c.act(released, 1, "review_term", term="release", **{
            k: v for k, v in self.c.about(released)["review_terms"].items() if k in ("basis", "seen")})
        ended = self.spoken("보고서")
        self.c.done("elm", ended, 1, "completed", "보고서 정리", ["검증표"])
        self.c.act(ended, 2, "accept")
        self.cut()
        new = self.work("새 요청", hold=False)
        self.classify(new, "hold")
        return held, field, released, ended, new

    def test_the_list_reads_only_and_says_what_stays_and_why(self):
        held, field, released, ended, new = self.mixed()
        before = self.rows()
        listed = self.listed()
        self.assertEqual(before, self.rows())
        self.assertEqual({x["task"] for x in listed if x["kind"] != "stays"}, {held, released, ended})
        self.assertEqual({x["task"]: x["why"] for x in listed if x["kind"] == "stays"}, {field: migration.NO_WORDS})
        self.assertNotIn(new, {x["task"] for x in listed})
        self.assertEqual(len(self.movable(held)), 2)
        one = self.movable(held)[0]
        self.assertEqual((one["owner"], one["turn"], one["kind"], one["result"], one["unsettled"]), ("elm", 1, "hold", None, []))
        self.assertEqual(one["inputs"], [])  # what was said before the cutover is in the frozen rows themselves
        self.assertIsNotNone(self.movable(ended)[0]["result"])

    def test_moved_records_stand_as_before_without_the_old_reader(self):
        held, field, released, ended, new = self.mixed()
        every = (held, field, released, ended, new)
        frozen = self.rows_for("review_snapshot")
        manifest = self.movable()
        approval = self.card(manifest)  # asking for it is new talk, so the states are compared from here
        before = {t: self.state(t) for t in every}
        self.assertEqual([before[t][0] for t in every], ["held", "held", "released", "held", "held"])
        receipt = migration.apply_forms(self.s, manifest, approval)
        self.assertEqual({t: self.state(t) for t in every}, before)
        self.assertEqual(frozen, self.rows_for("review_snapshot"))  # the frozen words are kept as they were
        with patch.object(review, "snapshots", lambda db, task: []):
            self.assertEqual({t: self.state(t) for t in (held, released, ended, new)}, {t: before[t] for t in (held, released, ended, new)})
            self.assertEqual(self.state(field)[0], "default_report")  # why the reader cannot go while that one is there
        self.assertEqual(self.look(migration.remaining), {"frozen_holds": 1, "tasks": 1, "first_form_receipts": 0})
        written = [json.loads(e["data"]) | {"actor": e["actor"]} for e in self.rows_for("events") if e["id"] in receipt["written"].values()]
        self.assertEqual({(d["actor"], d["origin"], d["term"], d["scope"]) for d in written}, {("system", "legacy_snapshot", "hold", "task")})
        # Nothing was closed, reported or accepted, and no contract was made up.
        self.assertEqual(self.s.get(held)["state"], "open")
        self.assertFalse(self.events(held, "업무 범위", "끝냄"))
        again = self.rows()
        self.assertEqual(migration.apply_forms(self.s, manifest, approval), receipt)
        self.assertEqual(again, self.rows())
        self.assertFalse(self.movable())
        self.assertNotIn(held, {x["task"] for x in self.look(lambda db: list(migration.eligible(db)))})
        # Ended work keeps its hold for when it is opened again, and no longer needs the old reader for it.
        self.assertEqual(self.s.get(ended)["state"], "closed")
        self.c.act(ended, 2, "reopen", text="표를 고쳐 주세요")
        with patch.object(review, "snapshots", lambda db, task: []):
            self.assertEqual(self.state(ended)[0], "held")

    def test_after_the_move_the_assistant_and_the_user_end_work_the_ordinary_way(self):
        released, reviewed, finished = self.spoken("표"), self.spoken("목록"), self.spoken("색인")
        self.cut()
        manifest = self.movable()
        migration.apply_forms(self.s, manifest, self.card(manifest))

        def report(t):
            return self.c.done("elm", t, 1, "completed", "정리 완료", ["검증표"], report_only=True, contract=self.late(t))

        self.untouched("허용", report, released)
        self.c.act(released, 1, "review_term", term="release", **{
            k: v for k, v in self.c.about(released)["review_terms"].items() if k in ("basis", "seen")})
        report(released)
        self.assertEqual(self.s.get(released)["result"], "completed")

        self.c.done("elm", reviewed, 1, "completed", "정리 완료", ["검증표"])
        self.c.act(reviewed, 2, "accept")
        self.assertEqual(self.s.get(reviewed)["result"], "accepted")

        self.c.act(finished, 1, "finish")  # the user says it was done: theirs, and no report of the assistant
        end = [json.loads(e["data"]) | {"actor": e["actor"]} for e in self.rows_for("events") if e["ref"] == finished and e["action"] == "끝냄"]
        self.assertEqual([(e["actor"], e.get("report_message"), e.get("evidence")) for e in end], [(USER, None, None)])

    def test_a_retired_hold_leaves_nothing_to_move_and_the_work_can_be_reported(self):
        t = self.spoken("표")
        self.cut()
        rows = self.look(lambda db: list(migration.eligible(db)))
        card = migration.approval_card(rows)
        self.cards_on = self.work("정리 승인 받기")
        ref = self.c.propose("elm", self.cards_on, card["title"], card["options"], "", card["reason"], card["kind"],
                             effects=card["effects"])["decision"]["id"]
        migration.apply_once(self.s, rows, self.press(ref))
        self.assertFalse(self.listed())
        self.classify(t)  # what was said meanwhile is read as always
        self.c.done("elm", t, 1, "completed", "정리 완료", ["검증표"], report_only=True, contract=self.late(t))
        self.assertEqual(self.s.get(t)["result"], "completed")

    def test_a_receipt_of_the_first_form_is_carried_into_the_present_tables(self):
        task, other = self.spoken("표"), self.spoken("보고서")
        self.cut()
        with closing(self.s._connect()) as db:
            db.executescript("DROP TABLE review_retired; DROP TABLE review_batches;")
        old = [x for x in self.look(lambda db: list(migration.eligible(db))) if x["task"] == task]
        _, words = self.say("합성 승인 원문")
        with closing(self.s._connect()) as db:
            db.execute("INSERT INTO review_cleanup VALUES(2,'system',1,?,?)", (words, migration.canonical(dict(manifest=old))))
            db.executescript(review.SCHEMA)
            db.commit()
        kept = self.rows_for("review_cleanup")
        self.assertEqual(self.look(migration.remaining), {"frozen_holds": 1, "tasks": 1, "first_form_receipts": 1})
        manifest = self.movable()
        self.assertEqual(sorted((x["task"], x["kind"]) for x in manifest), sorted([(task, "receipt"), (other, "hold")]))
        migration.apply_forms(self.s, manifest, self.card(manifest))
        self.assertEqual(self.look(migration.remaining), {"frozen_holds": 0, "tasks": 0, "first_form_receipts": 0})
        self.assertEqual(kept, self.rows_for("review_cleanup"))
        with closing(self.s._connect()) as db:  # without the old table and without the old reader, the same answers
            db.executescript("DROP TABLE review_cleanup;")
        with patch.object(review, "snapshots", lambda db, task: []):
            self.assertEqual((self.state(task)[0], self.state(other)[0]), ("default_report", "held"))

    def test_only_the_press_on_the_card_of_exactly_this_list_moves_it(self):
        a, b = self.spoken("표"), self.spoken("보고서")
        self.cut()
        manifest = self.movable()
        approval = self.card(manifest)
        self.refused("한 명", migration.form_card, [manifest[0], manifest[1] | {"owner": "lark"}])
        for wrong in ([manifest[0] | {"owner": "lark"}], [manifest[0] | {"turn": 2}], [manifest[0] | {"basis": "x"}],
                      [manifest[0] | {"task": b}], [manifest[0] | {"target": "x"}], [manifest[0], manifest[0]], manifest[:1], []):
            self.untouched("", migration.apply_forms, self.s, wrong, approval)
        self.untouched("고르지 않았", migration.apply_forms, self.s, manifest, self.card(manifest, migration.FORM_OPTIONS[1]))
        self.untouched("승인 카드", migration.apply_forms, self.s, manifest, f"D-{10 ** 6}")
        # The card of a cleanup approves no move, the card of a move approves no cleanup, and neither list goes to the other command.
        retire = self.look(lambda db: list(migration.eligible(db)))
        self.untouched("", migration.apply_once, self.s, retire, approval)
        self.untouched("", migration.apply_once, self.s, manifest, approval)
        self.untouched("목록을 확인", migration.apply_forms, self.s, retire, approval)

    def test_a_card_on_the_listed_work_itself_does_not_undo_its_list(self):
        t = self.spoken("표")
        self.cut()
        manifest = self.movable()
        migration.apply_forms(self.s, manifest, self.card(manifest, task=t))
        self.assertEqual(self.state(t)[0], "held")

    def test_what_happens_after_the_list_or_the_press_needs_a_new_list(self):
        def said(t):
            self.words("이건 잠깐 멈춰", task=t)

        def decided(t):
            d = self.c.propose("elm", t, "색", ["파랑", "초록"], "파랑", "골라 주세요.", "choice")["decision"]["id"]
            self.press(d, "파랑")

        def moved(t):
            self.s.reassign("elm", t, "lark", "담당 변경", "진행 중")

        def noted(t):
            self.s.note("elm", t, "확인", evidence=["합성 근거"], summary="확인 결과")

        for name, change in (("말", said), ("결정", decided), ("담당", moved), ("새 결과 기록", noted)):
            with self.subTest(name):
                self.setUp()
                self.cards_on = None
                t = self.spoken("표")
                self.cut()
                manifest = self.movable()
                approval = self.card(manifest)
                change(t)
                self.untouched("", migration.apply_forms, self.s, manifest, approval)
                self.assertEqual(self.state(t)[0], "held")

    def test_records_that_cannot_be_written_exactly_stay(self):
        consented = self.spoken("표")
        long = self.spoken("목록", "검수 필요 " + "가" * migration.QUOTE)
        changed, indirect = self.spoken("색인"), self.spoken("달력")
        self.cut()
        with closing(self.s._connect()) as db:  # records that no longer agree with what was frozen
            db.execute("UPDATE messages SET text='다른 글' WHERE text='검수 필요 색인'")
            db.execute("UPDATE messages SET about='D-1' WHERE text='검수 필요 달력'")
            db.commit()
        self.s._run(lambda db, now: self.s._log(db, now, USER, consented, "보고 동의 취소", 1, basis="x"))
        self.assertEqual({x["task"]: x["why"] for x in self.listed()}, {consented: migration.CONSENT, long: migration.UNQUOTABLE,
                                                                      changed: migration.CHANGED, indirect: migration.INDIRECT})
        self.assertFalse(self.movable())

    def test_a_move_that_would_change_what_is_held_writes_nothing(self):
        self.spoken("표")
        self.cut()
        manifest = self.movable()
        approval = self.card(manifest)
        with patch.object(migration, "_standing", side_effect=[("held",), ("released",)]):
            self.untouched("달라지는", migration.apply_forms, self.s, manifest, approval)
        migration.apply_forms(self.s, manifest, approval)

    def test_a_process_that_dies_while_moving_leaves_nothing(self):
        t = self.spoken("표")
        self.cut()
        manifest = self.movable()
        approval = self.card(manifest)
        die = textwrap.dedent("""
            import json, os, sys
            import store, review_migration as migration
            class Dies:
                def __init__(self, db): self.db = db
                def __getattr__(self, name): return getattr(self.db, name)
                def executemany(self, *args):
                    self.db.executemany(*args)
                    os._exit(7)
            s = store.Store(sys.argv[1], lambda: {"elm"})
            connect = s._connect
            s._connect = lambda: Dies(connect())
            migration.apply_forms(s, json.loads(sys.argv[2]), sys.argv[3])
        """)
        before = self.rows()
        got = subprocess.run([sys.executable, "-c", die, str(self.s.path), json.dumps(manifest), approval],
                             cwd=TOOL.parent, capture_output=True, text=True)
        self.assertEqual(got.returncode, 7, got.stderr)
        self.assertEqual(before, self.rows())
        migration.apply_forms(self.s, manifest, approval)
        self.assertEqual(self.state(t)[0], "held")

    def test_a_successor_still_gets_none_of_the_old_words(self):
        t = self.spoken("표", "CANARY 검수 필요")
        self.cut()
        manifest = self.movable()
        migration.apply_forms(self.s, manifest, self.card(manifest))
        self.c.act(t, 1, "move", to="lark")
        seen = self.c.about(t, "lark")["review_terms"]
        self.assertEqual((seen["state"], seen["origin"]), ("held", "legacy_snapshot"))
        history = self.c.sealed_history(t, "lark", self.s.get(t)["history"])
        self.assertNotIn("CANARY", json.dumps([seen, history], ensure_ascii=False))

    def test_a_command_that_ends_badly_still_leaves_a_way_back_read_off_the_records(self):
        self.spoken("표")
        self.cut()
        manifest = self.movable()
        approval = self.card(manifest)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        with closing(sqlite3.connect(self.s.path)) as one, closing(sqlite3.connect(data / "handoff.sqlite3")) as two:
            one.backup(two)
        (data / "list.json").write_text(json.dumps(manifest))
        backup = data / "before.sqlite3"
        args = ["--data", str(data), "form-apply", "--manifest", str(data / "list.json"), "--decision", approval,
                "--backup", str(backup), "--writes-stopped"]

        def dump():
            with closing(sqlite3.connect(data / "handoff.sqlite3")) as db:
                return list(db.iterdump())

        def die(where):
            """The command, its process ending at `where`: before or right after the commit, or while the copy is made."""
            code = textwrap.dedent("""
                import json, os, sys
                import review_cutover as tool
                where, args = sys.argv[1], json.loads(sys.argv[2])
                real = tool.migration.apply_forms
                def after(*a):
                    real(*a)
                    os._exit(7)
                if where == "committed":
                    tool.migration.apply_forms = after
                elif where == "copying":
                    tool._copy = lambda source, target: os._exit(7)
                else:
                    tool.migration.apply_forms = lambda *a: os._exit(7)
                tool.main(args)
            """)
            got = subprocess.run([sys.executable, "-c", code, where, json.dumps(args)], cwd=TOOL.parent, capture_output=True, text=True)
            self.assertEqual(got.returncode, 7, got.stderr)

        def run(*a):
            got = subprocess.run([sys.executable, TOOL, *a], capture_output=True, text=True)
            self.assertEqual(got.returncode, 0, got.stderr)
            return json.loads(got.stdout)

        start = dump()
        die("copying")
        self.assertFalse(backup.exists())  # never half a file under the name asked for
        die("copied")
        self.assertEqual((backup.exists(), start), (True, dump()))
        die("committed")
        self.assertNotEqual(start, dump())
        again = run(*args)
        self.assertEqual((again["already"], again["restorable"]), (True, True))
        self.assertEqual(run("--data", str(data), "form-restore", "--backup", str(backup), "--writes-stopped"), {"restored": True})
        self.assertEqual(start, dump())
        # One changed row among the old ones, no new number anywhere: still not the copy and the move alone.
        run(*args)
        with closing(sqlite3.connect(data / "handoff.sqlite3")) as db:
            db.execute("UPDATE tasks SET summary='이행 뒤에 바뀜'")
            db.commit()
        changed = dump()
        got = subprocess.run([sys.executable, TOOL, "--data", data, "form-restore", "--backup", backup, "--writes-stopped"],
                             capture_output=True, text=True)
        self.assertNotEqual(got.returncode, 0)
        self.assertEqual(changed, dump())

    def test_the_card_says_which_records_from_where_and_whether_each_holds(self):
        held, released, ended = self.spoken("표"), self.spoken("목록"), self.spoken("보고서")
        field = self.work("검수 필요", ask="색 정리")
        self.c.act(released, 1, "review_term", term="release", **{
            k: v for k, v in self.c.about(released)["review_terms"].items() if k in ("basis", "seen")})
        self.c.done("elm", ended, 1, "completed", "보고서 정리", ["검증표"])
        self.c.act(ended, 2, "accept")
        self.cut()
        listed = self.listed()
        source = {x["task"]: x["source"] for x in listed}
        self.assertEqual({x["task"]: x.get("effect") for x in listed},
                         {held: "검수 유지 중", released: "해제되어 지금은 막지 않음", ended: "끝난 작업(다시 열면 검수 유지)", field: None})
        reason = migration.form_card(listed)["reason"]
        for effect, task in (("검수 유지 중", held), ("해제되어 지금은 막지 않음", released), ("끝난 작업(다시 열면 검수 유지)", ended), ("남김", field)):
            self.assertIn(f"- {effect} 1건: {task}({source[task]})", reason)
        self.assertIn("옮길 기록 3건", reason)
        self.assertIn("남기는 기록 1건", reason)
        self.assertTrue(source[held].startswith("메시지 ") and source[field].startswith("작업 칸 "))
        self.assertNotIn("검수 필요", reason)  # numbers only, none of the words
        # The whole list, what stays in it too, is approved and only the rest is written.
        receipt = migration.apply_forms(self.s, listed, self.card(listed))
        self.assertEqual(len(receipt["written"]), 3)
        self.assertEqual(self.look(migration.remaining)["frozen_holds"], 1)
        self.refused("옮길 수 있는 기록이 없", migration.form_card, self.listed())

    def test_the_holds_of_one_piece_of_work_move_together_or_not_at_all(self):
        t = self.spoken("표")
        m, _ = self.words("검수 필요 " + "가" * migration.QUOTE, task=t)
        self.answer(m)
        other = self.spoken("목록")
        self.words("검수 필요 둘째", task=other)
        self.cut()

        def cleanable():
            return sum(x["task"] == t for x in self.look(lambda db: list(migration.eligible(db))))

        listed = self.listed()
        self.assertEqual(sorted((x["kind"], x.get("why")) for x in listed if x["task"] == t),
                         sorted([("stays", migration.TOGETHER), ("stays", migration.UNQUOTABLE)]))
        self.assertEqual(cleanable(), 2)
        manifest = self.movable()
        migration.apply_forms(self.s, manifest, self.card(manifest))
        self.assertEqual(cleanable(), 2)  # the ordinary cleanup of both is still open
        self.assertEqual({x["task"] for x in self.listed()}, {t})

    def test_half_of_a_piece_of_work_cannot_be_listed(self):
        t = self.spoken("표")
        m, _ = self.words("검수 필요 둘째", task=t)
        self.answer(m)
        self.cut()
        half = self.movable()[:1]
        self.untouched("빠짐없는", migration.apply_forms, self.s, half, self.card(half))

    def test_a_hold_that_would_be_shown_on_another_ground_stays(self):
        h, mid = self.say("검수 필요")
        t = self.c.reply("elm", h, [mid], "네", "taking", "표", "답", self.at(200),
                         contract=dict(v=1, responsibility="take", plan=dict(ct.PLAN, review="required")))["task"]["id"]
        self.cut()

        def shown():
            terms = self.c.about(t)["review_terms"]
            return terms["state"], terms["origin"], terms["reason"], terms["source"]

        before = shown()
        self.assertEqual(before[1], "plan")
        self.assertEqual({x["why"] for x in self.listed()}, {migration.PLAN_FIRST})
        # Were it offered all the same, the change would be refused whole.
        with patch.object(migration, "PLAN_FIRST", None):
            manifest = self.movable()
            approval = self.card(manifest)
            self.untouched("달라지는", migration.apply_forms, self.s, manifest, approval)
        self.assertEqual(shown(), before)

    def test_only_the_copy_and_the_one_move_can_be_undone(self):
        t = self.spoken("표")
        self.cut()
        manifest = self.movable()
        approval = self.card(manifest)
        with closing(sqlite3.connect(":memory:")) as before:
            with closing(sqlite3.connect(self.s.path)) as now:
                now.backup(before)
            migration.apply_forms(self.s, manifest, approval)

            def undoable(*change):
                with closing(sqlite3.connect(":memory:")) as copy:
                    with closing(sqlite3.connect(self.s.path)) as now:
                        now.backup(copy)
                    copy.row_factory = sqlite3.Row
                    for sql in change:
                        copy.execute(sql)
                    return migration.only_that_move(copy, before)

            self.assertTrue(undoable())
            for sql in ("UPDATE tasks SET summary='뒤에 바뀜'", "UPDATE messages SET handled_at=1",
                        "INSERT INTO events(at,actor,ref,action,turn,data) VALUES(1,'elm','T-1','기록',1,'{}')",
                        "INSERT INTO messages(chat,sender,text,at) VALUES(1,'user','뒤의 말',1)"):
                with self.subTest(sql):
                    self.assertFalse(undoable(sql))
            self.assertEqual(self.state(t)[0], "held")

    def test_the_reading_command_judges_a_release_an_assistant_recorded(self):
        t = self.spoken("표")
        self.cut()
        text = f"{t}는 검수 없이 보고해 줘"
        m, _ = self.words(text, task=t)
        self.c.record_review_term("elm", t, 1, "release", m, text, 0, len(text))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        with closing(sqlite3.connect(self.s.path)) as one, closing(sqlite3.connect(data / "handoff.sqlite3")) as two:
            one.backup(two)
        got = subprocess.run([sys.executable, TOOL, "--data", data, "form-list", "--manifest", data / "list.json"], capture_output=True, text=True)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual([x["effect"] for x in json.loads((data / "list.json").read_text())], ["해제되어 지금은 막지 않음"])

    def test_a_backup_that_is_the_database_itself_is_refused_before_anything(self):
        self.spoken("표")
        self.cut()
        manifest = self.movable()
        approval = self.card(manifest)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        out = Path(temp.name)
        (out / "list.json").write_text(json.dumps(manifest))
        for name in ("same path", "symlink", "hard link", "-journal", "-wal", "-shm", "other case"):
            with self.subTest(name):
                data = out / name
                data.mkdir()
                db = data / "handoff.sqlite3"
                with closing(sqlite3.connect(self.s.path)) as one, closing(sqlite3.connect(db)) as two:
                    one.backup(two)
                backup = data / "link"
                if name == "same path":
                    backup = db
                elif name == "symlink":
                    backup.symlink_to(db)
                elif name == "hard link":
                    os.link(db, backup)
                elif name == "other case":
                    backup = data / "HANDOFF.sqlite3-journal"
                else:
                    backup = data / (db.name + name)
                apply = ["form-apply", "--manifest", out / "list.json", "--decision", approval]

                def refused(*command):
                    before = db.read_bytes(), sorted(os.listdir(data))
                    got = subprocess.run([sys.executable, TOOL, "--data", data, *command, "--backup", backup, "--writes-stopped"],
                                         capture_output=True, text=True)
                    self.assertEqual((got.returncode, got.stdout), (1, ""), got.stderr)
                    self.assertIn("보조 파일", got.stderr)
                    self.assertEqual(before, (db.read_bytes(), sorted(os.listdir(data))))

                with self.assertRaisesRegex(Refused, "보조 파일"):
                    tool._apart(db, backup)
                refused(*apply)
                refused("form-restore")
                # Also once the list is applied, when no copy is made any more.
                got = subprocess.run([sys.executable, TOOL, "--data", data, *apply, "--backup", out / (name + ".bak"), "--writes-stopped"],
                                     capture_output=True, text=True)
                self.assertEqual(got.returncode, 0, got.stderr)
                if name == "hard link":
                    self.assertTrue(os.path.samefile(db, backup))
                refused(*apply)
                refused("form-restore")

    def test_the_commands_move_once_and_put_the_file_back_only_while_nothing_else_was_written(self):
        t = self.spoken("표", "CANARY 검수 필요")
        self.cut()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        out = Path(temp.name)
        data = out / "data"
        data.mkdir()
        manifest, words, backup = out / "list.json", out / "words.json", out / "before.sqlite3"

        def copy(source, target):
            with closing(sqlite3.connect(source)) as one, closing(sqlite3.connect(target)) as other:
                one.backup(other)

        def run(*args, ok=True):
            got = subprocess.run([sys.executable, TOOL, "--data", data, *args], capture_output=True, text=True)
            self.assertEqual(got.returncode == 0, ok, got.stdout + got.stderr)
            self.assertNotIn("CANARY", got.stdout + got.stderr)
            return json.loads(got.stdout) if ok else got.stderr

        def dump():
            with closing(sqlite3.connect(data / "handoff.sqlite3")) as db:
                return list(db.iterdump())

        copy(self.s.path, data / "handoff.sqlite3")
        start = dump()
        self.assertEqual(run("status"), {"frozen_holds": 1, "tasks": 1, "first_form_receipts": 0})
        listed = run("form-list", "--manifest", manifest, "--review", words, "--owner", "elm")
        self.assertEqual((listed["items"], listed["owners"], listed["stays"]), (1, ["elm"], {}))
        self.assertIn("CANARY", words.read_text())
        self.assertNotIn("CANARY", manifest.read_text())
        self.assertNotIn("CANARY", run("form-approval", "--manifest", manifest)["card"]["reason"])
        self.assertEqual(start, dump())

        # The card is put and pressed where the server runs; the commands run with writes stopped.
        approval = self.card(json.loads(manifest.read_text()))
        copy(self.s.path, data / "handoff.sqlite3")
        approved = dump()
        apply = ("form-apply", "--manifest", manifest, "--decision", approval, "--backup", backup, "--writes-stopped")
        run("form-apply", "--manifest", manifest, "--decision", "D-999", "--backup", backup, "--writes-stopped", ok=False)
        self.assertFalse(backup.exists())
        self.assertFalse(list(out.glob(".keep-*")))
        self.assertEqual(approved, dump())
        self.assertEqual(run(*apply), {"applied": 1, "decision": approval, "already": False, "restorable": True})
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(run("status")["frozen_holds"], 0)
        moved = dump()
        self.assertEqual((run(*apply)["already"], run(*apply)["restorable"]), (True, True))
        self.assertEqual(moved, dump())

        run("form-restore", "--backup", backup, "--writes-stopped")
        self.assertEqual(approved, dump())
        self.assertEqual(run("form-restore", "--backup", backup, "--writes-stopped"), {"restored": False, "already": True})
        run(*apply)  # the copy that is there holds exactly these records, so it serves again
        other = out / "other.sqlite3"
        copy(data / "handoff.sqlite3", other)  # a copy of another moment is no way back
        self.assertEqual(run("form-restore", "--backup", other, "--writes-stopped"), {"restored": False, "already": True})
        run("form-restore", "--backup", backup, "--writes-stopped")
        copy(self.s.path, other)
        with closing(sqlite3.connect(other)) as db:
            db.execute("UPDATE tasks SET summary='다른 때'")
            db.commit()
        self.assertIn("다른 백업", run("form-apply", "--manifest", manifest, "--decision", approval, "--backup", other, "--writes-stopped", ok=False))
        self.assertEqual(approved, dump())
        run(*apply)
        with closing(sqlite3.connect(data / "handoff.sqlite3")) as db:
            db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(1,'elm',?,'기록',1,'{}')", (t,))
            db.commit()
        later = dump()
        self.assertIn("바뀐 기록", run("form-restore", "--backup", backup, "--writes-stopped", ok=False))
        self.assertEqual(later, dump())
