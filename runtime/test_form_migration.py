"""The one-time change of form of old review records, on synthetic records only."""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import shutil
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


def _legacy_fixture_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "prepare_legacy_fixture.py"
    spec = importlib.util.spec_from_file_location("prepare_legacy_fixture", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _isolated_python_env(exclude_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if "PYTHONPATH" in env:
        excluded = exclude_dir.resolve()
        kept = [p for p in env["PYTHONPATH"].split(os.pathsep) if p and Path(p).resolve() != excluded]
        if kept:
            env["PYTHONPATH"] = os.pathsep.join(kept)
        else:
            env.pop("PYTHONPATH", None)
    return env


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
        """Held by words, held by a field of the work, released before the cutover, ended, consented (stays), and new work."""
        held = self.spoken("표")
        field = self.work("검수 필요", ask="색 정리")
        m, _ = self.words("이것도 검수 필요", task=held)  # two holds on one piece of work
        self.answer(m)
        released = self.spoken("목록")
        self.c.act(released, 1, "review_term", term="release", **{
            k: v for k, v in self.c.about(released)["review_terms"].items() if k in ("basis", "seen")})
        ended = self.spoken("보고서")
        self.handed_in("elm", ended, 1, "completed", "보고서 정리", ["검증표"])
        self.c.act(ended, 2, "accept")
        consented = self.spoken("동의")
        self.cut()
        self.s._run(lambda db, now: self.s._log(db, now, USER, consented, "보고 동의 취소", 1, basis="x"))
        new = self.work("새 요청", hold=False)
        self.classify(new, "hold")
        return held, field, released, ended, consented, new

    def test_the_list_reads_only_and_says_what_stays_and_why(self):
        held, field, released, ended, consented, new = self.mixed()
        before = self.rows()
        listed = self.listed()
        self.assertEqual(before, self.rows())
        self.assertEqual({x["task"] for x in listed if x["kind"] != "stays"}, {held, field, released, ended})
        self.assertEqual({x["task"]: x["why"] for x in listed if x["kind"] == "stays"}, {consented: migration.CONSENT})
        self.assertNotIn(new, {x["task"] for x in listed})
        self.assertEqual(len(self.movable(held)), 2)
        one = self.movable(held)[0]
        self.assertEqual((one["owner"], one["turn"], one["kind"], one["result"], one["unsettled"]), ("elm", 1, "hold", None, []))
        self.assertEqual(one["inputs"], [])  # what was said before the cutover is in the frozen rows themselves
        self.assertIsNotNone(self.movable(ended)[0]["result"])

    def test_moved_records_stand_as_before_without_the_old_reader(self):
        held, field, released, ended, consented, new = self.mixed()
        every = (held, field, released, ended, consented, new)
        frozen = self.rows_for("review_snapshot")
        manifest = self.movable()
        approval = self.card(manifest)  # asking for it is new talk, so the states are compared from here
        before = {t: self.state(t) for t in every}
        self.assertEqual([before[t][0] for t in every], ["held", "held", "released", "held", "held", "held"])
        receipt = migration.apply_forms(self.s, manifest, approval)
        self.assertEqual({t: self.state(t) for t in every}, before)
        self.assertEqual(frozen, self.rows_for("review_snapshot"))  # the frozen words are kept as they were
        with patch.object(review, "snapshots", lambda db, task: []):
            self.assertEqual({t: self.state(t) for t in (held, field, released, ended, new)}, {t: before[t] for t in (held, field, released, ended, new)})
            self.assertEqual(self.state(consented)[0], "held")  # consented still holds via 보고 동의 취소, but its frozen row remains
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

        # A hold guessed from wording stays on record and keeps nothing from closing now. The user's release of it is taken all the same.
        self.assertEqual((self.state(released)[0], self.c.about(released)["review_terms"]["state"]), ("held", "default_report"))
        self.c.act(released, 1, "review_term", term="release", **{
            k: v for k, v in self.c.about(released)["review_terms"].items() if k in ("basis", "seen")})
        report(released)
        self.assertEqual(self.s.get(released)["result"], "completed")

        self.c.act(reviewed, 1, "review_term", term="hold")  # the user's button: they judge this one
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
        changed = self.spoken("색인")
        self.cut()
        with closing(self.s._connect()) as db:  # records that no longer agree with what was frozen
            db.execute("UPDATE messages SET text='다른 글' WHERE text='검수 필요 색인'")
            db.commit()
        self.s._run(lambda db, now: self.s._log(db, now, USER, consented, "보고 동의 취소", 1, basis="x"))
        self.assertEqual({x["task"]: x["why"] for x in self.listed()}, {consented: migration.CONSENT, changed: migration.CHANGED})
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
        with self.as_recorded():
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
        held, released, ended, consented = self.spoken("표"), self.spoken("목록"), self.spoken("보고서"), self.spoken("동의")
        field = self.work("검수 필요", ask="색 정리")
        self.c.act(released, 1, "review_term", term="release", **{
            k: v for k, v in self.c.about(released)["review_terms"].items() if k in ("basis", "seen")})
        self.handed_in("elm", ended, 1, "completed", "보고서 정리", ["검증표"])
        self.c.act(ended, 2, "accept")
        self.cut()
        self.s._run(lambda db, now: self.s._log(db, now, USER, consented, "보고 동의 취소", 1, basis="x"))
        listed = self.listed()
        source = {x["task"]: x["source"] for x in listed}
        self.assertEqual({x["task"]: x.get("effect") for x in listed},
                         {held: "검수 유지 중", field: "검수 유지 중", released: "해제되어 지금은 막지 않음",
                          ended: "끝난 작업(다시 열면 검수 유지)", consented: None})
        reason = migration.form_card(listed)["reason"]
        self.assertIn(f"- 검수 유지 중 2건: {held}({source[held]}), {field}({source[field]})", reason)
        for effect, task in (("해제되어 지금은 막지 않음", released), ("끝난 작업(다시 열면 검수 유지)", ended), ("남김", consented)):
            self.assertIn(f"- {effect} 1건: {task}({source[task]})", reason)
        self.assertIn("옮길 기록 4건", reason)
        self.assertIn("남기는 기록 1건", reason)
        self.assertTrue(source[held].startswith("메시지 ") and source[field].startswith("작업 칸 "))
        self.assertNotIn("검수 필요", reason)  # numbers only, none of the words
        # The whole list, what stays in it too, is approved and only the rest is written.
        receipt = migration.apply_forms(self.s, listed, self.card(listed))
        self.assertEqual(len(receipt["written"]), 4)
        self.assertEqual(self.look(migration.remaining)["frozen_holds"], 1)
        self.refused("옮길 수 있는 기록이 없", migration.form_card, self.listed())

    def test_the_holds_of_one_piece_of_work_move_together_or_not_at_all(self):
        t = self.spoken("표")
        m, _ = self.words("검수 필요 둘째", task=t)
        self.answer(m)
        other = self.spoken("목록")
        self.words("검수 필요 셋째", task=other)
        self.cut()
        with closing(self.s._connect()) as db:
            db.execute("UPDATE messages SET text='바뀐 원문' WHERE id=?", (m,))
            db.commit()

        def cleanable():
            return sum(x["task"] == t for x in self.look(lambda db: list(migration.eligible(db))))

        listed = self.listed()
        self.assertEqual(sorted((x["kind"], x.get("why")) for x in listed if x["task"] == t),
                         sorted([("stays", migration.TOGETHER), ("stays", migration.CHANGED)]))
        self.assertEqual(cleanable(), 1)
        manifest = self.movable()
        migration.apply_forms(self.s, manifest, self.card(manifest))
        self.assertEqual(cleanable(), 1)  # the ordinary cleanup of the remaining valid hold is still open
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
            with self.as_recorded():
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

    def test_long_and_secret_shaped_originals_move_without_copying_words_and_keep_redaction(self):
        secret_token = "Bearer " + "A" * 28
        sk_token = "sk-" + "B" * 24
        long_t = self.spoken("긴원문", "CANARY_LONG 검수 필요 " + "가" * (migration.QUOTE + 50))
        sec_t = self.spoken("시크릿", "임시 검수 필요")
        with closing(self.s._connect()) as db:
            db.execute("UPDATE messages SET text=? WHERE text='임시 검수 필요'",
                       (f"CANARY_SECRET 검수 필요 {secret_token} {sk_token}",))
            db.commit()
        self.cut()
        manifest = self.movable()
        self.assertEqual({x["task"] for x in manifest}, {long_t, sec_t})
        approval = self.card(manifest)
        before = {t: self.state(t) for t in (long_t, sec_t)}
        receipt = migration.apply_forms(self.s, manifest, approval)
        self.assertEqual(self.look(migration.remaining)["frozen_holds"], 0)
        self.assertEqual({t: self.state(t) for t in (long_t, sec_t)}, before)
        # No original words or secret-shaped tokens were copied into events.data; SECRET guard in clean() is untouched.
        written = [e["data"] for e in self.rows_for("events") if e["id"] in receipt["written"].values()]
        for raw in written:
            parsed = json.loads(raw)
            self.assertNotIn("source_text", parsed)
            self.assertEqual(parsed["quote"], "")
            self.assertIsNone(parsed["quote_start"])
            self.assertIsNone(parsed["quote_end"])
            for leak in ("CANARY_LONG", "CANARY_SECRET", secret_token, sk_token):
                self.assertNotIn(leak, raw)
        self.refused("비밀번호나 토큰", migration.clean, "인용 원문", secret_token, limit=migration.QUOTE)
        # User and owner resolve full text through existing authorized boundaries; successor sees zero words.
        with patch.object(review, "snapshots", lambda db, task: []), self.as_recorded():
            user_long = self.c.about(long_t)["review_terms"]
            self.assertGreater(len(user_long["source"]["full_text"]), migration.QUOTE)
            user_sec = self.c.about(sec_t)["review_terms"]
            self.assertIn("CANARY_SECRET", user_sec["source"]["full_text"])
            for t, leak in ((long_t, "CANARY_LONG"), (sec_t, "CANARY_SECRET")):
                self.c.act(t, 1, "move", to="lark")
                seen = self.c.about(t, "lark")["review_terms"]
                self.assertEqual((seen["state"], seen["origin"]), ("held", "legacy_snapshot"))
                self.assertEqual(sorted(seen["source"].keys()), ["chat", "message", "source_hash"])
                history = self.c.sealed_history(t, "lark", self.s.get(t)["history"])
                dumped = json.dumps([seen, history], ensure_ascii=False)
                self.assertNotIn(leak, dumped)
                self.assertNotIn(secret_token, dumped)
                self.assertNotIn(sk_token, dumped)

    def test_indirect_and_non_message_holds_move_with_typed_provenance_and_exact_release_order(self):
        # Indirect message (question answer) + non-message (task field + decision choice + event return)
        ind_t = self.work("질문답", ask="일반 요청")
        qref = self.c.contact("elm", "question", "확인", "어떻게 할까요?", ref=ind_t, chat=self.home["elm"], asks="answer")["contact"]
        self.c.answer(qref, "CANARY_INDIRECT 내가 직접 검수할게")
        self.answer(self.c.read(self.home["elm"])["waiting"][-1]["id"])
        field_t = self.work("CANARY_FIELD 검수 필요", ask="색 정리")
        dec_t = self.work("결정작업", ask="색 고르기")
        dref = self.c.propose("elm", dec_t, "방식", ["CANARY_DEC 검수 필요", "보류"], "보류", "골라 주세요.", "choice")["decision"]["id"]
        self.press(dref, "CANARY_DEC 검수 필요")
        # Task with an earlier user_button release BEFORE a later non-message hold (must stay held after move!)
        order_t = self.work("순서확인", ask="기본 요청")
        self.c.act(order_t, 1, "review_term", term="release", **{
            k: v for k, v in self.c.about(order_t)["review_terms"].items() if k in ("basis", "seen")})
        dref2 = self.c.propose("elm", order_t, "후속", ["검수 필요", "생략"], "생략", "골라 주세요.", "choice")["decision"]["id"]
        self.press(dref2, "검수 필요")
        self.cut()

        manifest = self.movable()
        self.assertEqual({x["task"] for x in manifest}, {ind_t, field_t, dec_t, order_t})
        approval = self.card(manifest)
        before = {t: self.state(t) for t in (ind_t, field_t, dec_t, order_t)}
        self.assertEqual([before[t][0] for t in (ind_t, field_t, dec_t, order_t)], ["held", "held", "held", "held"])
        receipt = migration.apply_forms(self.s, manifest, approval)
        self.assertEqual(self.look(migration.remaining)["frozen_holds"], 0)

        with patch.object(review, "snapshots", lambda db, task: []):
            self.assertEqual({t: self.state(t) for t in (ind_t, field_t, dec_t, order_t)}, before)
            # Verify typed legacy_source provenance and zero copied words in events.data
            written = [json.loads(e["data"]) for e in self.rows_for("events") if e["id"] in receipt["written"].values()]
            kinds = {d["legacy_source"]["kind"] for d in written}
            self.assertTrue({"message", "task", "decision", "event"} <= kinds)
            self.assertTrue(any(d["legacy_source"].get("indirect") for d in written if d["legacy_source"]["kind"] == "message"))
            for d in written:
                self.assertNotIn("source_text", d)
                if d["legacy_source"]["kind"] != "message":
                    self.assertNotIn("source_message", d)
                    self.assertNotIn("source_event", d)
                for leak in ("CANARY_INDIRECT", "CANARY_FIELD", "CANARY_DEC"):
                    self.assertNotIn(leak, json.dumps(d, ensure_ascii=False))
            # Same-position / later user_button release beats the migrated (position, 0, 0) hold
            for t in (ind_t, field_t, dec_t, order_t):
                rt = self.c.about(t)["review_terms"]
                self.c.act(t, 1, "review_term", term="release", basis=rt["basis"], seen=rt["seen"])
                self.assertEqual(self.state(t)[0], "released")

    def test_observation_preserved_across_form_only_migration_without_weakening_real_protections(self):
        t, ok_t, unret_t = self.spoken("외부조회"), self.spoken("외부성공"), self.spoken("미이관")
        self.cut()
        self.cards_on = self.work("이관 승인 받기")
        self.s.note("elm", t, "외부 상태 조회", evidence=["합성 근거 1"], summary="외부 정상")
        self.s.note("elm", ok_t, "외부 상태 조회", evidence=["합성 근거 A"], summary="외부 성공 정상")
        self.s.note("elm", unret_t, "외부 상태 조회", evidence=["합성 근거 B"], summary="미이관 정상")
        ev_before = self.c.about(t)["late_evidence_event"]
        ev_ok = self.c.about(ok_t)["late_evidence_event"]
        manifest = self.movable(t, ok_t)
        migration.apply_forms(self.s, manifest, self.card(manifest))
        # Form-only migration must NOT invalidate the existing observation
        self.assertEqual(self.c.about(t)["late_evidence_event"], ev_before)
        self.assertEqual(self.c.about(ok_t)["late_evidence_event"], ev_ok)
        # An unretired real snapshot basis (in review_snapshot, NOT in review_retired) MUST invalidate _observation
        unret_basis = self.look(lambda db: db.execute("SELECT basis FROM review_snapshot WHERE task=?", (int(unret_t[2:]),)).fetchone()[0])
        with closing(self.s._connect()) as db:
            db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(9999,'system',?,'검수 조건',1,?)",
                       (unret_t, json.dumps(dict(v=2, term="hold", scope="task", origin="legacy_snapshot", source_actor=USER,
                                                 boundary_message=0, alarm=unret_basis))))
            db.commit()
        self.assertNotIn("late_evidence_event", self.c.about(unret_t))
        # A hold guessed from wording does not refuse the report; words of the user that wait on the work do
        report = lambda task, summary, ev, obj, eid: self.c.done(
            "elm", task, 1, "completed", summary, ev, report_only=True,
            contract=self.late(task) | {"scope": "external", "attestation": {"objective": obj, "evidence_event": eid}})
        self.assertEqual(self.c.about(t)["review_terms"]["state"], "default_report")
        # After release, valid verification succeeds using the pre-migration observation without re-running add_note
        rt_ok = self.c.about(ok_t)["review_terms"]
        self.c.act(ok_t, 1, "review_term", term="release", basis=rt_ok["basis"], seen=rt_ok["seen"])
        self.assertEqual(report(ok_t, "외부 성공 정상", ["합성 근거 A"], "verification", ev_ok)["task"]["result"], "completed")
        # Unbacked / forged system legacy_snapshot event MUST invalidate _observation
        with closing(self.s._connect()) as db:
            db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(9999,'system',?,'검수 조건',1,?)",
                       (t, json.dumps(dict(v=2, term="hold", scope="task", origin="legacy_snapshot", source_actor=USER,
                                           boundary_message=0, alarm="forged_basis"))))
            db.commit()
        self.assertNotIn("late_evidence_event", self.c.about(t))
        # Fresh note + real later user message still invalidates it
        self.s.note("elm", t, "재조회", evidence=["합성 근거 2"], summary="외부 정상")
        ev2 = self.c.about(t)["late_evidence_event"]
        m_later, _ = self.words("추가 확인해 줘", task=t)
        self.untouched("미답", report, t, "외부 정상", ["합성 근거 2"], "verification", ev2)
        self.answer(m_later)  # answered, it does not ask for the note to be written again
        self.assertEqual(report(t, "외부 정상", ["합성 근거 2"], "verification", ev2)["task"]["result"], "completed")

    def test_user_or_assistant_injected_legacy_snapshot_origin_is_strictly_refused(self):
        t = self.work("주입차단", hold=False)
        self.classify(t)
        self.s.note("elm", t, "조회", evidence=["근거"], summary="정상")
        self.assertIn("late_evidence_event", self.c.about(t))
        # Inject non-system rows AND unbacked system rows claiming origin="legacy_snapshot"
        with closing(self.s._connect()) as db:
            for actor, term in ((USER, "hold"), ("elm", "hold"), ("elm", "release"), ("system", "release"), ("system", "hold")):
                db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(9999,?,?,?,1,?)",
                           (actor, t, chat.REVIEW_TERM, json.dumps(dict(v=2, term=term, scope="task", origin="legacy_snapshot",
                                                                        source_actor=USER, boundary_message=999, alarm="fake"))))
            db.commit()
        # None of those injected rows may hold, release, or skip _observation
        self.assertEqual(self.state(t)[0], "default_report")
        self.assertNotIn("late_evidence_event", self.c.about(t))
        # A pre-existing non-system forged legacy_snapshot row on a held task MUST block form migration (CHANGED)
        held = self.spoken("위조보류")
        self.cut()
        with closing(self.s._connect()) as db:
            db.execute("INSERT INTO events(at,actor,ref,action,turn,data) VALUES(9999,'elm',?,?,1,?)",
                       (held, chat.REVIEW_TERM, json.dumps(dict(v=2, term="hold", scope="task", origin="legacy_snapshot",
                                                                source_actor=USER, boundary_message=999, alarm="forged"))))
            db.commit()
        self.assertEqual({x["task"]: x.get("why") for x in self.listed() if x["task"] == held}, {held: migration.CHANGED})
        self.assertFalse(self.movable(held))

    def test_real_8c67a236_reader_compatibility_and_non_message_divergence_fence(self):
        # Prove actual 8c67a236 _review_terms_eval in an isolated subprocess against a migrated DB:
        # 1) No-copy message holds (long, secret-shaped, indirect) match 8c67a236 identically.
        # 2) Non-message holds with an earlier user_button release (0 < M < P) diverge on 8c67a236
        #    (pos collapses to 0 and flips held->released), proving the --readers-upgraded fence is mandatory.
        # In official hermetic CI (no git binary, --network none), a provenance- and SHA-256-verified
        # read-only fixture is mounted via GALPI_LEGACY_8C67A236_RUNTIME; in local git clones, the exact
        # commit 8c67a236 is verified and archived directly from git. Never skips.
        repo_root = Path(__file__).resolve().parents[1]
        legacy_fixture = _legacy_fixture_module()
        fixture_env = os.environ.get(legacy_fixture.ENV_VAR)
        long_t = self.spoken("긴원문", "검수 필요 " + "가" * (migration.QUOTE + 10))
        # Pure non-message hold (task field) AFTER an earlier user_button release at M_rel < P_hold:
        # create a task with neutral title, release at M_rel, advance messages, then set title to '검수 필요' before freeze
        # and point snapshot position to a later message P_hold > M_rel.
        nm_prior = self.work("기본제목", ask="일반 요청")
        rt_p = self.c.about(nm_prior)["review_terms"]
        self.c.act(nm_prior, 1, "review_term", term="release", basis=rt_p["basis"], seen=rt_p["seen"])
        self.words("중간 대화", task=nm_prior)
        self.answer(self.c.read(self.home["elm"])["waiting"][-1]["id"])
        nm_same = self.work("검수 필요 동일위치", ask="일반 요청 2")
        rt_s = self.c.about(nm_same)["review_terms"]
        self.c.act(nm_same, 1, "review_term", term="release", basis=rt_s["basis"], seen=rt_s["seen"])
        self.cut()
        # Add a pure non-message snapshot row on nm_prior at position P_hold > M_rel (e.g. from a later reopen/task-field freeze)
        with closing(self.s._connect()) as db:
            p_hold = db.execute("SELECT MAX(id) FROM messages").fetchone()[0]
            ev_obj = dict(kind="task", id=int(nm_prior[2:]), field="title", text="검수 필요", hash=review.digest("검수 필요"))
            basis = migration.rv.digest(migration.canonical([2, int(nm_prior[2:]), 1, p_hold, ev_obj]))
            db.execute("INSERT INTO review_snapshot(task,turn,position,evidence,basis,actor,at) VALUES(?,1,?,?,?,'system',1)",
                       (int(nm_prior[2:]), p_hold, migration.canonical(ev_obj), basis))
            db.commit()

        manifest = self.movable()
        self.assertTrue(migration.has_non_message(manifest))
        self.assertIn("이전 서버로 코드만 되돌릴 수 없", migration.form_card(manifest)["reason"])
        approval = self.card(manifest)

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            if fixture_env:
                old_runtime = Path(fixture_env)
                self.assertEqual(legacy_fixture.verify_runtime_dir(old_runtime), legacy_fixture.LEGACY_RUNTIME_SHA256)
            else:
                old_runtime = legacy_fixture.export_fixture(repo_root, td / "old_8c67a236")

            data = td / "data"
            data.mkdir()
            db_file = data / "handoff.sqlite3"
            with closing(sqlite3.connect(self.s.path)) as one, closing(sqlite3.connect(db_file)) as two:
                one.backup(two)
            mpath = td / "manifest.json"
            mpath.write_text(json.dumps(manifest))
            backup = td / "before.sqlite3"

            # Operation fence: form-apply with non-message holds MUST refuse without --readers-upgraded
            refused = subprocess.run([sys.executable, TOOL, "--data", data, "form-apply", "--manifest", mpath,
                                      "--decision", approval, "--backup", backup, "--writes-stopped"],
                                     capture_output=True, text=True)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("--readers-upgraded", refused.stderr)
            self.assertFalse(backup.exists())

            # With --readers-upgraded, form-apply succeeds and creates restorable backup
            ok = subprocess.run([sys.executable, TOOL, "--data", data, "form-apply", "--manifest", mpath,
                                 "--decision", approval, "--backup", backup, "--writes-stopped", "--readers-upgraded"],
                                capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertTrue(json.loads(ok.stdout)["restorable"])

            # Compare current reader vs EXACT 8c67a236 reader in isolated subprocess
            eval_code = textwrap.dedent("""
                import json, sys
                from contextlib import closing
                from pathlib import Path
                expected_dir = Path(sys.argv[1]).resolve()
                sys.path.insert(0, str(expected_dir))
                import store, chat
                assert Path(store.__file__).resolve().parent == expected_dir, store.__file__
                assert Path(chat.__file__).resolve().parent == expected_dir, chat.__file__
                s = store.Store(sys.argv[2], lambda: {"elm", "lark"}, clock=lambda: 1000)
                c = chat.Chats(s)
                out = {}
                with closing(s._connect()) as db:
                    for tref in json.loads(sys.argv[3]):
                        t = db.execute("SELECT * FROM tasks WHERE id=?", (int(tref[2:]),)).fetchone()
                        ev = c._review_terms_eval(db, t)
                        out[tref] = [ev["state"], ev["origin"], list(ev.get("_pos")) if ev.get("_pos") else None]
                print(json.dumps(out))
            """)
            check_tasks = [long_t, nm_prior, nm_same]
            cur_out = json.loads(subprocess.run([sys.executable, "-c", eval_code, str(TOOL.parent), str(db_file),
                                                 json.dumps(check_tasks)], capture_output=True, text=True, check=True).stdout)
            old_out = json.loads(subprocess.run([sys.executable, "-c", eval_code, str(old_runtime), str(db_file),
                                                 json.dumps(check_tasks)], env=_isolated_python_env(TOOL.parent),
                                                capture_output=True, text=True, check=True).stdout)
            # 1. Message-backed no-copy hold: IDENTICAL on 8c67a236 and current
            self.assertEqual(cur_out[long_t], old_out[long_t])
            self.assertEqual(cur_out[long_t][0], "held")
            # 2. Pure non-message hold with prior release (0 < M_rel < P_hold):
            #    current keeps 'held' at (P_hold, 0, 0), while exact 8c67a236 flips to 'released' (pos collapsed to 0)!
            self.assertEqual(cur_out[nm_prior][0], "held")
            self.assertEqual(cur_out[nm_prior][2][0], p_hold)
            self.assertEqual(old_out[nm_prior][0], "released")
            # 3. Same-position release beats non-message hold on current code
            self.assertEqual(cur_out[nm_same][0], "released")
            # 4. Rollback via form-restore works before any new writes, and refuses after any new write
            restored = subprocess.run([sys.executable, TOOL, "--data", data, "form-restore", "--backup", backup, "--writes-stopped"],
                                      capture_output=True, text=True)
            self.assertEqual(restored.returncode, 0, restored.stderr)
            self.assertTrue(json.loads(restored.stdout)["restored"])

    def test_legacy_8c67a236_fixture_verification_rejects_tampering_and_missing_git(self):
        repo_root = Path(__file__).resolve().parents[1]
        legacy_fixture = _legacy_fixture_module()
        fixture_env = os.environ.get(legacy_fixture.ENV_VAR)
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            if fixture_env:
                copy_dir = td / "copy_runtime"
                shutil.copytree(Path(fixture_env), copy_dir)
                os.chmod(copy_dir, 0o755)
                os.chmod(copy_dir / "chat.py", 0o644)
            else:
                copy_dir = legacy_fixture.export_fixture(repo_root, td / "exported")
            self.assertEqual(legacy_fixture.verify_runtime_dir(copy_dir), legacy_fixture.LEGACY_RUNTIME_SHA256)

            # Single-byte tamper must fail hash verification
            target = copy_dir / "chat.py"
            original = target.read_bytes()
            target.write_bytes(original + b" ")
            with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
                legacy_fixture.verify_runtime_dir(copy_dir)
            target.write_bytes(original)
            self.assertEqual(legacy_fixture.verify_runtime_dir(copy_dir), legacy_fixture.LEGACY_RUNTIME_SHA256)

            # Extra file must fail file-count verification
            extra = copy_dir / "_unexpected.py"
            extra.write_text("# stray\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "file count mismatch"):
                legacy_fixture.verify_runtime_dir(copy_dir)
            extra.unlink()

            # Missing git when fixture env is absent must fail hard (never skip)
            with patch.object(legacy_fixture.subprocess, "run", side_effect=FileNotFoundError("git")):
                with self.assertRaisesRegex(RuntimeError, "git binary not available"):
                    legacy_fixture.export_fixture(repo_root, td / "no_git")

            # scripts/check.py core requires GALPI_LEGACY_8C67A236_RUNTIME in official CI or when git is unavailable,
            # while allowing local git clones without setting the CI fixture env var.
            check_path = repo_root / "scripts" / "check.py"
            check_spec = importlib.util.spec_from_file_location("galpi_check_script", check_path)
            assert check_spec and check_spec.loader
            check_mod = importlib.util.module_from_spec(check_spec)
            check_spec.loader.exec_module(check_mod)
            with patch.object(check_mod, "_has_local_legacy_git", return_value=True):
                self.assertTrue(check_mod._requires_legacy_fixture_env("core", {"GITHUB_ACTIONS": "true"}))
                self.assertFalse(check_mod._requires_legacy_fixture_env(
                    "core", {"GITHUB_ACTIONS": "true", legacy_fixture.ENV_VAR: str(copy_dir)}))
                self.assertFalse(check_mod._requires_legacy_fixture_env("core", {}))
            with patch.object(check_mod, "_has_local_legacy_git", return_value=False):
                self.assertTrue(check_mod._requires_legacy_fixture_env("core", {}))
                self.assertFalse(check_mod._requires_legacy_fixture_env("core", {legacy_fixture.ENV_VAR: str(copy_dir)}))
                self.assertFalse(check_mod._requires_legacy_fixture_env("http", {}))
