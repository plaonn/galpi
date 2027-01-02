"""Disposable stores only. Never open an operator database."""
import ast
from contextlib import closing
import inspect
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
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
        self.assertTrue(self.terms(t)["pending_inputs"])
        self.classify(t)
        words = "내가 오케이하기 전엔 끝난 걸로 치지 마"
        mid, _ = self.words(words, task=t, cards=[])
        self.answer(mid)
        self.assertTrue(self.terms(t)["pending_inputs"])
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
        self.assertTrue(self.terms(b)["pending_inputs"])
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
            self.assertTrue(self.terms(t)["pending_inputs"])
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
        self.assertTrue(self.terms(a)["pending_inputs"])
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
            self.assertTrue(self.terms(a)["pending_inputs"])
            self.assertTrue(self.terms(b)["pending_inputs"])
            self.assertFalse(self.terms(c)["pending_inputs"])
            self.record(a, m, text)
            self.assertTrue(self.terms(b)["pending_inputs"])
            self.record(b, m, text, "hold")
            self.refused("허용 없이는", self.report, b)
            self.report(a)

    def test_a_promise_beside_work_is_recorded_and_closes_nothing(self):
        for held_by_user in (False, True):
            t = self.work("표" + str(held_by_user))
            if held_by_user:
                self.c.act(t, 1, "review_term", term="hold")
                self.c.done("elm", t, 1, "completed", "결과", ["표"])
            m, _ = self.words("고쳐 줘", cards=[])
            out = self.answer(m)  # "네." is no promise
            self.assertNotIn("flagged", out)
            m, _ = self.words("이것도", cards=[])
            self.c.read(self.h, me="elm")
            out = self.c.reply("elm", self.h, [m], "내일 고칠게요.", "answered")
            self.assertNotIn("flagged", out)
            self.assertEqual((self.s.get(t)["state"], self.s.get(t)["holder"]), ("open", "user" if held_by_user else "elm"))
            self.assertTrue(self.terms(t)["pending_inputs"])
            if not held_by_user:
                self.assertTrue(self.terms(t)["pending_inputs"])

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
        self.assertTrue(self.terms(t)["pending_inputs"])
        with self.assertRaises(Refused):
            self.record(t, None, src["text"], "release", source_event=src["source_event"])
        self.classify(t)
        self.report(t)

    def test_a_connector_without_a_contract_tells_a_success_unless_the_user_holds_it(self):
        t, held = self.work(), self.work("따로", hold=True)
        self.c.done("elm", t, 1, "completed", "모두 완료", ["표"])
        self.assertEqual(self.s.get(t)["result"], "completed")
        self.c.done("elm", held, 1, "completed", "모두 완료", ["표"])
        self.assertEqual(self.s.get(held)["holder"], "user")

    def test_legacy_hint_cannot_decide_but_user_restoration_blocks(self):
        t = self.work()
        self.classify(t)
        mid, _ = self.words("다른 질문", task=t, cards=[])
        self.c.read(self.h, me="elm")
        self.c.reply("elm", self.h, [mid], "내일 알려드릴게요.", "answered", nothing_left=True)
        hint = self.c.show(self.h)["messages"][-1]["id"]
        with closing(self.s._connect()) as db:
            db.execute("UPDATE messages SET loose=1 WHERE id=?", (hint,))
            db.commit()
        self.classify(t)
        self.assertFalse(self.look(lambda db: db.execute(
            f"SELECT 1 FROM messages m WHERE id=? AND {contracts.BLOCKING_WARNING}", (hint,)).fetchone()))
        other = self.work("따로")
        self.c.flag(hint)
        self.classify(t)
        self.refused("약속", self.report, t)
        self.c.settle_warning("elm", hint, self.c.warnings("elm")["warnings"][0]["seen"], "tracked", "연결", work=other)
        self.report(t)

    def test_no_live_language_classifier(self):
        t = self.work(ask="보고서 원문 «검수 필요»")
        with patch.object(migration, "says", side_effect=AssertionError):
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
        self.assertTrue({chat.Chats._attested, chat.Chats._as_taken_on, chat.Chats._words_waiting, chat.Chats._observation, chat.Chats._instruction_target,
                         chat.Chats._unresolved, review.snapshots, review.sources}.issubset(seen))

    def shared(self, about=""):
        """One request made into two tasks; returns them and the assistant's linked answer."""
        m, _ = self.words(f"표와 보고서 둘 다 해 줘{about}", cards=[])
        self.c.read(self.h, me="elm")
        a = self.c.reply("elm", self.h, [m], "네", "taking", "표" + about, "끝", self.at(200))["task"]["id"]
        answer = self.c.show(self.h)["messages"][-1]["id"]
        return m, a, answer

    def second(self, m, about=""):
        return self.c.register("elm", [m], "보고서" + about, "보고서", "끝", "elm", next_check=self.at(200))["task"]["id"]

    def test_a_reply_to_the_answer_of_a_shared_request_asks_all_its_tasks(self):
        m, a, answer = self.shared()
        b = self.second(m)
        other = self.work("딴 일")
        for t in (a, b, other):
            self.classify(t)
        text = "둘 다 내가 검수할게"
        said, _ = self.words(text, reply_to=answer, cards=[])
        self.answer(said)
        self.assertFalse(self.terms(other)["pending_inputs"])
        for t in (a, b):
            self.assertTrue(self.terms(t)["pending_inputs"])
            self.record(t, said, text, "hold")
            self.refused("허용 없이는", self.report, t)

    def test_words_said_before_the_second_task_is_registered_still_ask_it(self):
        for n, direct in enumerate((False, True)):
            m, a, answer = self.shared(f" {n}")
            self.classify(a)
            text = f"둘 다 내가 검수할게 {n}"
            said, _ = self.words(text, reply_to=m if direct else answer, cards=[])
            self.answer(said)
            b = self.second(m, f" {n}")
            self.classify(b, message=m)
            self.assertTrue(self.terms(b)["pending_inputs"])
            self.record(b, said, text, "hold")
            self.refused("허용 없이는", self.report, b)

    def test_mixed_decision_and_tagged_prompt_stays_ambiguous_in_both_orders(self):
        for reverse in (False, True):
            a, b = self.work('첫 일'), self.work('둘째 일')
            for task in (a, b):
                self.classify(task)
            d = self.c.propose('elm', b, '선택', ['가', '나'], '', '이유', 'choice')['decision']['id']
            self.c.decide(d, '가')
            button = self.c.read(self.h, me='elm')['waiting'][-1]['id']
            prompt, _ = self.words('첫 일 상황', task=a, cards=[])
            self.c.read(self.h, me='elm')
            ids = [button, prompt]
            self.c.reply('elm', self.h, ids[::-1] if reverse else ids, '네', 'answered')
            answer = self.c.show(self.h)['messages'][-1]['id']
            later, _ = self.words('그것도 검수할게', reply_to=answer, cards=[])
            self.answer(later)
            self.assertTrue(any(x.get('source_message') == later for x in self.terms(b)['pending_inputs']))
            self.assertTrue(self.terms(b)["pending_inputs"])

    def test_mixed_untagged_or_other_task_sources_remain_ambiguous(self):
        for other_tagged in (False, True):
            a, b = self.work('첫 일'), self.work('둘째 일')
            for task in (a, b):
                self.classify(task)
            first, _ = self.words('첫 일', task=a, cards=[])
            second, _ = self.words('또 다른 말', cards=[], **({'task': b} if other_tagged else {}))
            self.answer(first, second)
            answer = self.c.show(self.h)['messages'][-1]['id']
            later, _ = self.words('그것도 확인', reply_to=answer, cards=[])
            self.answer(later)
            self.assertTrue(any(x.get('source_message') == later for x in self.terms(b)['pending_inputs']))
            self.assertTrue(self.terms(b)["pending_inputs"])

    def test_reply_to_plain_answer_of_user_tagged_task_does_not_block_other_report(self):
        a, b = self.work('첫 일'), self.work('둘째 일')
        for task in (a, b):
            self.classify(task)
        first, _ = self.words('첫 일 상황', task=a, cards=[])
        self.answer(first)
        answer = self.c.show(self.h)['messages'][-1]['id']
        later, _ = self.words('고마워요', reply_to=answer, cards=[])
        self.answer(later)
        self.assertFalse(self.terms(b)['pending_inputs'])
        self.report(b)
        self.assertTrue(self.terms(a)['pending_inputs'])

    def test_a_target_the_user_named_is_not_widened_along_the_reply(self):
        m, a, answer = self.shared()
        b = self.second(m)
        for t in (a, b):
            self.classify(t)
        for more in (dict(text=f"{a}은 검수 없이 보고해 줘", reply_to=answer), dict(text="이건 내가 볼게", task=a, reply_to=answer)):
            said, _ = self.words(cards=[], **more)
            self.answer(said)
            self.assertFalse(self.terms(b)["pending_inputs"])
        later = self.work("나중 일")
        self.classify(later)
        said, _ = self.words("검수 필요", reply_to=answer, cards=[])
        self.answer(said)
        self.assertFalse(self.terms(later)["pending_inputs"])

    def thread(self, answer, hops, task, chat=None):
        """The user replies to each answer in turn and the assistant answers about one task; returns the last answer."""
        for n in range(hops):
            said, _ = self.words(f"진행 상황 {n}", chat=chat, reply_to=answer, cards=[])
            self.answer(said, chat=chat, task=task)
            answer = self.c.show(chat or self.h)["messages"][-1]["id"]
        return answer

    def asked_about(self, t):
        return [x.get("source_message") for x in self.terms(t)["pending_inputs"]]

    def held(self, t, said, text):
        self.assertIn(said, self.asked_about(t))
        self.record(t, said, text, "hold")
        self.refused("허용 없이는|비서 처리 대기", self.report, t)

    def test_a_reply_far_down_a_thread_still_asks_every_task_of_the_request(self):
        m, a, answer = self.shared()
        b = self.second(m)
        other = self.work("딴 일")
        last = self.thread(answer, 3, a)
        for t in (a, b, other):
            self.classify(t)
        text = "둘 다 결과는 내가 직접 검수할게"
        said, _ = self.words(text, reply_to=last, cards=[])
        self.answer(said)
        self.assertEqual(self.asked_about(other), [])
        for t in (a, b):
            self.held(t, said, text)

    def test_a_task_registered_after_a_long_thread_gets_all_of_it(self):
        m, a, answer = self.shared()
        last = self.thread(answer, 2, a)
        text = "둘 다 결과는 내가 직접 검수할게"
        said, _ = self.words(text, reply_to=last, cards=[])
        self.answer(said, task=a)
        b = self.second(m)
        self.held(b, said, text)

    def test_a_thread_longer_than_is_followed_asks_instead_of_closing(self):
        elsewhere = self.c.start("elm", "따로 하는 이야기", title="따로")["id"]
        self.answer(self.c.read(elsewhere)["waiting"][-1]["id"], chat=elsewhere)
        far = self.work("먼 일", chat=elsewhere)
        self.classify(far)
        with patch.object(review, "LINE", 3, create=True):
            m, a, answer = self.shared()
            last = self.thread(answer, 3, a)
            late, _ = self.words("둘 다 내가 검수할게", reply_to=last, cards=[])
            self.answer(late, task=a)
            b = self.second(m)
            self.assertIn(late, self.asked_about(b))  # registered afterwards
            for t in (a, b):
                self.classify(t)
            text = "둘 다 결과는 내가 직접 검수할게"
            said, _ = self.words(text, reply_to=self.c.show(self.h)["messages"][-1]["id"], cards=[])
            self.answer(said)
            for t in (a, b):
                self.held(t, said, text)
        self.assertEqual(self.asked_about(far), [])  # nothing of this conversation could reach it

    def test_a_thread_the_user_put_on_one_task_is_not_widened_past_that(self):
        for n, how in enumerate(("panel", "command")):
            m, a, answer = self.shared(f" {n}")
            b = self.second(m, f" {n}")
            more = dict(task=a) if how == "panel" else {}
            text = "이건 어때?" if how == "panel" else f"{a}은 검수 없이 보고해 줘"
            narrowed, _ = self.words(text, reply_to=answer, cards=[], **more)
            self.answer(narrowed, task=a)
            last = self.c.show(self.h)["messages"][-1]["id"]
            for t in (a, b):
                self.classify(t)
            said, _ = self.words("결과는 내가 볼게", reply_to=last, cards=[])
            self.answer(said)
            self.assertIn(said, self.asked_about(a), how)
            self.assertNotIn(said, self.asked_about(b), how)
            late = self.second(m, f" 나중 {n}")
            self.assertNotIn(said, self.asked_about(late), how)

    def moved(self, t):
        self.c.act(t, self.s.get(t)["turn"], "move", to="lark")
        self.s.ack("lark", t, self.s.get(t)["turn"], self.at(200), "이어 갑니다")
        return self.c.say_on_task(t, "이어서 부탁해", cards=[])["chat"]

    def test_a_successor_gets_no_words_of_the_old_conversation_from_review_terms(self):
        t = self.work()
        held = "CANARY-HOLD 결과는 내가 검수할게"
        m, _ = self.words(held, cards=[])
        self.answer(m)
        self.c.record_review_term("elm", t, 1, "hold", m, held, 0, len(held), reason="CANARY-WHY 원문 대조")
        private = "CANARY-PRIVATE 병원에 다녀올게"
        n, _ = self.words(private, cards=[])
        self.answer(n)
        self.c.record_review_term("elm", t, 1, "no_effect", n, private, 0, len(private), reason="CANARY-SKIP 무관")
        before = self.terms(t)
        new = self.moved(t)
        turn = self.s.get(t)["turn"]
        waiting = self.c.read(new, me="lark")["waiting"][-1]
        views = [self.c.about(t, "lark"), self.c.about(t, "elm"), self.c.read(new, me="lark"),
                 self.c.record_review_term("lark", t, turn, "no_effect", waiting["id"], waiting["text"], 0,
                                           len(waiting["text"]), reason="새 말 대조")]
        with self.assertRaises(Refused) as no:
            self.c.done("lark", t, turn, "completed", "정리 완료", ["검증표"], report_only=True, contract=self.late(t))
        self.assertNotIn("CANARY", json.dumps(views, ensure_ascii=False) + str(no.exception))
        self.assertIn("허용 없이는", str(no.exception))
        # What holds, where it came from and its digest stay; the user still reads the words.
        seen = views[0]["review_terms"]
        self.assertEqual((seen["state"], seen["event"]), ("held", before["event"]))
        self.assertEqual(seen["source"], {k: before["source"][k] for k in ("chat", "message", "source_hash")})
        self.assertEqual(self.terms(t)["source"]["full_text"], held)
        self.assertIn("CANARY-PRIVATE", json.dumps(self.terms(t), ensure_ascii=False))

    def test_a_question_recorded_without_a_message_still_leads_to_its_task(self):
        side = self.c.start("elm", "설계 갈래", title="설계")["id"]
        self.answer(self.c.read(side)["waiting"][-1]["id"], chat=side)
        for verb in (self.c.answer, self.c.ask):
            t = self.work("설계 " + verb.__name__, chat=side)
            self.classify(t)
            for who, asked in (("lark", False), ("elm", True)):
                q = self.s.contact_user(who, "question", f"시각 {who} {verb.__name__}", "언제 볼까요?", t)["contact"]
                text = f"{who}에게: 내가 검수할게"
                chat = verb(q, text)["chat"]
                self.assertEqual(bool(self.terms(t)["pending_inputs"]), asked)
            m = self.c.read(chat)["waiting"][-1]["id"]
            self.answer(m, chat=chat)
            if verb == self.c.answer:  # asked back, the question itself still waits
                self.assertTrue(self.terms(t)["pending_inputs"])
                self.record(t, m, text, "hold")
                self.refused("허용 없이는", self.report, t)


class Snapshot(CardCase):
    def before_cutover(self):
        with closing(self.s._connect()) as db:
            db.executescript("DROP TABLE review_inputs; DROP TABLE review_epoch;")
        self.refused("스냅샷", chat.Chats, self.s)

    def rows_for(self, table):
        return self.look(lambda db: [dict(x) for x in db.execute("SELECT * FROM " + table)])

    def manifest(self):
        return self.look(lambda db: list(migration.eligible(db)))

    def propose(self, manifest, task=None, who="elm", chats=None, **wording):
        """The card as `approval` prints it, put by the assistant on `task`, or on a task of its own made for this."""
        c = chats or self.c
        if not task:
            self.cards_on = getattr(self, "cards_on", None) or self.work("정리 승인 받기")
            task = self.cards_on
        card = migration.approval_card(manifest) | wording
        return c.propose(who, task, card["title"], card["options"], card["advice"], card["reason"], card["kind"], effects=card.get("effects"))["decision"]["id"]

    def press(self, ref, choice=None, chats=None):
        """The user's button."""
        c = chats or self.c
        words = {m["id"] for m in self.look(lambda db: db.execute("SELECT id FROM messages").fetchall())}
        c.decide(ref, choice or migration.CARD_OPTIONS[0], despite=words)
        return ref

    def approval(self, manifest, task=None):
        return self.press(self.propose(manifest, task))

    def test_the_offline_commands_run_the_cutover_and_print_no_words(self):
        t = self.work()
        m, _ = self.words("CANARY 검수 필요", cards=[])
        self.answer(m)
        self.before_cutover()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        manifest, review_file = data / "manifest.json", data / "review.json"

        def run(*args, ok=True):
            got = subprocess.run([sys.executable, Path(migration.__file__).with_name("review_cutover.py"), "--data", data, *args],
                                 capture_output=True, text=True)
            self.assertEqual(got.returncode == 0, ok, got.stderr)
            self.assertNotIn("CANARY", got.stdout + got.stderr)
            return json.loads(got.stdout) if ok else got.stderr

        self.assertIn("no database", run("freeze", "--writes-stopped", ok=False))
        self.assertFalse((data / "handoff.sqlite3").exists())
        with closing(self.s._connect()) as old, closing(sqlite3.connect(data / "handoff.sqlite3")) as copy:
            old.backup(copy)
        run("freeze", ok=False)  # not without saying that writes are stopped
        self.assertEqual(run("freeze", "--writes-stopped")["tasks"], 1)
        self.assertIn("이미", run("freeze", "--writes-stopped", ok=False))
        self.assertEqual(run("eligible", "--manifest", manifest, "--review", review_file), {"candidates": 1})
        self.assertEqual((manifest.stat().st_mode & 0o777, review_file.stat().st_mode & 0o777), (0o600, 0o600))
        self.assertNotIn("CANARY", manifest.read_text())
        self.assertIn("CANARY", review_file.read_text())
        run("eligible", "--manifest", manifest, ok=False)  # never over a list that was read
        card = run("approval", "--manifest", manifest)["card"]
        self.assertEqual(card, migration.approval_card(json.loads(manifest.read_text())))
        copy = store.Store(data / "handoff.sqlite3", self.s.members, self.s.clock)
        c = chat.Chats(copy)
        self.assertEqual(self.recorded(t, chats=c)["state"], "held")
        d = c.propose("elm", t, card["title"], card["options"], card["advice"], card["reason"], card["kind"], effects=card["effects"])["decision"]["id"]
        apply = ("apply", "--manifest", manifest, "--decision", d, "--writes-stopped")
        self.assertIn("고르지 않았", run(*apply, ok=False))
        c.decide(d, card["options"][0])
        self.assertEqual(run(*apply), {"applied": 1, "decision": d})
        self.assertEqual(self.recorded(t, chats=c)["state"], "default_report")
        self.assertEqual(run(*apply), {"applied": 1, "decision": d})

    def data(self, source=None):
        """A data folder as the commands see it, and the command line run against it."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        if source:
            with closing(self.s._connect()) as old, closing(sqlite3.connect(data / "handoff.sqlite3")) as copy:
                old.backup(copy)

        def run(*args, ok=True):
            got = subprocess.run([sys.executable, Path(migration.__file__).with_name("review_cutover.py"), "--data", data, *args],
                                 capture_output=True, text=True)
            self.assertEqual(got.returncode == 0, ok, (args, got.stdout, got.stderr))
            self.assertNotIn("Traceback", got.stderr)
            return json.loads(got.stdout) if ok else got.stdout + got.stderr

        return data, run

    def test_the_commands_refuse_what_is_no_galpi_database_and_leave_it_as_it_is(self):
        data, run = self.data()
        db, manifest = data / "handoff.sqlite3", data / "m.json"
        manifest.write_text("[]")
        for content in (b"", b"not a database at all, only some text\n"):
            db.write_bytes(content)
            for args in (("freeze", "--writes-stopped"), ("eligible", "--manifest", data / "n.json"),
                         ("apply", "--manifest", manifest, "--decision", "D-1", "--writes-stopped")):
                run(*args, ok=False)
                self.assertEqual(db.read_bytes(), content, args)
            self.assertEqual(sorted(x.name for x in data.iterdir()), ["handoff.sqlite3", "m.json"])

    def test_nothing_is_listed_or_approved_before_the_cutover_is_made(self):
        self.work()
        self.before_cutover()
        with closing(self.s._connect()) as db:
            db.executescript(review.SCHEMA)  # what a freeze that failed leaves: tables, and no epoch
        data, run = self.data(self.s)
        (data / "m.json").write_text("[]")
        for args in (("eligible", "--manifest", data / "n.json", "--review", data / "r.json"),
                     ("approval", "--manifest", data / "m.json"),
                     ("apply", "--manifest", data / "m.json", "--decision", "D-1", "--writes-stopped")):
            self.assertIn("전환", run(*args, ok=False))
        self.assertFalse((data / "n.json").exists() or (data / "r.json").exists())

    def test_only_the_exact_candidates_get_an_approval_line_and_outputs_are_all_or_nothing(self):
        self.work()
        for n in range(2):
            m, _ = self.words(f"검수 필요 {n}", cards=[])
            self.answer(m)
        self.before_cutover()
        migration.Snapshot(self.s).freeze()
        data, run = self.data(self.s)
        manifest, words = data / "m.json", data / "r.json"
        words.write_text("kept")
        run("eligible", "--manifest", manifest, "--review", words, ok=False)
        self.assertFalse(manifest.exists())
        self.assertEqual(words.read_text(), "kept")
        run("eligible", "--manifest", manifest, "--review", manifest, ok=False)
        self.assertFalse(manifest.exists())
        words.unlink()
        self.assertEqual(run("eligible", "--manifest", manifest, "--review", words), {"candidates": 2})
        rows = json.loads(manifest.read_text())
        self.assertEqual(run("approval", "--manifest", manifest)["items"], 2)
        wrong = [json.loads(words.read_text()), {"a": 1}, [], {}, "x", None, [1], rows + rows[:1],
                 [rows[0] | {"turn": True}], [rows[0] | {"turn": 9}], [rows[0] | {"more": 1}],
                 [{k: v for k, v in rows[0].items() if k != "basis"}]]
        for n, bad in enumerate(wrong):
            (data / f"bad{n}.json").write_text(json.dumps(bad))
            out = run("approval", "--manifest", data / f"bad{n}.json", ok=False)
            self.assertNotIn("검수 보류 정리", out, bad)
        self.assertEqual(run("approval", "--manifest", manifest)["card"], migration.approval_card(rows))

    def test_work_planned_for_review_is_never_offered_for_cleanup(self):
        h, mid = self.say("표 만들어 줘")
        t = self.c.reply("elm", h, [mid], "네", "taking", "표", "답", self.at(1),
                         contract=dict(v=1, responsibility="take", plan=ct.PLAN | {"review": "required"}))["task"]["id"]
        word, _ = self.words("검수 필요", task=t)
        self.answer(word)
        self.before_cutover()
        migration.Snapshot(self.s).freeze()
        self.assertTrue(self.rows_for("review_snapshot"))
        self.assertFalse(self.manifest())

    def test_a_request_shared_before_the_cutover_is_still_asked_along_the_reply(self):
        m, _ = self.words("표와 보고서 둘 다 해 줘", cards=[])
        self.c.read(self.h, me="elm")
        a = self.c.reply("elm", self.h, [m], "네", "taking", "표", "끝", self.at(200))["task"]["id"]
        answer = self.c.show(self.h)["messages"][-1]["id"]
        b = self.c.register("elm", [m], "보고서", "보고서", "끝", "elm", next_check=self.at(200))["task"]["id"]
        self.before_cutover()
        migration.Snapshot(self.s).freeze()
        self.c = chat.Chats(self.s)
        said, _ = self.words("둘 다 내가 검수할게", reply_to=answer, cards=[])
        for t in (a, b):
            self.assertIn(said, [x.get("source_message") for x in self.recorded(t)["pending_inputs"]])

    def test_a_frozen_hold_does_not_carry_its_words_to_a_successor(self):
        t = self.work()
        m, _ = self.words("CANARY 검수 필요", task=t)
        self.answer(m)
        self.before_cutover()
        migration.Snapshot(self.s).freeze()
        self.c = chat.Chats(self.s)
        before = self.recorded(t)
        self.c.act(t, 1, "move", to="lark")
        seen = self.recorded(t, "lark")
        self.assertNotIn("CANARY", json.dumps(seen, ensure_ascii=False))
        self.assertEqual((seen["state"], seen["origin"], seen["alarm"], seen["source"]["source_hash"]),
                         ("held", "legacy_snapshot", before["alarm"], before["source"]["source_hash"]))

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
            migration.apply_once(self.s, manifest, f"D-{m}")
        forged = [manifest[0] | {"task": tasks[0]}]  # held explicitly: approving its own line changes nothing
        with self.assertRaises(Refused):
            migration.apply_once(self.s, forged, self.approval(forged))
        approval = self.approval(manifest)
        for k, v in [("task", tasks[4]), ("turn", 2), ("source_hash", "x"), ("basis", "y"), ("message", m+1)]:
            with self.assertRaises(Refused):
                migration.apply_once(self.s, [manifest[0] | {k: v}], approval)
        with self.assertRaises(Refused):
            migration.apply_once(self.s, self.manifest(), approval)
        self.assertFalse(self.rows_for("review_batches"))
        receipt = migration.apply_once(self.s, manifest, approval)
        self.assertEqual(receipt["manifest"], manifest)
        self.assertEqual(self.rows_for("review_batches")[0]["actor"], "system")
        self.assertEqual([x["basis"] for x in self.rows_for("review_retired")], [manifest[0]["basis"]])
        self.assertEqual(frozen, self.rows_for("review_snapshot"))
        self.assertEqual(migration.apply_once(self.s, manifest, approval), receipt)
        self.assertEqual(len(self.rows_for("review_batches")), 1)
        with patch.object(migration, "says", side_effect=AssertionError):
            self.c = chat.Chats(self.s)
            for t in tasks[:3] + [tasks[4], unknown]:
                self.assertEqual(self.recorded(t)["state"], "held")
            self.assertEqual(self.recorded(tasks[3])["state"], "default_report")
        with closing(self.s._connect()) as db:
            for table in ("review_batches", "review_retired", "review_snapshot", "review_epoch"):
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
        card = migration.approval_card(manifest)
        self.say(f"{card['title']}: {card['options'][0]}")  # words are no press of the button
        asked = self.propose(manifest)
        with self.assertRaises(Refused):
            migration.apply_once(self.s, manifest, asked)
        self.press(asked, migration.CARD_OPTIONS[1])
        with self.assertRaises(Refused):
            migration.apply_once(self.s, manifest, asked)
        # On a permission card from before effects nothing but the choice itself says that the list was not to be cleaned up.
        older = self.press(self.propose(manifest, effects=None), migration.CARD_OPTIONS[1])
        self.not_applied(manifest, older, "고르지 않았")
        self.assertEqual(self.recorded(t)["origin"], "legacy_snapshot")

    def held(self, *names):
        """Work of 'elm' held only by the old rules, then the cutover."""
        tasks = []
        for name in names:
            t = self.work(name)
            m, _ = self.words(f"검수 필요 {name}", task=t)
            self.answer(m)
            tasks.append(t)
        self.before_cutover()
        migration.Snapshot(self.s).freeze()
        self.c = chat.Chats(self.s)
        return tasks

    def only(self, task):
        rows = [x for x in self.manifest() if x["task"] == task]
        self.assertTrue(rows, task)
        return rows

    def recorded(self, task, me="elm", chats=None):
        """The terms as the records have them: what the conversion reads, keeps and retires."""
        with self.as_recorded():
            return (chats or self.c).about(task, me)["review_terms"]

    def state(self, task, me="elm"):
        return self.recorded(task, me)["state"]

    def not_applied(self, manifest, approval, why=""):
        before = self.rows_for("review_batches"), self.rows_for("review_retired"), self.rows_for("events")
        self.refused(why, migration.apply_once, self.s, manifest, approval)
        self.assertEqual(before, (self.rows_for("review_batches"), self.rows_for("review_retired"), self.rows_for("events")))

    def test_words_about_other_things_after_the_approval_do_not_undo_it(self):
        task, other = self.held("표", "보고서")
        manifest = self.only(task)
        approval = self.approval(manifest)
        self.say("점심 뭐 먹지", chat=self.c.open("lark", "다른 비서")["id"])
        self.say("그건 그렇고 날씨 알려 줘", chat=self.h)
        self.words("이건 취소해 줘", task=other)  # about other work
        self.say("취소", chat=self.c.open("elm", "다른 갈래")["id"])  # no words are read for their meaning
        self.say("그냥 하는 말", chat=self.h)  # in the conversation of the work, tied to no task by where it is
        self.s.note("elm", task, "진행 중")
        migration.apply_once(self.s, manifest, approval)
        self.assertEqual(self.state(other), "held")
        self.assertNotIn(self.c.about(task)["review_terms"].get("origin"), ["legacy_snapshot"])

    def test_a_card_on_the_listed_task_itself_does_not_undo_its_list(self):
        task, = self.held("표")
        manifest = self.only(task)
        approval = self.approval(manifest, task)
        self.assertNotEqual(self.only(task), manifest)  # read plainly, the card is an event of the task; only carrying out leaves that one card out
        migration.apply_once(self.s, manifest, approval)
        self.assertEqual(migration.apply_once(self.s, manifest, approval)["decision"], approval)  # the same list again: its receipt

    def test_words_or_changes_about_a_listed_task_need_a_new_approval(self):
        direct, moved, replied = self.held("표", "보고서", "목록")
        lists = {t: self.only(t) for t in (direct, moved, replied)}
        approvals = {t: self.approval(lists[t]) for t in lists}
        self.words("잠깐, 범위를 바꿀게", task=direct)
        self.not_applied(lists[direct], approvals[direct], "대상 작업")
        self.c.act(moved, 1, "move", to="lark")
        self.assertFalse([x for x in self.manifest() if x["task"] == moved])  # its words are another assistant's
        self.not_applied(lists[moved], approvals[moved], "일치하는 목록")
        reply = self.rows_for("review_snapshot")
        source = json.loads([x for x in reply if f"T-{x['task']}" == replied][0]["evidence"])["id"]
        self.words("그거 말고", reply_to=source, cards=[])
        self.not_applied(lists[replied], approvals[replied])
        fresh = self.only(direct)  # the list reads the same, but the words came after the old approval
        self.assertTrue(migration.apply_once(self.s, fresh, self.approval(fresh)))

    def test_words_on_the_task_of_the_card_need_a_new_approval(self):
        task, = self.held("표")
        manifest = self.only(task)
        approval = self.approval(manifest)
        self.words("잠깐 멈춰", task=self.cards_on)
        self.not_applied(manifest, approval, "승인 카드의 작업")

    def test_an_event_on_a_listed_task_puts_its_list_out_of_date(self):
        task, = self.held("표")
        manifest = self.only(task)
        approval = self.approval(manifest)
        with closing(self.s._connect()) as db:  # a kind of entry that only the history shows
            self.s._log(db, int(self.s.clock()), "elm", task, "업무 범위 변경", 1)
            db.commit()
        self.not_applied(manifest, approval, "일치하는 목록")

    def test_only_a_card_recorded_as_a_permission_approves(self):
        """The same words put as a choice, or with no kind, are a choice and nothing more: no press or writing on them ends a hold."""
        task, = self.held("표")
        manifest = self.only(task)
        for name, choice in (("asked as a choice", migration.CARD_OPTIONS[0]), ("no kind said", migration.CARD_OPTIONS[0]),
                             ("no card record at all", migration.CARD_OPTIONS[0])):
            with self.subTest(name):
                # on a choice card what is written and what is pressed arrive as the same choice
                asked = self.press(self.propose(manifest, kind="choice" if name == "asked as a choice" else None, effects=None), choice)
                if name == "no card record at all":
                    with closing(self.s._connect()) as db:
                        db.execute("DROP TRIGGER IF EXISTS events_no_delete")
                        db.execute("DELETE FROM events WHERE ref=? AND action='카드'", (asked,))
                        db.commit()
                self.not_applied(manifest, asked, "kind=permission")
                self.assertEqual(self.recorded(task)["state"], "held")

    def test_a_card_that_comes_after_another_approves_only_if_it_is_recorded_as_a_permission(self):
        task, = self.held("표")
        manifest = self.only(task)
        card = migration.approval_card(manifest)
        for name, first_kind, then_kind, effects, approves in (
                ("a choice stays a choice", "choice", None, None, False),
                ("a choice asked again as a permission", "choice", "permission", card["effects"], True),
                ("a permission keeps its kind unsaid", "permission", None, card["effects"], True),
                ("a permission cannot be turned into a choice", "permission", "choice", None, True)):
            with self.subTest(name):
                first = self.propose(manifest, kind=first_kind, effects=None, advice=card["options"][1])  # another wording, to be replaced
                asked = self.c.withdraw("elm", first, "문구를 맞춤", card["title"], card["options"], card["advice"], card["reason"],
                                        then_kind, effects=effects)["new"]["id"]
                self.press(asked)
                if approves:
                    self.look(lambda db: migration.authorized(db, manifest, asked))
                else:
                    self.not_applied(manifest, asked, "kind=permission")

    def test_a_card_older_code_made_as_a_permission_without_effects_still_approves(self):
        task, = self.held("표")
        manifest = self.only(task)
        self.assertTrue(migration.apply_once(self.s, manifest, self.press(self.propose(manifest, effects=None))))
        self.assertNotEqual(self.recorded(task)["state"], "held")

    def test_a_card_whose_effects_are_turned_round_is_no_approval(self):
        self.held("표")
        manifest = self.manifest()
        asked = self.press(self.propose(manifest, effects=["deny", "grant"]))  # "clean up" shown as not allowed
        with self.assertRaisesRegex(Refused, "승인 카드"):
            migration.apply_once(self.s, manifest, asked)

    def test_a_press_that_older_code_took_without_showing_the_effect_is_no_approval(self):
        task = self.held("표")[0]
        manifest = self.manifest()
        approval = self.approval(manifest)
        with closing(self.s._connect()) as db:  # as older code records a press on this card: the choice, and nothing of an effect
            db.execute("DROP TRIGGER IF EXISTS events_no_update")
            db.execute("UPDATE events SET data=json_remove(data,'$.effect') WHERE action='결정' AND json_extract(data,'$.decision')=?", (approval,))
            db.commit()
        with self.assertRaisesRegex(Refused, "허용"):
            migration.apply_once(self.s, manifest, approval)
        self.assertEqual(self.recorded(task)["state"], "held")

    def test_only_the_exact_approval_card_is_left_out_of_what_a_list_was_made_against(self):
        task, other = self.held("표", "보고서")
        manifest = self.only(task)
        looks_alike = {"title": "점심 메뉴", "reason": "점심 메뉴를 정해 주세요."}  # the same two answers, another matter
        # an unrelated card, answered before the approval: it is part of the task's story, so the list made before it is out of date
        self.press(self.propose(manifest, task, **looks_alike))
        self.assertNotEqual(self.only(task), manifest)
        manifest = self.only(task)
        approval = self.approval(manifest, task)
        migration.apply_once(self.s, manifest, approval)  # the card on the listed task itself, and the press on it, are left out

    def test_a_card_that_only_looks_like_the_approval_hides_nothing(self):
        task, other = self.held("표", "보고서")
        manifest = self.only(task)
        approval = self.approval(manifest, task)
        card = migration.approval_card(manifest)
        wrongly_signed = card["reason"].replace(card["reason"][-64:], "0" * 64)
        shapes = ({"title": "점심 메뉴", "reason": "점심 메뉴를 정해 주세요."}, {"reason": wrongly_signed},
                  {"title": card["title"].replace(card["title"][-13:-1], "0" * 12), "reason": wrongly_signed})
        for choice in migration.CARD_OPTIONS:  # answered or refused after the approval, on the listed task
            for wording in shapes:
                self.press(self.propose(manifest, task, **wording), choice)
                self.not_applied(manifest, approval, "일치하는 목록|다시 골랐")
                fresh = self.only(task)
                self.assertNotEqual(fresh, manifest)
                manifest, approval = fresh, self.approval(fresh, task)
        self.assertTrue(migration.apply_once(self.s, manifest, approval))

    def test_a_card_of_this_lists_wording_on_another_task_does_not_touch_this_list(self):
        task, other = self.held("표", "보고서")
        manifest, theirs = self.only(task), self.only(other)
        approval = self.approval(manifest, task)
        self.press(self.propose(manifest, other))  # exactly this list's card, but on the other task and not the one used
        self.assertNotEqual(self.only(other), theirs)  # the other task's story changed, so its old list is out of date
        self.not_applied(manifest, approval, "다시 골랐")  # but the same card pressed again after the approval is a new choice, as before
        fresh = self.only(task)  # asked anew, on a list that includes the first card as it was
        self.assertTrue(migration.apply_once(self.s, fresh, self.approval(fresh, task)))
        self.assertEqual(self.state(other), "held")

    def test_an_exact_card_that_was_not_the_approval_used_is_activity(self):
        task, = self.held("표")
        manifest = self.only(task)
        first = self.approval(manifest, task)
        second = self.propose(manifest, task)  # reissued on the listed task
        self.press(second, migration.CARD_OPTIONS[1])  # and taken back
        self.not_applied(manifest, first)
        fresh = self.only(task)
        self.assertTrue(migration.apply_once(self.s, fresh, self.approval(fresh, task)))

    def test_taking_back_or_replacing_the_approval(self):
        task, = self.held("표")
        manifest = self.only(task)
        first = self.approval(manifest)
        second = self.approval(manifest)
        self.not_applied(manifest, first, "다시 골랐")
        self.press(self.propose(manifest), migration.CARD_OPTIONS[1])  # taken back on a card of the same list
        self.not_applied(manifest, second, "다시 골랐")
        self.assertTrue(migration.apply_once(self.s, manifest, self.approval(manifest)))

    def test_an_approval_that_was_not_given_cannot_be_made_or_used_again(self):
        task, = self.held("표")
        manifest = self.only(task)
        card = migration.approval_card(manifest)
        for wording in ({"reason": "점심 메뉴를 정해 주세요. " + card["reason"][-64:]}, {"title": "점심"}, {"advice": card["options"][0]},
                        {"options": [card["options"][0], "나중에"]}):
            altered = self.press(self.propose(manifest, **wording))
            self.not_applied(manifest, altered, "승인 카드가 아닙니다")
        theirs = self.c.open("lark", "부탁")["id"]
        self.c.say(theirs, "남의 일 해 줘", cards=[])
        other = self.c.reply("lark", theirs, [self.c.read(theirs, me="lark")["waiting"][-1]["id"]], "네", "taking", "남의 일", "끝", self.at(200))["task"]["id"]
        self.not_applied(manifest, self.press(self.propose(manifest, other, who="lark")), "자기 작업")
        for bad in ("D-0", "D-999", "T-1"):
            with self.assertRaises(Refused):
                migration.apply_once(self.s, manifest, bad)
        asked = self.propose(manifest)  # asked, not pressed
        with closing(self.s._connect()) as db:  # a choice with no press behind it
            db.execute("UPDATE decisions SET choice=?,decided_at=? WHERE id=?", (card["options"][0], 1, int(asked[2:])))
            db.commit()
        self.not_applied(manifest, asked, "화면에서 고른")
        approval = self.approval(manifest)
        receipt = migration.apply_once(self.s, manifest, approval)
        self.assertEqual(migration.apply_once(self.s, manifest, approval), receipt)
        self.not_applied(manifest, self.approval(manifest), "이미")
        self.assertEqual(len(self.rows_for("review_batches")), 1)

    def test_two_batches_without_a_common_item_and_none_twice(self):
        a, b, c = self.held("표", "보고서", "목록")
        one, two = self.only(a), self.only(b) + self.only(c)
        both = one + self.only(b)
        first, second, over = self.approval(one), self.approval(two), self.approval(both)
        migration.apply_once(self.s, one, first)
        self.not_applied(both, over, "이미")
        self.assertEqual(self.state(b), "held")
        migration.apply_once(self.s, two, second)
        self.assertEqual([self.state(t) for t in (a, b, c)], ["default_report"] * 3)
        self.assertEqual(len(self.rows_for("review_batches")), 2)
        self.assertFalse(self.manifest())

    def test_a_list_for_another_owner_or_another_state_is_refused(self):
        task, other = self.held("표", "보고서")
        manifest = self.only(task)
        for change in ({"owner": "lark"}, {"task": other}, {"target": "x"}):
            wrong = [manifest[0] | change]
            self.not_applied(wrong, self.approval(wrong), "일치하는 목록|자기 작업")

    def test_a_process_that_dies_while_applying_leaves_nothing(self):
        task, = self.held("표")
        manifest = self.only(task)
        approval = self.approval(manifest)
        die = textwrap.dedent("""
            import json, os, sys
            import store, review_migration as migration
            class Dies:
                def __init__(self, db): self.db = db
                def __getattr__(self, name): return getattr(self.db, name)
                def executemany(self, *args):
                    self.db.executemany(*args)
                    os._exit(7)
            s = store.Store(sys.argv[1], set)
            connect = s._connect
            s._connect = lambda: Dies(connect())
            migration.apply_once(s, json.loads(sys.argv[2]), sys.argv[3])
        """)
        got = subprocess.run([sys.executable, "-c", die, str(self.s.path), json.dumps(manifest), approval],
                             cwd=Path(migration.__file__).parent, capture_output=True, text=True)
        self.assertEqual(got.returncode, 7, got.stderr)
        self.assertEqual((self.rows_for("review_batches"), self.rows_for("review_retired")), ([], []))
        self.assertEqual(self.state(task), "held")
        migration.apply_once(self.s, manifest, approval)
        self.assertEqual(self.state(task), "default_report")

    def test_a_receipt_of_the_first_form_still_counts_and_stays_as_it_is(self):
        task, other = self.held("표", "보고서")
        with closing(self.s._connect()) as db:  # a database that no newer program has opened
            db.executescript("DROP TABLE review_retired; DROP TABLE review_batches;")
        old = [{k: v for k, v in x.items() if k not in ("owner", "target")} for x in self.only(task)]
        _, approval = self.say("approve-review-cleanup-v2 " + review.digest(migration.canonical(old)))
        receipt = dict(manifest=old, chat=self.h, message=approval, hash="x", at=1)
        with closing(self.s._connect()) as db:
            db.execute("INSERT INTO review_cleanup VALUES(2,'system',1,?,?)", (approval, migration.canonical(receipt)))
            db.commit()
        kept = self.rows_for("review_cleanup")
        self.assertEqual((self.state(task), self.state(other)), ("default_report", "held"))
        self.assertFalse([x for x in self.manifest() if x["task"] == task])
        rest = self.only(other)
        migration.apply_once(self.s, rest, self.approval(rest))
        self.assertEqual(self.state(other), "default_report")
        self.assertEqual(self.rows_for("review_cleanup"), kept)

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
        self.assertEqual(self.recorded(t)["state"], "released")

    def test_plan_alarm_and_unanswered_at_cutover(self):
        h, mid = self.say("검수 필요")
        task = self.c.reply("elm", h, [mid], "네", "taking", "표", "답", self.at(1), report_only=True,
                            contract=dict(v=1, responsibility="take", plan=ct.PLAN))["task"]["id"]
        m, _ = self.words("내가 볼 거야", task=task)
        self.before_cutover()
        migration.Snapshot(self.s).freeze()
        self.answer(m)
        rt = self.recorded(task)
        self.assertEqual(rt["source"]["full_text"], "검수 필요")
        self.assertEqual([i["source_message"] for i in rt["pending_inputs"]], [m])
