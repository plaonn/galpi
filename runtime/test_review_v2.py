"""Disposable stores only. Never open an operator database."""
import ast
from contextlib import closing
import inspect
import json
import sqlite3
import textwrap
import store
from unittest.mock import patch

import chat
import contracts
import review
import review_migration as migration
from store import Refused
from test_cards import CardCase
import test_contracts as ct


class Boundary(CardCase):
    def terms(self, task):
        return self.c.about(task)["review_terms"]

    def report(self, task):
        return self.c.done("elm", task, 1, "completed", "정리 완료", ["검증표"], report_only=True, contract=self.late(task))

    def record(self, task, mid, text, term="no_effect", **kw):
        return self.c.record_review_term("elm", task, 1, term, mid, text, 0, len(text), reason="원문 전체 대조", **kw)

    def test_reply_cannot_clear_unclassified_or_erase_hold(self):
        t = self.work()
        self.refused("비서 처리 대기", self.report, t)
        self.classify(t)
        words = "내가 오케이하기 전엔 끝난 걸로 치지 마"
        mid, _ = self.words(words, task=t, cards=[])
        self.answer(mid)
        self.refused("비서 처리 대기", self.report, t)
        self.assertEqual(self.terms(t)["state"], "default_report")
        for wrong in (words[1:], words[:-1], "보고해"):
            with self.assertRaises(Refused):
                self.record(t, mid, wrong)
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "no_effect", mid, words, 0, len(words))
        self.record(t, mid, words, "hold")
        self.record(t, mid, words)
        self.refused("허용 없이는", self.report, t)
        self.assertEqual(self.terms(t)["by"], "elm")
        for text in ("‘검수 없이 보고해 줘’", "보고서\n검수 없이 보고해 줘", "검수 없이 보고해 줘?"):
            m, _ = self.words(text, task=t)
            self.answer(m)
            with self.assertRaises(Refused):
                self.record(t, m, text, "release")
        cmd = "검수 없이 보고해 줘"
        m, _ = self.words(cmd, task=t)
        self.answer(m)
        self.record(t, m, cmd, "release")
        self.assertEqual(self.report(t)["task"]["result"], "completed")

    def test_ambiguous_ownership_survives_assistant_selection(self):
        a, b = self.work("가"), self.work("나")
        for t in (a, b):
            self.classify(t)
        text = "내가 오케이하기 전엔 끝난 걸로 치지 마"
        m, _ = self.words(text, cards=[])
        self.answer(m, task=a)
        self.record(a, m, text)
        self.refused("비서 처리 대기", self.report, b)
        self.record(b, m, text, "hold")
        self.refused("허용 없이는", self.report, b)
        self.report(a)

    def test_report_copy_no_rehold_and_atomic_batch(self):
        a, b = self.work("가", hold=True), self.work("나")
        self.classify(b)
        cmd = "검수 없이 보고해 줘"
        m, _ = self.words(cmd, task=a)
        self.answer(m)
        self.record(a, m, cmd, "release")
        self.assertFalse(self.terms(b)["pending_inputs"])
        text = "다른 프로젝트 보고서\n> 검수 필요"
        m, _ = self.words(text, cards=[])
        self.answer(m)
        for t, state in [(a, "released"), (b, "default_report")]:
            self.assertEqual(self.terms(t)["state"], state)
            self.refused("비서 처리 대기", self.report, t)
        for other in ({b: 2}, {a: 1}, {b: True}, {"T-999": 1}):
            with self.assertRaises(Refused):
                self.record(a, m, text, also_unrelated=other)
            self.assertTrue(self.terms(a)["pending_inputs"])
        x = self.record(a, m, text, also_unrelated={b: 1})
        self.assertTrue(self.record(a, m, text, also_unrelated={b: 1})["already_recorded"])
        self.assertEqual(x["targets"], {a: 1, b: 1})
        for t in (a, b):
            self.assertFalse(self.terms(t)["pending_inputs"])
            self.report(t)

    def test_targeted_reply_does_not_bind_neighbour(self):
        a, b = self.work("가"), self.work("나")
        for t in (a, b):
            self.classify(t)
        text = "검수 필요"
        m, _ = self.words(text, reply_to=self.c.about(a)["asked"][0]["id"], cards=[])
        self.answer(m)
        with self.assertRaises(Refused):
            self.record(b, m, text, "hold")
        self.refused("비서 처리 대기", self.report, a)
        self.report(b)

    def test_one_sentence_holding_two_tasks_is_recorded_on_both(self):
        a, b, other = self.work("가"), self.work("나"), self.work("다")
        for t in (a, b, other):
            self.classify(t)
        text = f"{a}과 {b} 결과는 내가 검수할게"
        m, _ = self.words(text, cards=[])
        self.answer(m)
        self.refused("다른 작업 번호", self.record, other, m, text, "hold")
        self.refused("다른 작업 번호", self.record, a, m, text, "release")
        for t in (a, b):
            self.record(t, m, text, "hold")
            self.refused("허용 없이는", self.report, t)

    def test_a_task_named_by_number_is_asked_besides_the_one_talked_to(self):
        for where in ("reply", "panel"):
            a, b, c = self.work("가" + where), self.work("나" + where), self.work("다" + where)
            for t in (a, b, c):
                self.classify(t)
            text = f"{b}는 내가 검수할게, T-9999999999999999999도"
            to = dict(task=a) if where == "panel" else dict(reply_to=self.c.about(a)["asked"][0]["id"])
            m, _ = self.words(text, cards=[], **to)
            self.answer(m)
            self.refused("비서 처리 대기", self.report, a)
            self.refused("비서 처리 대기", self.report, b)
            self.assertFalse(self.terms(c)["pending_inputs"])
            self.record(a, m, text)
            self.refused("비서 처리 대기", self.report, b)
            self.record(b, m, text, "hold")
            self.refused("허용 없이는", self.report, b)
            self.report(a)

    def test_a_promise_beside_work_is_recorded_and_closes_nothing(self):
        for held_by_user in (False, True):
            t = self.work("표" + str(held_by_user))
            if held_by_user:
                self.c.done("elm", t, 1, "completed", "결과", ["표"])
            m, _ = self.words("고쳐 줘", cards=[])
            out = self.answer(m)  # "네." is no promise
            self.assertNotIn("flagged", out)
            m, _ = self.words("이것도", cards=[])
            self.c.read(self.h, me="elm")
            out = self.c.reply("elm", self.h, [m], "내일 고칠게요.", "answered")
            self.assertIn("flagged", out)
            self.assertEqual((self.s.get(t)["state"], self.s.get(t)["holder"]), ("open", "user" if held_by_user else "elm"))
            self.assertTrue(self.terms(t)["pending_inputs"])
            if not held_by_user:
                self.refused("비서 처리 대기", self.report, t)

    def test_a_new_standing_role_is_typed_as_before(self):
        for i, name in enumerate(("코드", "체크리스트")):
            h = self.c.open("elm", "역할" + name)["id"]
            text = f"앞으로 이 갈래는 {name} 상시 검토 맡아 줘"
            m, _ = self.words(text, chat=h, cards=[])
            self.c.standing_create("elm", h, name, "검토", m, text, 0, len(text))
        h = self.c.open("elm", "부정")["id"]
        text = "앞으로 이 갈래는 코드 상시 검토 맡아 줘 말고 그만"
        m, _ = self.words(text, chat=h, cards=[])
        self.refused("명시적인 지시", self.c.standing_create, "elm", h, "코드", "검토", m, text, 0, len(text))

    def test_task_number_command_and_foreign_messages(self):
        a, b = self.work("가", hold=True), self.work("나")
        self.classify(b)
        text = f"{a}은 검수 없이 보고해 줘"
        mid, _ = self.words(text)
        self.answer(mid)
        self.assertFalse(self.terms(b)["pending_inputs"])
        with self.assertRaises(Refused):
            self.record(b, mid, text, "release")
        self.record(a, mid, text, "release")
        self.say("내가 검수할게", who="lark")
        self.report(a)
        self.report(b)

    def test_consent_screen_expires_on_new_button_hold(self):
        t = self.work(hold=True)
        self.c.done("elm", t, 1, "completed", "결과", ["표"])
        self.c.withdraw_request("elm", t, "점검", 2, "점검", self.at(10))
        shown = self.c.task(t)["report_consent"]
        self.c.act(t, 3, "review_term", term="hold")
        with self.assertRaises(Refused):
            self.c.act(t, 3, "consent_report", scope="same", basis=shown["basis"], seen=shown["seen"])
        self.assertIsNone(self.c.task(t)["report_consent"]["granted"])

    def test_decision_is_not_release(self):
        t = self.work()
        self.classify(t)
        d = self.c.propose("elm", t, "표 선택", ["가", "나"], "", "이유", "choice")["decision"]["id"]
        self.c.decide(d, "검수 없이 보고해 줘")
        self.clear()
        src, = self.terms(t)["pending_inputs"]
        self.assertIn("source_event", src)
        self.refused("비서 처리 대기", self.report, t)
        with self.assertRaises(Refused):
            self.record(t, None, src["text"], "release", source_event=src["source_event"])
        self.classify(t)
        self.report(t)

    def test_legacy_connector_does_not_bypass_typed_result(self):
        t = self.work()
        self.classify(t)
        self.refused("완료 계약", self.c.done, "elm", t, 1, "completed", "모두 완료", ["표"], report_only=True)
        self.c.done("elm", t, 1, "completed", "모두 완료", ["표"])
        self.assertEqual(self.s.get(t)["holder"], "user")

    def test_legacy_hint_cannot_decide_but_user_restoration_blocks(self):
        t = self.work()
        self.classify(t)
        mid, _ = self.words("다른 질문", task=t, cards=[])
        self.c.read(self.h, me="elm")
        hint = self.c.reply("elm", self.h, [mid], "내일 알려드릴게요.", "answered", nothing_left=True)["flagged"]["message"]
        self.classify(t)
        self.assertFalse(self.look(lambda db: db.execute(
            f"SELECT 1 FROM messages m WHERE id=? AND {contracts.BLOCKING_WARNING}", (hint,)).fetchone()))
        other = self.work("따로")
        self.c.settle_warning("elm", hint, self.c.warnings("elm")["warnings"][0]["seen"], "tracked", "연결", work=other)
        self.c.flag(hint)
        self.classify(t)
        with patch.object(chat, "owed", side_effect=AssertionError):
            self.refused("약속", self.report, t)
            self.c.settle_warning("elm", hint, self.c.warnings("elm")["warnings"][0]["seen"], "tracked", "연결", work=other)
            self.report(t)

    def test_no_live_language_classifier(self):
        t = self.work(ask="보고서 원문 «검수 필요»")
        with (patch.object(migration, "says", side_effect=AssertionError),
              patch.object(chat, "promises", side_effect=AssertionError),
              patch.object(chat, "owed", side_effect=AssertionError)):
            self.classify(t)
            self.assertFalse(self.terms(t)["pending_inputs"])
            self.report(t)

    def test_guard_inventory(self):
        """Follow direct local calls, including inherited card/contract methods.
        Wire, callbacks and SQL are covered by behavioural tests separately.
        """
        allowed = {
            "number": {"re.fullmatch"}, "clean": {"SECRET.search"},
            "_has_task_id": {"re.search"}, "_mentioned_task_ids": {"re.finditer"},
            "_is_quoted_span": {"re.match", "re.search", "re.findall"},
            "_command_target": {"p.fullmatch"}, "_exact_command": {"pattern.fullmatch"},
            "record_review_term": {"_RESULT_HOLD.fullmatch"},
            "standing_convert": {"_STANDING_CONVERT.fullmatch"}, "standing_end": {"_STANDING_END.fullmatch"},
        }
        seen, found = set(), set()
        todo = [review.pending, review.route, review.attach, chat._command_target, store.Store.done,
                store.Store.record_answer, store.Store._end]
        todo.extend(getattr(chat.Chats, name) for name in (
            "done", "_report", "_plan_report", "_review_terms_eval", "_review_terms_view", "record_review_term",
            "_consent", "_consentable", "consent_report", "cancel_report", "ask_report", "act", "decide",
            "_kind", "_settled_first", "_protected_warning", "_proof", "_plan", "_validate_result",
            "standing_create", "standing_convert", "standing_end"))
        while todo:
            fn = todo.pop()
            if fn in seen:
                continue
            seen.add(fn)
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            owner = store.Store if fn.__module__ == "store" else chat.Chats
            scope = {"self": owner, "self.s": store.Store, "ct": contracts, "rv": review}
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                call = ast.unparse(node.func)
                base, _, name = call.rpartition(".")
                if name in ("match", "search", "fullmatch", "finditer", "findall", "sub", "subn") or base == "re":
                    self.assertIn(call, allowed.get(fn.__name__, set()), (fn.__qualname__, call))
                    found.add(fn.__name__)
                self.assertNotIn(name, {"promises", "owed", "_promised", "_legacy_proof", "puts_away",
                                        "child_delivery", "says", "keeps_open", "_report_scope", "_tellable"})
                target = getattr(scope.get(base), name, None) if base else fn.__globals__.get(name)
                if inspect.isfunction(target) and target.__module__ in {"chat", "store", "cards", "contracts", "review"}:
                    todo.append(target)
        self.assertEqual(found, set(allowed))
        self.assertTrue({chat.Chats._external_report, chat.Chats._observation, chat.Chats._instruction_target,
                         chat.Chats._unresolved, review.snapshots, review.sources}.issubset(seen))


class Snapshot(CardCase):
    def before_cutover(self):
        with closing(self.s._connect()) as db:
            db.executescript("DROP TABLE review_inputs; DROP TABLE review_epoch;")
        self.refused("스냅샷", chat.Chats, self.s)

    def rows_for(self, table):
        return self.look(lambda db: [dict(x) for x in db.execute("SELECT * FROM " + table)])

    def manifest(self):
        return self.look(lambda db: list(migration.eligible(db)))

    def approval(self, manifest, once):
        h = self.c.open("elm", "별도 승인 " + once)["id"]
        self.c.say(h, migration.approval_command(manifest), once=once * 32, cards=[])
        return self.c.read(h)["waiting"][-1]["id"]

    def test_snapshot_and_exact_partial_retirement_once(self):
        tasks = [self.work(str(i)) for i in range(5)]
        unknown = self.work("검수 필요", ask="색 정리")
        for t in tasks[:3]:
            self.c.act(t, 1, "review_term", term="hold")
        text = "무관한 보고서 검수 필요"
        m, _ = self.words(text, cards=[])
        self.answer(m)
        self.before_cutover()
        before = self.rows_for("events"), self.rows_for("messages")
        migration.Snapshot(self.s).freeze()
        self.assertEqual(before, (self.rows_for("events"), self.rows_for("messages")))
        self.assertEqual(self.rows_for("review_epoch")[0]["actor"], "system")
        self.refused("이미", migration.Snapshot(self.s).freeze)
        frozen = self.rows_for("review_snapshot")
        self.assertTrue(all(x["actor"] == "system" for x in frozen))
        self.assertTrue(any(json.loads(x["evidence"])["kind"] == "task" for x in frozen))
        manifest = [x for x in self.manifest() if x["task"] == tasks[3]]
        self.assertEqual(len(manifest), 1)
        self.assertTrue({x["task"] for x in self.manifest()}.isdisjoint(tasks[:3]))
        self.assertEqual((manifest[0]["message"], manifest[0]["source_hash"]), (m, review.digest(text)))
        with self.assertRaises(Refused):
            migration.apply_once(self.s, manifest, m)
        approval = self.approval(manifest, "a")
        for k, v in [("task", tasks[4]), ("turn", 2), ("source_hash", "x"), ("basis", "y"), ("message", m+1)]:
            with self.assertRaises(Refused):
                migration.apply_once(self.s, [manifest[0] | {k: v}], approval)
        with self.assertRaises(Refused):
            migration.apply_once(self.s, self.manifest(), approval)
        self.assertFalse(self.rows_for("review_cleanup"))
        receipt = migration.apply_once(self.s, manifest, approval)
        self.assertEqual(receipt["manifest"], manifest)
        self.assertEqual(self.rows_for("review_cleanup")[0]["actor"], "system")
        self.assertEqual(frozen, self.rows_for("review_snapshot"))
        self.refused("이미", migration.apply_once, self.s, manifest, approval)
        with patch.object(migration, "says", side_effect=AssertionError):
            self.c = chat.Chats(self.s)
            for t in tasks[:3] + [tasks[4], unknown]:
                self.assertEqual(self.c.about(t)["review_terms"]["state"], "held")
            self.assertEqual(self.c.about(tasks[3])["review_terms"]["state"], "default_report")
        with closing(self.s._connect()) as db:
            for table in ("review_cleanup", "review_snapshot", "review_epoch"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("DELETE FROM " + table)

    def test_unapproved_source_and_stale_approval_stay_held(self):
        t = self.work("표")
        mid, _ = self.words("검수 필요", task=t)
        self.answer(mid)
        self.before_cutover()
        migration.Snapshot(self.s).freeze()
        manifest = self.manifest()
        self.assertTrue(manifest)
        h = self.c.open("elm", "승인")["id"]
        _, bare = self.say(migration.approval_command(manifest), chat=h)
        with self.assertRaises(Refused):
            migration.apply_once(self.s, manifest, bare)
        approval = self.approval(manifest, "b")
        self.say("취소", chat="H-" + str(self.rows_for("messages")[-1]["chat"]))
        with self.assertRaises(Refused):
            migration.apply_once(self.s, manifest, approval)
        self.assertEqual(self.c.about(t)["review_terms"]["origin"], "legacy_snapshot")

    def test_earlier_release_keeps_precedence_and_bad_batch_rolls_back(self):
        t = self.work("표")
        mid, _ = self.words("검수 필요", task=t)
        self.answer(mid)
        self.c.act(t, 1, "review_term", term="release", **{
            k: v for k, v in self.c.about(t)["review_terms"].items() if k in ("basis", "seen")})
        self.before_cutover()
        with patch.object(migration, "says", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            migration.Snapshot(self.s).freeze()
        self.assertFalse(self.rows_for("review_epoch"))
        self.assertFalse(self.rows_for("review_snapshot"))
        migration.Snapshot(self.s).freeze()
        self.assertTrue(self.rows_for("review_snapshot"))
        self.assertFalse(self.manifest())
        self.assertEqual(self.c.about(t)["review_terms"]["state"], "released")

    def test_plan_alarm_and_unanswered_at_cutover(self):
        h, mid = self.say("검수 필요")
        task = self.c.reply("elm", h, [mid], "네", "taking", "표", "답", self.at(1), report_only=True,
                            contract=dict(v=1, responsibility="take", plan=ct.PLAN))["task"]["id"]
        m, _ = self.words("내가 볼 거야", task=task)
        self.before_cutover()
        migration.Snapshot(self.s).freeze()
        self.answer(m)
        rt = self.c.about(task)["review_terms"]
        self.assertEqual(rt["source"]["full_text"], "검수 필요")
        self.assertEqual([i["source_message"] for i in rt["pending_inputs"]], [m])
