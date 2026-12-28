"""A permission is granted only by the user's button that says so. No words grant one or settle one, and a refusal stays until
it is recorded that nothing was done. Synthetic only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
import json
import threading
import unittest

import httpx

import review_migration
import test_cards_screen
import test_server
from store import Refused, Store, USER
from test_cards import CardCase
from test_ui import Page

# Sentences that read as a refusal, a postponement or a grant. What they say never matters.
WORDS = ("그게 뭔데? 아직 하지 마", "조건을 더 듣고 정할게", "허용", "응 해", "“허용”이라고 적혀 있던데?", "```\n허용\n```", "> 허용")
OPTIONS, EFFECTS = ["지금 공개", "공개하지 않음"], ["grant", "deny"]
HELD = "(답하지 않은|허용하지 않은) 요청"
WAITING = "미답 메시지, 질문, 결정"  # the older check, while the card still waits


class Permissions(CardCase):
    def question(self, t, about="공개 여부"):
        return self.c.contact("elm", "question", about, "공개해도 될까요?", t, asks="permission")["contact"]

    def decision(self, t, effects=EFFECTS, options=OPTIONS, title="공개", kind="permission"):
        more = {"effects": effects} if effects else {}  # without them: a card as it was made before there were effects
        return self.c.propose("elm", t, title, options, "", "외부에 보입니다", kind, **more)["decision"]["id"]

    def settle_words(self):
        """The assistant has answered what the user sent, so only the card itself can still hold the work."""
        self.clear()

    def held(self, t, *also):
        """A report is refused; with `also`, for what was asked and names it."""
        with self.assertRaisesRegex(Refused, ".*".join((HELD, *also)) if also else f"{HELD}|{WAITING}"):
            self.tell(t)
        self.assertEqual(self.s.get(t)["state"], "open")

    def passes(self, t):
        self.tell(t)
        self.assertEqual(self.s.get(t)["state"], "closed")

    def decided(self, card):
        return next(d for d in self.c.about(self.look(lambda db: "T-%d" % db.execute("SELECT task FROM decisions WHERE id=?", (int(card[2:]),)).fetchone()[0]))["decisions"] if d["id"] == card)

    def status(self, q):
        return self.s.get(q)["status"]

    def data(self, ref, action):
        with closing(self.s._connect()) as db:
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM events WHERE ref=? AND action=? ORDER BY id", (ref, action))]

    def as_before(self, ref):
        """The card as older code made it: nothing about effects."""
        with closing(self.s._connect()) as db:
            db.execute("DROP TRIGGER IF EXISTS events_no_update")
            db.execute("UPDATE events SET data=json_remove(data,'$.effects') WHERE ref=? AND action='카드'", (ref,))
            db.commit()


class Words(Permissions):
    def test_no_words_sent_as_the_answer_settle_a_permission_question(self):
        for n, words in enumerate(WORDS):
            with self.subTest(words):
                t = self.work(f"공개 {n}")
                q = self.question(t, f"공개 여부 {n}")
                self.held(t)
                with suppress(Refused):
                    self.c.answer(q, words)
                self.settle_words()
                self.assertEqual(self.status(q), "open")
                self.assertEqual(self.data(q, "답"), [])
                self.held(t)

    def test_no_words_sent_back_as_a_question_settle_a_permission_question(self):
        for n, words in enumerate(WORDS):
            with self.subTest(words):
                t = self.work(f"공개 {n}")
                q = self.question(t, f"공개 여부 {n}")
                self.c.ask(q, words)
                self.settle_words()
                self.assertEqual(self.status(q), "open")
                self.held(t)

    def test_no_words_sent_as_the_choice_settle_a_permission_decision(self):
        for effects in (None, EFFECTS):
            for n, words in enumerate(WORDS):
                with self.subTest(words=words, effects=effects):
                    t = self.work(f"공개 {n} {bool(effects)}")
                    card = self.decision(t, effects, title=f"공개 {n} {bool(effects)}")
                    with suppress(Refused):
                        self.c.decide(card, words)
                    self.settle_words()
                    self.assertEqual((self.decided(card)["status"], self.decided(card)["choice"]), ("open", None))
                    self.assertEqual(self.data(t, "결정"), [])
                    self.held(t)

    def test_no_words_sent_back_as_a_question_settle_a_permission_decision(self):
        for n, words in enumerate(WORDS):
            with self.subTest(words):
                t = self.work(f"공개 {n}")
                card = self.decision(t, title=f"공개 {n}")
                self.c.ask(card, words)
                self.settle_words()
                self.assertIsNone(self.decided(card)["choice"])
                self.held(t)

    def test_words_keep_work_between_assistants_from_being_done(self):
        for n, words in enumerate(WORDS):
            with self.subTest(words):
                t = self.s.create_task("elm", f"스스로 {n}", "목적", "끝", "elm", next_check=self.at(100))["task"]["id"]
                q = self.question(t, f"스스로 공개 {n}")
                with suppress(Refused):
                    self.c.answer(q, words)
                self.words("다른 이야기", cards=[q])  # the card ends without an answer if it still waited
                self.settle_words()
                with self.assertRaisesRegex(Refused, f"{HELD}.*{q}"):
                    self.c.done("elm", t, 1, "completed", "끝냄", ["근거"])

    def test_a_choice_that_is_no_permission_still_takes_written_words(self):
        for kind in ("choice", None):
            with self.subTest(kind):
                t = self.work(f"색 {kind}")
                card = self.decision(t, None, ["가", "나"], f"색 {kind}", "choice")
                self.c.decide(card, "다로 해 줘")
                self.assertEqual(self.decided(card)["choice"], "다로 해 줘")
                self.assertIsNone(self.decided(card)["effect"])

    def test_the_page_asks_back_and_the_buttons_return_after_the_answer(self):
        t = self.work()
        card, q = self.decision(t), self.question(t)
        self.c.ask(card, "무슨 뜻이야?")
        self.c.ask(q, "무슨 뜻이야?")
        self.assertEqual(self.decided(card)["status"], "asking")
        with self.assertRaises(Refused):
            self.c.decide(card, OPTIONS[0])
        self.settle_words()
        self.assertEqual(self.decided(card)["status"], "open")
        self.c.decide(card, OPTIONS[0])
        self.c.answer(q, effect="grant")
        self.settle_words()
        self.passes(t)


class Buttons(Permissions):
    def test_the_field_and_not_the_name_says_what_a_choice_does(self):
        for n, (effects, chosen, passes) in enumerate((
                (["grant", "deny"], "하지 않음", True), (["grant", "deny"], "진행", False),
                (["deny", "grant"], "하지 않음", False), (["deny", "grant"], "진행", True))):
            with self.subTest(effects=effects, chosen=chosen):
                t = self.work(f"일 {n}")
                card = self.decision(t, effects, ["하지 않음", "진행"], f"일 {n}")
                self.c.decide(card, chosen)
                self.settle_words()
                self.assertEqual(self.decided(card)["effect"], "grant" if passes else "deny")
                (self.passes if passes else self.held)(t)

    def test_a_refused_decision_holds_until_it_is_recorded_as_not_done(self):
        t = self.work()
        card = self.decision(t)
        self.c.decide(card, OPTIONS[1])
        self.settle_words()
        self.held(t, card, "허용하지 않음")
        self.assertEqual([(x["id"], x["status"]) for x in self.c.task(t)["unresolved"]], [(card, "denied")])
        with self.assertRaises(Refused):
            self.c.withdraw("elm", card, "거둠")
        with self.assertRaises(Refused):
            self.c.withdraw("elm", card, "바꿈", "", ["가", "나"], effects=EFFECTS)
        out = self.c.withdraw("elm", card, "공개하지 않았음", no_action=True)
        self.assertFalse(out["withdrawn"])
        self.assertEqual((self.decided(card)["status"], self.decided(card)["choice"], self.decided(card)["effect"]), ("made", OPTIONS[1], "deny"))
        self.c.withdraw("elm", card, "한 번 더", no_action=True)  # said once
        self.assertEqual(len(self.data(card, "실행 안 함")), 1)
        self.passes(t)

    def test_a_refused_question_holds_until_it_is_recorded_as_not_done(self):
        t = self.work()
        q = self.question(t)
        self.c.answer(q, effect="deny")
        self.settle_words()
        self.held(t, q, "허용하지 않음")
        with self.assertRaises(Refused):
            self.c.withdraw_request("elm", q, "거둠")
        out = self.c.withdraw_request("elm", q, "공개하지 않았음", no_action=True)
        self.assertFalse(out["withdrawn"])
        self.assertEqual((self.status(q), self.s.get(q)["answer"], self.s.get(q)["effect"]), ("answered", "허용하지 않음", "deny"))
        self.c.withdraw_request("elm", q, "한 번 더", no_action=True)
        self.assertEqual(len(self.data(q, "실행 안 함")), 1)
        self.passes(t)

    def test_a_grant_passes_and_is_not_written_over_as_not_done(self):
        t = self.work()
        card, q = self.decision(t), self.question(t)
        self.c.decide(card, OPTIONS[0])
        self.c.answer(q, effect="grant")
        self.settle_words()
        for call, ref in ((self.c.withdraw, card), (self.c.withdraw_request, q)):
            with self.assertRaises(Refused):
                call("elm", ref, "하지 않은 것으로", no_action=True)
            self.assertEqual(self.data(ref, "실행 안 함"), [])
        self.passes(t)

    def test_a_permission_question_takes_an_effect_and_no_words_and_others_take_no_effect(self):
        t = self.work()
        q = self.question(t)
        plain = self.c.contact("elm", "question", "시각", "언제가 좋아요?", t, asks="answer")["contact"]
        for args in ({}, {"text": "허용"}, {"effect": "yes"}, {"effect": "grant", "text": "허용"}, {"effect": ""}):
            with self.subTest(args), self.assertRaises(Refused):
                self.c.answer(q, **args)
        with self.assertRaises(Refused):
            self.c.answer(plain, "세 시", effect="grant")
        with self.assertRaises(Refused):
            self.c.answer(plain, effect="grant")
        self.c.answer(plain, "세 시")
        self.assertIsNone(self.s.get(plain)["effect"])
        self.assertEqual(self.status(q), "open")

    def test_effects_are_written_only_on_a_permission_one_for_each_choice_with_both(self):
        t = self.work()
        for n, (options, effects, kind) in enumerate((
                (OPTIONS, ["grant"], "permission"), (OPTIONS, ["grant", "grant"], "permission"), (OPTIONS, ["deny", "deny"], "permission"),
                (OPTIONS, ["grant", "maybe"], "permission"), (OPTIONS, ["grant", "deny", "deny"], "permission"),
                (["가", "가", "나"], ["grant", "deny", "deny"], "permission"), (["가", " 가", "나"], ["grant", "deny", "deny"], "permission"),
                (OPTIONS, EFFECTS, "choice"))):
            with self.subTest(n), self.assertRaises(Refused):
                self.c.propose("elm", t, f"공개 {n}", options, "", "이유", kind, effects=effects)
        self.assertEqual(self.c.task(t)["decisions"], [])
        card = self.decision(t)
        self.assertEqual(self.data(card, "카드")[0]["effects"], EFFECTS)

    def test_a_card_made_in_the_place_of_an_ended_one_is_still_a_permission(self):
        t = self.work()
        card, q = self.decision(t), self.question(t)
        _, ended = self.words("다른 이야기", cards=[card, q])
        self.assertEqual(sorted(ended), sorted([card, q]))
        self.settle_words()
        self.held(t)
        with self.assertRaises(Refused):  # an inherited permission is not made a choice to take an effect away
            self.c.withdraw("elm", card, "다시", "", ["가", "나"], kind="choice", effects=None, stated=True)
        new = self.c.withdraw("elm", card, "다시 물음", "", ["지금", "나중"], effects=["grant", "deny"])["new"]["id"]
        again = self.question(t)
        self.assertEqual(self.data(new, "카드")[0]["kind"], "permission")
        with self.assertRaises(Refused):
            self.c.decide(new, "허용")
        with self.assertRaises(Refused):
            self.c.answer(again, "허용")
        self.c.decide(new, "지금")
        self.c.answer(again, effect="grant")
        self.settle_words()
        self.passes(t)

    def test_work_with_a_refusal_is_not_made_a_standing_role(self):
        t = self.work()
        self.c.answer(self.question(t), effect="deny")
        self.settle_words()
        with self.assertRaisesRegex(Refused, "미결|허용하지 않은"):
            self.c.act(t, 1, "to_standing", title="살림", text="계속 살핌")
        self.assertEqual(self.s.get(t)["state"], "open")

    def test_what_is_refused_or_open_below_holds_the_work_above(self):
        for effect in ("deny", None):
            with self.subTest(effect):
                top = self.work(f"상위 {effect}")
                below = self.s.create_task("elm", f"하위 {effect}", "목적", "끝", "elm", parent=top, next_check=self.at(100))["task"]["id"]
                q = self.question(below, f"하위 공개 {effect}")
                if effect:
                    self.c.answer(q, effect=effect)
                else:
                    with suppress(Refused):
                        self.c.answer(q, "허용")
                self.settle_words()
                self.held(top)
                self.c.done("elm", below, 1, "not_completed", "못 함")  # closed, and what was not granted stays
                if self.s.get(below)["state"] == "open":
                    self.c.done("elm", below, 2, "cancelled", "그만")
                self.assertEqual(self.s.get(below)["state"], "closed")
                self.settle_words()
                if effect:
                    self.held(top, q)


class OnlyTheUser(Permissions):
    def test_what_an_assistant_passes_on_has_no_effect(self):
        t = self.work()
        q, card = self.question(t), self.decision(t)
        with self.assertRaises(Refused):
            self.s.record_answer("elm", q, "허용")
        self.s.record_answer("elm", q, not_delivered=True)
        self.assertIsNone(self.s.get(q)["effect"])
        with self.assertRaises(Refused):
            self.s.record_answer("lark", q, "허용")
        self.assertIsNone(self.decided(card)["effect"])
        self.held(t)

    def test_the_sentence_of_a_button_is_not_the_users_word(self):
        t = self.work()
        q = self.question(t)
        before = len(self.c.about(t)["review_terms"]["pending_inputs"])
        self.c.answer(q, effect="grant")
        said = self.c.show(self.h)["messages"][-1]
        self.assertEqual(said["from"], USER)
        self.assertEqual(len(self.c.about(t)["review_terms"]["pending_inputs"]), before)
        self.assertEqual(self.look(lambda db: self.c._written(db, db.execute("SELECT * FROM messages WHERE id=?", (said["id"],)).fetchone())), "answered")
        with self.assertRaises(Refused):
            self.c.record_review_term("elm", t, 1, "release", said["id"], said["text"], 0, len(said["text"]))
        self.assertIn(said["id"], [m["id"] for m in self.c.read(self.h, me="elm")["waiting"]])  # the assistant is still to be told

    def test_two_screens_that_press_both_buttons_at_once_count_the_first_only(self):
        for kind in ("decision", "question"):
            with self.subTest(kind):
                t = self.work(kind)
                card = self.decision(t, title=kind) if kind == "decision" else self.question(t, kind)
                gate = threading.Barrier(2)

                def press(effect):
                    gate.wait()
                    try:
                        if kind == "decision":
                            self.c.decide(card, OPTIONS[EFFECTS.index(effect)])
                        else:
                            self.c.answer(card, effect=effect)
                        return effect
                    except Refused:
                        return None

                with ThreadPoolExecutor(2) as pool:
                    won = [e for e in pool.map(press, EFFECTS) if e]
                self.assertEqual(len(won), 1)
                view = self.decided(card) if kind == "decision" else self.s.get(card)
                self.assertEqual(view["effect"], won[0])
                self.assertEqual(len(self.data(t, "결정" if kind == "decision" else "사용자의 답")), 1)

    def test_the_same_button_twice_is_told_once(self):
        t = self.work()
        q, card = self.question(t), self.decision(t)
        self.c.answer(q, effect="deny")
        self.c.decide(card, OPTIONS[0])
        count = len(self.c.show(self.h)["messages"])
        self.c.answer(q, effect="deny")
        self.c.decide(card, OPTIONS[0])
        self.assertEqual(len(self.c.show(self.h)["messages"]), count)
        self.assertEqual((len(self.data(q, "답")), len(self.data(t, "결정"))), (1, 1))
        with self.assertRaises(Refused):
            self.c.answer(q, effect="grant")

    def test_a_choice_from_an_old_screen_is_not_taken(self):
        t = self.work()
        card = self.decision(t)
        seen = self.c.show(self.h)["messages"][-1]["id"]
        self.c.contact("elm", "notice", "덧붙임", "조건이 바뀌었어요", t)
        with self.assertRaises(Refused):
            self.c.decide(card, OPTIONS[0], seen)
        self.assertIsNone(self.decided(card)["choice"])

    def test_every_view_says_the_effect(self):
        t = self.work()
        card, q = self.decision(t), self.question(t)
        see = lambda: (
            {d["id"]: (d["permission"], d["effects"], d["effect"]) for d in self.c.about(t)["decisions"]}[card],
            {d["id"]: d.get("effect") for d in self.c.task(t)["decisions"]}[card])
        self.assertEqual(see(), ((True, EFFECTS, None), None))
        self.assertEqual((self.s.get(q)["permission"], self.s.get(q)["effect"]), (True, None))
        self.assertEqual([x["effect"] for x in self.s.inbox("elm")["my_open_questions"]], [None])
        state = self.c.state()
        shown = next(i for i in state["mine"] if i["kind"] == "question")["question"]
        self.assertTrue(shown["permission"])
        self.assertEqual(next(i for i in state["mine"] if i["kind"] == "decision")["decisions"][0]["effects"], EFFECTS)
        self.c.decide(card, OPTIONS[1])
        self.c.answer(q, effect="grant")
        self.assertEqual(see(), ((True, EFFECTS, "deny"), "deny"))
        self.assertEqual(self.s.get(q)["effect"], "grant")
        read = self.c.read(self.h, me="elm")
        self.assertEqual({d["id"]: d["effect"] for d in read["tasks"][0]["decisions"]}[card], "deny")
        self.assertIn(("grant", q), [(m.get("effect"), m.get("contact")) for m in read["waiting"]])


class OlderRecords(Permissions):
    def test_what_was_settled_without_effects_stays_settled_and_says_null(self):
        t = self.work()
        card = self.decision(t, None)
        self.c.decide(card, OPTIONS[1])
        q = self.question(t)
        self.as_before(q)
        with closing(self.s._connect()) as db:  # as older code stored an answer
            db.execute("UPDATE contacts SET status='answered',answer='아직 하지 마',answered_at=? WHERE id=?", (self.now, int(q[2:])))
            self.s._log(db, self.now, USER, q, "답", text="아직 하지 마")
            db.commit()
        self.settle_words()
        self.assertIsNone(self.decided(card)["effect"])
        self.assertIsNone(self.s.get(q)["effect"])
        self.passes(t)

    def test_an_open_decision_without_effects_is_chosen_as_before_and_takes_no_words(self):
        t = self.work()
        card = self.decision(t, None)
        self.assertIsNone(self.decided(card)["effects"])
        with self.assertRaises(Refused):
            self.c.decide(card, "조건을 더 듣고 정할게")
        self.c.decide(card, OPTIONS[1])
        self.settle_words()
        self.assertIsNone(self.decided(card)["effect"])
        self.passes(t)

    def test_an_open_permission_question_from_before_takes_the_buttons(self):
        t = self.work()
        q = self.question(t)
        self.as_before(q)
        with self.assertRaises(Refused):
            self.c.answer(q, "허용")
        self.c.answer(q, effect="deny")
        self.settle_words()
        self.held(t, q)

    def test_a_question_of_no_kind_is_answered_in_words_as_before(self):
        t = self.work()
        q = self.c.contact("elm", "question", "방향", "어느 쪽?", t)["contact"]
        self.assertNotIn("permission", self.s.get(q))
        self.c.answer(q, "이쪽")
        self.settle_words()
        self.passes(t)


class NumbersAsTyped(Permissions):
    """Older code stored the number of the work the way the assistant typed it. Where a permission is held back, T-02 is T-2.
    Everything else about such a row stays as it was: what it was compared by, sent once by, and read with."""

    def typed(self, q):
        with closing(self.s._connect()) as db:
            db.execute("UPDATE contacts SET ref=replace(ref,'T-','T-0') WHERE id=?", (int(q[2:]),))
            db.commit()
        return q

    def own(self, title):
        return self.s.create_task("elm", title, "목적", "끝", "elm", next_check=self.at(100))["task"]["id"]

    def done(self, t):
        self.c.done("elm", t, 1, "completed", "끝냄", ["근거"])

    def test_a_refusal_holds_and_is_recorded_as_not_done(self):
        t = self.own("번호 표기")
        q = self.typed(self.question(t))
        with self.assertRaisesRegex(Refused, f"권한 카드.*{q}"):
            self.done(t)
        self.c.answer(q, effect="deny")
        self.settle_words()
        self.assertEqual(self.c.task(t)["unresolved"], [{"id": q, "title": "공개 여부", "kind": "permission", "status": "denied"}])
        self.assertEqual(self.s.get(q)["ref"], t.replace("T-", "T-0"))  # the row stays as it was stored
        with self.assertRaisesRegex(Refused, f"{HELD}.*{q}"):
            self.done(t)
        self.c.withdraw_request("elm", q, "실행하지 않음", no_action=True)
        self.done(t)

    def test_a_refusal_holds_a_report_to_the_user(self):
        t = self.work()
        q = self.typed(self.question(t))
        self.c.answer(q, effect="deny")
        self.settle_words()
        self.held(t, q)

    def test_it_can_be_asked_anew_in_its_place(self):
        t = self.work()
        for n, named in enumerate((True, False)):
            with self.subTest(named=named):
                old = self.typed(self.question(t, f"교체 {n}"))
                self.c.withdraw_request("elm", old, "조건이 바뀜")
                new = self.c.contact("elm", "question", f"교체 {n}", "바뀐 조건으로 지워도 될까요?", t, asks="permission",
                                     **({"replaces": old} if named else {}))["contact"]
                self.assertEqual(self.c.task(t).get("unresolved", []), [])
                self.c.answer(new, effect="grant")

    def test_it_cannot_be_granted_once_the_work_has_ended(self):
        t = self.work()
        q = self.typed(self.question(t))
        self.c.act(t, 1, "stop")
        with self.assertRaisesRegex(Refused, "이미 끝난 일"):
            self.c.answer(q, effect="grant")
        self.assertEqual(self.data(q, "답"), [])
        self.c.answer(q, effect="deny")  # it is still shown, so it can still be said no to
        self.assertEqual(self.s.get(q)["effect"], "deny")

    def test_a_task_opened_again_has_no_question_that_cannot_be_answered(self):
        for asks, how in (("permission", {"effect": "deny"}), ("answer", {"text": "네"})):
            with self.subTest(asks):
                t = self.work(f"다시 열기 {asks}")
                q = self.typed(self.c.contact("elm", "question", f"게시 {asks}", "게시할까요?", t, asks=asks)["contact"])
                self.assertEqual(self.c.task(t)["to_answer"], 0)  # not counted by a row stored as typed, as before
                self.c.act(t, 1, "finish")
                self.c.act(t, 1, "reopen", "다시 봐 줘")
                self.c.answer(q, **how)
                self.assertEqual(self.c.task(t)["to_answer"], 0)

    def test_the_same_asking_is_not_sent_again(self):
        t = self.own("중복 연락")
        q = self.typed(self.question(t, "지우기"))
        self.c.done("elm", t, 1, "not_completed", "못 함")
        again = self.c.contact("elm", "question", "지우기", "공개해도 될까요?", t.replace("T-", "T-0"), asks="permission")
        self.assertEqual((again["proceed"], again["existing"][0]["id"]), (False, q))

    def test_words_older_records_left_open_are_not_given_to_another_result(self):
        first = self.work("먼저 일")
        self.typed(self.question(first, "먼저 물음"))
        self.c.act(first, 1, "stop")
        second = self.work("다음 일", hold=True)
        self.c.done("elm", second, 1, "completed", "결과", ["근거"])
        self.now += 60
        self.c.say(self.h, "숫자를 다시 봐 줘")
        m = self.c.read(self.h, me="elm")["waiting"][-1]["id"]
        self.assertFalse(self.c.task(second).get("review_messages"))
        with self.assertRaisesRegex(Refused, "어느 검수에 대한 말인지"):
            self.c.reply("elm", self.h, [m], "다시 볼게요", "answered", task=second, review_action="revise", review_turn=2,
                         next_action="다시 확인", next_check=self.at(100))
        self.assertEqual(self.s.get(second)["holder"], USER)

    def test_a_question_that_is_no_permission_is_left_as_it_was(self):
        t = self.work()
        self.typed(self.c.contact("elm", "question", "시각", "언제?", t, asks="answer")["contact"])
        self.words()  # the user talks on, which ends the card without an answer
        self.settle_words()
        self.passes(t)

    def test_an_offer_the_user_refused_stays_refused(self):
        """What a consent is compared by is worked out as before: a row older code left out of it stays out."""
        t = self.work("검수 거절", ask="검수 거절 비교해 줘. 내가 검수할게", hold=True)
        note = self.c.contact("elm", "notice", "덧붙임", "참고", "")["contact"]  # of no work when the offer is worked out
        self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.now += 60
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
        self.c.ask_report("elm", t, 3, "검수 없이 알려도 될까요?")
        self.c.decline_report(t, 3, self.c.task(t)["report_consent"]["basis"])
        with closing(self.s._connect()) as db:  # as older code had stored it from the start
            db.execute("UPDATE contacts SET ref=? WHERE id=?", (t.replace("T-", "T-0"), int(note[2:])))
            db.commit()
        with self.assertRaises(Refused):
            self.c.ask_report("elm", t, 3, "검수 없이 알려도 될까요?")


class Finishing(Permissions):
    """Work between assistants is never shown to the user as a result, so a permission card still to be pressed has to hold its end."""

    def own(self, title, requester="elm", **more):
        return self.s.create_task(requester, title, "목적", "끝", "elm", next_check=self.at(100), **more)["task"]["id"]

    def not_done(self, t, card):
        with self.assertRaisesRegex(Refused, f"권한 카드.*{card}"):
            self.c.done("elm", t, 1, "completed", "끝냄", ["근거"])
        self.assertEqual(self.s.get(t)["state"], "open")

    def done(self, t):
        self.c.done("elm", t, 1, "completed", "끝냄", ["근거"])
        self.assertNotEqual(self.s.get(t)["holder"], "elm") if self.s.get(t)["state"] == "open" else None

    def test_a_waiting_permission_card_holds_work_between_assistants(self):
        for requester in ("elm", "lark"):
            for kind in ("question", "decision"):
                for asked_back in (False, True):
                    with self.subTest(requester=requester, kind=kind, asked_back=asked_back):
                        title = f"{requester} {kind} {asked_back}"
                        t = self.own(title, requester)
                        card = self.question(t, title) if kind == "question" else self.decision(t, title=title)
                        if asked_back:
                            self.c.ask(card, "어떤 파일이야? 아직 하지 마")
                            self.settle_words()
                        else:
                            with suppress(Refused):
                                self.c.answer(card, "허용") if kind == "question" else self.c.decide(card, "허용")
                        self.not_done(t, card)

    def test_a_card_waiting_below_holds_it_too(self):
        for kind in ("question", "decision"):
            with self.subTest(kind):
                top = self.own(f"상위 {kind}")
                below = self.own(f"하위 {kind}", parent=top)
                card = self.question(below, f"하위 {kind}") if kind == "question" else self.decision(below, title=f"하위 {kind}")
                self.not_done(top, card)
                self.c.done("elm", below, 1, "not_completed", "못 함")  # closed with the card never pressed
                if self.s.get(below)["state"] == "open":
                    self.c.done("elm", below, 2, "cancelled", "그만")
                with self.assertRaisesRegex(Refused, f"{HELD}.*{card}"):
                    self.c.done("elm", top, 1, "completed", "끝냄", ["근거"])

    def test_the_grant_button_lets_it_end(self):
        t = self.own("허락받고 끝")
        q, card = self.question(t), self.decision(t)
        self.c.answer(q, effect="grant")
        self.not_done(t, card)
        self.c.decide(card, OPTIONS[0])
        self.done(t)

    def test_a_card_that_is_no_permission_holds_it_no_more_than_before(self):
        t = self.own("사실만 물음")
        self.c.contact("elm", "question", "시각", "언제?", t, asks="answer")
        self.decision(t, None, ["가", "나"], "색", "choice")
        self.done(t)


    def test_a_work_number_written_with_zeros_is_the_same_work(self):
        t = self.own("번호 표기")
        q = self.c.contact("elm", "question", "표기", "게시할까요?", t.replace("T-", "T-0"), asks="permission")["contact"]
        self.assertEqual(self.s.get(q)["ref"], t)
        self.not_done(t, q)
        self.c.answer(q, effect="deny")
        self.settle_words()
        with self.assertRaisesRegex(Refused, f"{HELD}.*{q}"):
            self.c.done("elm", t, 1, "completed", "끝냄", ["근거"])

    def test_an_assistant_does_not_accept_work_over_a_refusal(self):
        t = self.s.create_task("lark", "검수하는 비서", "목적", "끝", "elm", True, next_check=self.at(100))["task"]["id"]
        self.s.ack("elm", t, 1, self.at(100))
        self.c.done("elm", t, 1, "completed", "끝냄", ["근거"])
        q = self.question(t, "넘긴 뒤에 물음")
        self.c.answer(q, effect="deny")
        self.settle_words()
        with self.assertRaisesRegex(Refused, f"{HELD}.*{q}"):
            self.c.done("lark", t, 2, "accepted", "받음")
        self.assertEqual(self.s.get(t)["state"], "open")
        self.c.withdraw_request("elm", q, "실행하지 않음", no_action=True)
        self.c.done("lark", t, 2, "accepted", "받음")

    def test_an_ended_card_that_is_no_permission_does_not_keep_work_from_being_accepted(self):
        for kind in ("question", "decision"):
            with self.subTest(kind):
                t = self.s.create_task("lark", f"검수 {kind}", "목적", "끝", "elm", True, next_check=self.at(100))["task"]["id"]
                self.s.ack("elm", t, 1, self.at(100))
                self.c.done("elm", t, 1, "completed", "끝냄", ["근거"])
                if kind == "question":
                    self.c.contact("elm", "question", f"시각 {kind}", "언제?", t, asks="answer")
                else:
                    self.decision(t, None, ["가", "나"], "색", "choice")
                self.words()
                self.settle_words()
                self.assertEqual([x["status"] for x in self.c.task(t)["unresolved"]], ["expired"])
                self.c.done("lark", t, 2, "accepted", "받음")

    def test_an_ended_permission_card_keeps_work_from_being_accepted(self):
        t = self.s.create_task("lark", "검수 권한", "목적", "끝", "elm", True, next_check=self.at(100))["task"]["id"]
        self.s.ack("elm", t, 1, self.at(100))
        self.c.done("elm", t, 1, "completed", "끝냄", ["근거"])
        q = self.question(t)
        self.words()
        self.settle_words()
        with self.assertRaisesRegex(Refused, f"{HELD}.*{q}"):
            self.c.done("lark", t, 2, "accepted", "받음")

    def test_a_card_two_levels_below_a_closed_task_holds_every_way_of_ending(self):
        ways = {"report": lambda t: self.tell(t),
                "offer": lambda t: self.c.ask_report("elm", t, 3, "검수 없이 알려도 될까요?"),
                "standing": lambda t: self.c.act(t, 1, "to_standing", title="살림", text="계속 살핌")}
        for way, end in ways.items():
            with self.subTest(way):
                if way == "offer":
                    top = self.work(f"상위 {way}", ask=f"상위 {way} 비교해 줘. 내가 검수할게", hold=True)
                    self.c.done("elm", top, 1, "completed", "결과", ["근거"])
                    self.now += 60
                    self.c.withdraw_request("elm", top, "보고로", 2, "보고", self.at(200))
                else:
                    top = self.work(f"상위 {way}")
                middle = self.s.create_task("elm", f"중간 {way}", "목적", "끝", "lark", parent=top, next_check=self.at(100))["task"]["id"]
                self.s.ack("lark", middle, 1, self.at(100))
                below = self.own(f"맨 아래 {way}", "lark", parent=middle)
                q = self.question(below, f"맨 아래 게시 {way}")
                self.s.done("lark", middle, 1, "not_completed", "못 함")
                self.s.done("elm", middle, 2, "cancelled", "그만")  # the work below it stays open, with its question
                self.settle_words()
                self.assertEqual((self.s.get(middle)["state"], self.s.get(below)["state"]), ("closed", "open"))
                with self.assertRaisesRegex(Refused, "" if way == "offer" else f"권한 카드.*{q}"):
                    end(top)
                self.assertEqual(self.s.get(top)["state"], "open")
                self.c.answer(q, effect="grant")
                self.settle_words()
                if way != "report":  # a report has its own rule about cancelled work below
                    end(top)


class Screens(Permissions):
    """What a button press is checked against, and what else looks at an unsettled permission."""

    def test_a_question_button_from_before_the_assistants_new_words_is_not_taken(self):
        t = self.work()
        q = self.question(t)
        seen = next(x for x in self.c.show(self.h)["questions"] if x["id"] == q)["upto"]
        self.assertEqual(next(i for i in self.c.state()["mine"] if i["kind"] == "question")["question"]["upto"], seen)
        self.c.contact("elm", "notice", "덧붙임", "운영 자료도 포함돼요", t)
        with self.assertRaisesRegex(Refused, "그 사이"):
            self.c.answer(q, effect="grant", seen=seen)
        self.assertEqual((self.status(q), self.data(q, "답")), ("open", []))
        self.c.answer(q, effect="grant", seen=self.c.show(self.h)["messages"][-1]["id"])
        self.assertEqual(self.s.get(q)["effect"], "grant")

    def test_a_question_button_waits_while_what_was_asked_back_is_unanswered(self):
        t = self.work()
        q = self.question(t)
        self.c.ask(q, "어떤 파일?")
        shown = next(x for x in self.c.show(self.h)["questions"] if x["id"] == q)
        for more in ({}, {"seen": shown["upto"]}):
            with self.subTest(more), self.assertRaisesRegex(Refused, "아직 답하지"):
                self.c.answer(q, effect="grant", **more)
        for m in shown["asked_back"]:  # "choose without waiting for the answer", as on a decision
            self.c.dismiss(m)
        self.c.answer(q, effect="deny")
        self.assertEqual(self.s.get(q)["effect"], "deny")

    def test_a_question_that_is_no_permission_is_answered_as_before(self):
        t = self.work()
        plain = self.c.contact("elm", "question", "시각", "언제?", t, asks="answer")["contact"]
        seen = self.c.show(self.h)["messages"][-1]["id"]
        self.c.ask(plain, "왜?")
        self.c.contact("elm", "notice", "덧붙임", "참고", t)
        self.c.answer(plain, "세 시", seen=seen)
        self.assertEqual(self.status(plain), "answered")

    def offered(self, t):
        return self.c.task(t).get("report_consent")

    def withdrawn_result(self, title):
        """A result taken back from review: what a report without review may be agreed to."""
        t = self.work(title, ask=f"{title} 비교해 줘. 내가 검수할게", hold=True)
        self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.now += 60
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
        return t

    def refuse_below(self, top, effect="deny"):
        below = self.s.create_task("elm", f"하위 {top}", "목적", "끝", "elm", parent=top, next_check=self.at(100))["task"]["id"]
        q = self.question(below, f"하위 공개 {top}")
        if effect:
            self.c.answer(q, effect=effect)
        self.c.done("elm", below, 1, "not_completed", "못 함")
        if self.s.get(below)["state"] == "open":
            self.c.done("elm", below, 2, "cancelled", "그만")
        self.settle_words()

    def test_no_report_is_offered_or_agreed_to_over_a_refusal(self):
        for where in ("here", "below", "below, never pressed"):
            with self.subTest(where):
                t = self.withdrawn_result(where)
                if where == "here":
                    self.c.answer(self.question(t, where), effect="deny")
                    self.settle_words()
                else:
                    self.refuse_below(t, "deny" if where == "below" else None)
                with self.assertRaises(Refused):
                    self.c.ask_report("elm", t, 3, "검수 없이 알려도 될까요?")
                self.assertIsNone(self.offered(t))

    def test_an_offer_made_before_a_refusal_below_is_not_agreed_to(self):
        t = self.withdrawn_result("먼저 제안")
        self.c.ask_report("elm", t, 3, "검수 없이 알려도 될까요?")
        basis = self.offered(t)["basis"]
        self.refuse_below(t)
        with self.assertRaises(Refused):
            self.c.act(t, 3, "consent_report", scope="same", basis=basis, seen=self.c.show(self.h)["messages"][-1]["id"])
        self.assertFalse(self.data(t, "보고 동의"))

    def test_an_agreed_report_stays_to_be_seen_and_taken_back_while_something_below_is_unsettled(self):
        for name, cancel in (("취소", True), ("그대로", False)):
            with self.subTest(name):
                t = self.withdrawn_result(f"동의 {name}")
                below = self.s.create_task("elm", f"하위 {name}", "목적", "끝", "elm", parent=t, next_check=self.at(100))["task"]["id"]
                self.c.done("elm", below, 1, "not_completed", "못 함")
                if self.s.get(below)["state"] == "open":
                    self.c.done("elm", below, 2, "cancelled", "그만")
                self.settle_words()
                self.c.ask_report("elm", t, 3, "검수 없이 알려도 될까요?")
                self.c.act(t, 3, "consent_report", scope="same", basis=self.offered(t)["basis"], seen=self.c.show(self.h)["messages"][-1]["id"])
                self.settle_words()
                given = self.offered(t)["granted"]["id"]
                q = self.question(below, f"하위에 뒤늦게 {name}")
                self.settle_words()
                self.assertEqual(self.offered(t)["granted"]["id"], given)  # it is still there to be taken back
                with self.assertRaisesRegex(Refused, f"{q}"):
                    self.c.done("elm", t, 3, "completed", "결과", ["근거"], report_only=True, contract=self.late(t) if not self.c.task(t).get("contract") else None)
                if cancel:
                    self.c.act(t, 3, "cancel_report", consent=given)
                    self.c.withdraw_request("elm", q, "실행하지 않음", no_action=True)
                    self.settle_words()
                    self.assertIsNone((self.offered(t) or {}).get("granted"))
                    with self.assertRaisesRegex(Refused, "취소"):
                        self.c.done("elm", t, 3, "completed", "결과", ["근거"], report_only=True)
                    with self.assertRaises(Refused):  # and it is not asked for again
                        self.c.ask_report("elm", t, 3, "다시 여쭤요")

    def test_the_sentence_of_a_button_is_not_made_into_work(self):
        t = self.work()
        self.c.answer(self.question(t), effect="grant")
        said = self.c.show(self.h)["messages"][-1]
        self.assertEqual(said.get("effect"), "grant")
        self.now += 25 * 3600
        quiet = next(i for i in self.c.state()["stalled"] if i["kind"] == "silence" and i["message"]["id"] == said["id"])
        self.assertEqual(quiet["message"]["effect"], "grant")  # so the screen can leave the button out
        with self.assertRaises(Refused):
            self.c.give_message(said["id"])


    def test_a_question_says_when_the_work_is_talked_of_elsewhere(self):
        t = self.work()
        q = self.question(t)
        shown = lambda: next(x for x in self.c.show(self.h)["questions"] if x["id"] == q)
        self.assertNotIn("elsewhere", shown())
        self.s.reassign("elm", t, "lark", "넘김", "요약")
        self.c.contact("lark", "notice", "범위", "운영 자료도 포함돼요", t)
        said = self.c.show(self.home["lark"])["messages"][-1]["id"]
        there = {"chat": self.home["lark"], "message": said}
        self.assertEqual(shown()["elsewhere"], there)
        self.assertEqual(next(i for i in self.c.state()["mine"] if i["kind"] == "question")["question"]["elsewhere"], there)

    def test_new_words_of_the_work_are_not_lost_when_it_comes_back(self):
        t = self.work()
        q = self.question(t)
        shown = lambda: next(x for x in self.c.show(self.h)["questions"] if x["id"] == q)
        seen = shown()["upto"]
        self.s.reassign("elm", t, "lark", "넘김", "요약")
        self.c.contact("lark", "notice", "범위", "운영 자료도 포함돼요", t)
        said = self.c.show(self.home["lark"])["messages"][-1]["id"]
        self.s.reassign("lark", t, "elm", "돌려줌", "요약")
        self.assertEqual(shown()["elsewhere"], {"chat": self.home["lark"], "message": said})
        with self.assertRaisesRegex(Refused, "그 사이"):
            self.c.answer(q, effect="grant", seen=seen)
        self.assertEqual(self.status(q), "open")
        self.c.answer(q, effect="grant", seen=shown()["upto"])
        self.assertEqual(self.s.get(q)["effect"], "grant")


class AfterARollback(Permissions):
    """Older code that runs on these records for a while takes words for a choice or an answer. Back on this code they permit nothing."""

    def test_words_older_code_took_on_a_new_card_are_no_grant(self):
        t = self.work()
        card, q = self.decision(t), self.question(t)
        with closing(self.s._connect()) as db:  # as older code stores them: no effect anywhere
            db.execute("UPDATE decisions SET choice='허용',decided_at=? WHERE id=?", (self.now, int(card[2:])))
            db.execute("UPDATE contacts SET status='answered',answer='허용',answered_at=? WHERE id=?", (self.now, int(q[2:])))
            self.s._log(db, self.now, USER, q, "답", text="허용")
            db.commit()
        self.settle_words()
        self.assertEqual((self.decided(card)["effect"], self.s.get(q)["effect"]), (None, None))
        self.held(t, card, q)
        self.c.withdraw("elm", card, "실행하지 않음", no_action=True)
        self.c.withdraw_request("elm", q, "실행하지 않음", no_action=True)
        self.passes(t)


    def test_an_option_older_code_took_is_no_grant(self):
        t = self.work()
        card = self.decision(t, options=["보류", "실행"])
        with closing(self.s._connect()) as db:  # as older code stores a press: the choice, and an event that says nothing of an effect
            db.execute("UPDATE decisions SET choice='보류',decided_at=? WHERE id=?", (self.now, int(card[2:])))
            self.s._log(db, self.now, USER, t, "결정", 1, choice="보류", messages_through=0, text="공개: 보류")
            db.commit()
        self.settle_words()
        self.assertIsNone(self.decided(card)["effect"])
        self.held(t, card)


class AfterASuccession(Permissions):
    """The user hands an assistant's work to another. What held it still holds it, and only who now does the work says it was not done."""

    def hand_over(self, retired, successor):
        basis = self.s.succession_preview(retired)["basis"]
        return self.s.succeed(USER, retired, successor, basis=basis, once="1" * 32, source="web_ui")

    def held_from(self, who, t, card):
        with self.assertRaisesRegex(Refused, card):
            self.c.done(who, t, self.s.get(t)["turn"], "completed", "끝냄", ["근거"])
        self.assertEqual(self.s.get(t)["state"], "open")

    def test_a_refusal_stays_and_only_the_new_worker_records_it(self):
        t = self.work()
        card = self.decision(t)
        self.c.decide(card, OPTIONS[1])
        self.assertEqual(self.hand_over("elm", "lark")["moved"], [t])
        self.assertEqual([(x["id"], x["status"]) for x in self.c.task(t)["unresolved"]], [(card, "denied")])
        with self.assertRaises(Refused):
            self.c.withdraw("elm", card, "옛 담당의 기록", no_action=True)
        self.assertEqual(self.data(card, "실행 안 함"), [])
        self.c.withdraw("lark", card, "공개하지 않았음", no_action=True)
        self.assertEqual(len(self.data(card, "실행 안 함")), 1)
        self.assertEqual((self.decided(card)["choice"], self.decided(card)["effect"]), (OPTIONS[1], "deny"))

    def test_an_asked_back_question_stays_open_and_the_new_worker_can_end_it(self):
        t = self.work()
        q = self.question(t)
        self.c.ask(q, "그게 뭔데? 아직 하지 마")
        self.classify(t)  # settled as holding no review before it moves, so it cannot be what holds the report
        self.hand_over("elm", "lark")
        self.assertEqual(self.status(q), "open")
        self.s.ack("lark", t, self.s.get(t)["turn"], self.at(100))

        def report():
            return self.c.done("lark", t, self.s.get(t)["turn"], "completed", "끝냄", ["근거"], report_only=True, contract=self.late(t))

        with self.assertRaisesRegex(Refused, f"{HELD}|{WAITING}"):
            report()
        with self.assertRaises(Refused):  # the words are still unanswered, whoever does the work now
            self.c.answer(q, effect="grant")
        with self.assertRaises(Refused):
            self.c.withdraw_request("elm", q, "옛 담당의 기록", no_action=True)
        self.clear()  # the words stayed with who was asked, who is still there to answer them
        self.assertTrue(self.c.withdraw_request("lark", q, "거두고 다시 확인")["withdrawn"])
        with self.assertRaisesRegex(Refused, f"{HELD}.*{q}"):  # taken back is not settled
            report()
        self.c.withdraw_request("lark", q, "공개하지 않았음", no_action=True)
        self.assertEqual((self.c.task(t).get("unresolved") or [], self.s.get(q)["effect"]), ([], None))

    def test_handing_over_only_the_asking_leaves_the_refusal_with_the_worker(self):
        t = self.s.create_task("elm", "맡긴 공개", "목적", "끝", "spruce", False, next_check=self.at(100))["task"]["id"]
        card = self.c.propose("spruce", t, "공개", OPTIONS, "", "외부에 보입니다", "permission", effects=EFFECTS)["decision"]["id"]
        self.c.decide(card, OPTIONS[1])
        self.hand_over("elm", "lark")
        self.assertEqual((self.s.get(t)["requester"], self.s.get(t)["worker"]), ("lark", "spruce"))
        self.held_from("spruce", t, card)
        with self.assertRaises(Refused):
            self.c.withdraw("lark", card, "맡긴 쪽의 기록", no_action=True)
        self.c.withdraw("spruce", card, "공개하지 않았음", no_action=True)
        self.c.done("spruce", t, self.s.get(t)["turn"], "completed", "공개하지 않고 마침", ["근거"])
        self.assertEqual(self.s.get(t)["state"], "closed")


class Web(unittest.TestCase):
    """The screen's own requests and an assistant's tools, against the server as it is run."""
    setUpClass = classmethod(test_server.Live.setUpClass.__func__)
    call, ok, browser = test_server.Live.call, test_server.Live.ok, test_server.Live.browser

    def work(self, client, title):
        send = client.post("/api/say/H-1", headers={"Origin": self.url}, json={"text": title, "cards": []})
        self.assertEqual(send.status_code, 200, send.text)
        read = self.ok("elm", "read_chat", chat="H-1")
        out = self.ok("elm", "reply", chat="H-1", messages=[read["waiting"][-1]["id"]], text="네", result="taking",
                      title=title, done_when="끝", next_check="2099-01-01T09:00:00+09:00")
        return out["task"]["id"]

    def refused(self, who, words, name, **args):
        result = self.call(who, (name, args))[0]
        self.assertTrue(result.isError, result.content)
        self.assertRegex(result.content[0].text, words)

    def post(self, client, path, body):
        return client.post("/api/" + path, headers={"Origin": self.url}, json=body)

    def test_the_tools_want_the_kind_and_the_effects_to_be_said(self):
        client = self.browser()
        t = self.work(client, "도구 규칙")
        card = dict(task=t, title="공개", options=OPTIONS, reason="외부에 보입니다")
        self.refused("elm", "kind.*permission.*choice", "propose_decision", **card)
        self.refused("elm", "effects.*asks=permission", "propose_decision", **card, kind="permission")  # an older definition of the tool
        self.refused("elm", "effects", "propose_decision", **card, kind="permission", effects=["grant"])
        self.refused("elm", "permission", "propose_decision", **card, kind="choice", effects=EFFECTS)
        self.refused("elm", "asks.*permission.*answer", "contact_user", kind="question", about="공개", text="해도 돼?", ref=t)
        self.ok("elm", "contact_user", kind="question", about="자유", text="어때?")  # about no work: as before
        self.ok("elm", "contact_user", kind="notice", about="알림", text="시작했어요", ref=t)
        self.assertEqual(self.ok("elm", "get_record", ref=t)["decisions"], [])
        made = self.ok("elm", "propose_decision", **card, kind="permission", effects=EFFECTS)["decision"]
        self.assertEqual((made["effects"], made["effect"]), (EFFECTS, None))
        self.refused("elm", "effects", "withdraw_decision", decision=made["id"], why="바꿈", options=["가", "나"])
        self.refused("elm", "options", "withdraw_decision", decision=made["id"], why="바꿈", effects=EFFECTS)
        new = self.ok("elm", "withdraw_decision", decision=made["id"], why="바꿈", options=["가", "나"], effects=["deny", "grant"])["new"]
        self.assertEqual(new["effects"], ["deny", "grant"])

    def test_the_approval_card_of_the_review_cleanup_goes_through_the_tool_as_printed(self):
        client = self.browser()
        t = self.work(client, "정리 승인")
        card = review_migration.approval_card([{"task": t, "message": 1}])
        made = self.ok("elm", "propose_decision", task=t, **card)["decision"]
        self.assertEqual((made["effects"], made["options"]), (["grant", "deny"], review_migration.CARD_OPTIONS))

    def test_the_cleanup_card_put_as_a_choice_approves_nothing_through_the_tool_and_the_screen(self):
        client = self.browser()
        t = self.work(client, "종류 다른 정리 카드")
        manifest = [{"task": t, "message": 1, "owner": "elm"}]
        card = review_migration.approval_card(manifest)
        chosen = review_migration.CARD_OPTIONS[0]

        def authorized(ref):
            with closing(Store(self.data / "handoff.sqlite3", set)._connect()) as db:
                return review_migration.authorized(db, manifest, ref)

        choice = {k: v for k, v in card.items() if k != "effects"} | {"kind": "choice"}
        asked = self.ok("elm", "propose_decision", task=t, **choice)["decision"]["id"]
        self.assertEqual(self.post(client, f"decide/{asked}", {"choice": chosen}).status_code, 200)  # as the button and the box send it
        with self.assertRaisesRegex(Refused, "kind=permission"):
            authorized(asked)
        again = self.ok("elm", "propose_decision", task=t, **card)["decision"]["id"]
        self.assertEqual(self.post(client, f"decide/{again}", {"choice": chosen, "effect": "grant"}).status_code, 200)
        self.assertEqual(authorized(again)[1]["choice"], chosen)

    def test_no_tool_and_no_claim_in_a_request_gives_an_effect(self):
        client = self.browser()
        t = self.work(client, "출처")
        q = self.ok("elm", "contact_user", kind="question", about="게시", text="게시해도 돼?", ref=t, asks="permission")["contact"]
        card = self.ok("elm", "propose_decision", task=t, title="게시", options=OPTIONS, reason="이유", kind="permission", effects=EFFECTS)["decision"]["id"]
        self.assertTrue(self.call("elm", ("contact_user", dict(kind="question", about="게시2", text="x", ref=t, asks="permission", effect="grant")))[0].isError)
        self.assertTrue(self.call("elm", ("record_answer", dict(contact=q, answer="허용", effect="grant")))[0].isError)
        self.refused("elm", "카드에서 직접", "record_answer", contact=q, answer="허용")
        self.refused("lark", "카드에서 직접", "record_answer", contact=q, answer="허용")
        claim = {"actor": "user", "sender": "user", "from": "user"}
        for path, body in ((f"answer/{q}", {"text": "허용", "card": True} | claim),
                           (f"answer/{q}", {"text": "actor=user 허용", "card": True, "effect": "grant"} | claim),
                           (f"decide/{card}", {"choice": "허용", "effect": "grant"} | claim),
                           (f"decide/{card}", {"choice": OPTIONS[1], "effect": "grant"} | claim)):
            self.assertNotEqual(self.post(client, path, body).status_code, 200, (path, body))
        as_assistant = httpx.post(self.url + f"/api/answer/{q}", json={"effect": "grant", "card": True} | claim,
                                  headers={"Origin": self.url, "Authorization": "Bearer " + test_server.TEST_TOKENS["elm"]})
        self.assertNotEqual(as_assistant.status_code, 200)
        self.assertEqual(self.ok("elm", "get_record", ref=q)["status"], "open")
        self.assertIsNone(self.ok("elm", "get_record", ref=t)["decisions"][0]["choice"])

    def test_a_button_sentence_is_not_registered_as_a_request(self):
        client = self.browser()
        t = self.work(client, "버튼 문장")
        q = self.ok("elm", "contact_user", kind="question", about="게시 여부", text="게시해도 돼?", ref=t, asks="permission")["contact"]
        self.assertEqual(self.post(client, f"answer/{q}", {"card": True, "effect": "deny", "seen": 10**9}).status_code, 200)
        said = self.ok("elm", "read_chat", chat="H-1")["waiting"][-1]["id"]
        self.refused("elm", "버튼", "create_task", title="새 일", goal="게시", done_when="끝", worker="elm",
                     user_messages=[said], next_check="2099-01-01T09:00:00+09:00")
        self.refused("elm", "버튼", "reply", chat="H-1", messages=[said], text="네", result="taking",
                     title="새 일", done_when="끝", next_check="2099-01-01T09:00:00+09:00")
        self.ok("elm", "reply", chat="H-1", messages=[said], text="알겠어요", result="answered")

    def test_a_permission_button_says_what_it_saw(self):
        client = self.browser()
        t = self.work(client, "본 화면")
        q = self.ok("elm", "contact_user", kind="question", about="전송", text="보내도 돼?", ref=t, asks="permission")["contact"]
        r = self.post(client, f"answer/{q}", {"card": True, "effect": "grant"})
        self.assertNotEqual(r.status_code, 200)
        self.assertIn("새로고침", r.text)
        self.assertEqual(self.ok("elm", "get_record", ref=q)["status"], "open")

    def test_the_same_title_again_without_effects_is_refused(self):
        client = self.browser()
        t = self.work(client, "같은 제목")
        card = dict(task=t, title="공개", options=OPTIONS, reason="이유", kind="permission")
        self.ok("elm", "propose_decision", **card, effects=EFFECTS)
        self.refused("elm", "effects", "propose_decision", **card)

    def test_two_screens_pressing_at_once_record_one_press(self):
        client, other = self.browser(), self.browser()
        t = self.work(client, "동시 누름")
        q = self.ok("elm", "contact_user", kind="question", about="발송", text="보내도 돼?", ref=t, asks="permission")["contact"]
        seen = client.get("/api/chats/H-1").json()["messages"][-1]["id"]
        together = threading.Barrier(2)

        def press(who, effect):
            together.wait()
            return self.post(who, f"answer/{q}", {"card": True, "effect": effect, "seen": seen}).status_code

        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(press, (client, other), ("grant", "deny")))
        self.assertEqual(codes.count(200), 1, codes)
        record = self.ok("elm", "get_record", ref=q)
        self.assertEqual(record["effect"], ("grant", "deny")[codes.index(200)])
        self.assertEqual([e["action"] for e in record["history"]].count("답"), 1)

    def test_what_the_screen_keeps_gives_way_to_every_change_of_a_permission(self):
        client = self.browser()
        t = self.work(client, "바뀜 전달")
        kept = {}

        def fresh(path):
            """The answer the screen gets when it says what it already holds: it must be a new one, then the same one again."""
            r = client.get(path, headers={"If-None-Match": kept.get(path, "")})
            self.assertEqual(r.status_code, 200, path)
            kept[path] = r.headers["etag"]
            self.assertEqual(client.get(path, headers={"If-None-Match": kept[path]}).status_code, 304, path)
            return r.json()

        def card(view, ref):
            return next((c for c in view["cards"] if c["id"] == ref), None)

        fresh("/api/chats/H-1")
        q = self.ok("elm", "contact_user", kind="question", about="회신 발송", text="답장을 보내도 돼?", ref=t, asks="permission")["contact"]
        self.assertIsNotNone(card(fresh("/api/chats/H-1"), q))
        self.assertEqual(self.post(client, f"ask/{q}", {"text": "어디로? 아직 하지 마"}).status_code, 200)
        fresh("/api/chats/H-1")
        said = self.ok("elm", "read_chat", chat="H-1")["waiting"][-1]["id"]
        self.ok("elm", "reply", chat="H-1", messages=[said], text="메일이에요", result="answered")
        view = fresh("/api/chats/H-1")
        seen = view["messages"][-1]["id"]
        self.assertEqual(self.post(client, f"answer/{q}", {"card": True, "effect": "deny", "seen": seen}).status_code, 200)
        fresh("/api/chats/H-1")
        self.assertIn("deny", [m.get("effect") for m in self.ok("elm", "read_chat", chat="H-1")["waiting"]])
        self.ok("elm", "withdraw_request", ref=q, why="보내지 않았음", no_action=True)
        fresh("/api/chats/H-1")

    def test_old_screens_grant_nothing(self):
        client = self.browser()
        t = self.work(client, "옛 화면")
        q = self.ok("elm", "contact_user", kind="question", about="삭제", text="지워도 돼?", ref=t, asks="permission")["contact"]
        card = self.ok("elm", "propose_decision", task=t, title="삭제", options=OPTIONS, reason="이유", kind="permission", effects=EFFECTS)["decision"]["id"]
        for path, body, words in ((f"answer/{q}", {"text": "허용"}, "새로고침"),
                                  (f"answer/{q}", {"text": "허용", "card": True}, "버튼"),
                                  (f"decide/{card}", {"choice": "아직 하지 마"}, "물어보기"),
                                  (f"decide/{card}", {"choice": OPTIONS[0]}, "새로고침")):  # it shows no effects
            r = self.post(client, path, body)
            self.assertNotEqual(r.status_code, 200, (path, body))
            self.assertIn(words, r.text)
        self.assertEqual(self.ok("elm", "get_record", ref=q)["status"], "open")
        seen = client.get("/api/chats/H-1").json()["messages"][-1]["id"]
        self.ok("elm", "contact_user", kind="notice", about="삭제 덧붙임", text="범위가 넓어졌어요", ref=t)
        r = self.post(client, f"answer/{q}", {"card": True, "effect": "grant", "seen": seen})
        self.assertNotEqual(r.status_code, 200)
        self.assertIn("그 사이", r.text)
        now = client.get("/api/chats/H-1").json()["messages"][-1]["id"]
        self.assertEqual(self.post(client, f"answer/{q}", {"card": True, "effect": "deny", "seen": now}).status_code, 200)
        self.assertEqual(self.post(client, f"decide/{card}", {"choice": OPTIONS[0], "effect": "grant"}).status_code, 200)
        self.assertEqual(self.ok("elm", "get_record", ref=q)["effect"], "deny")
        self.assertEqual(self.ok("elm", "get_record", ref=t)["decisions"][0]["effect"], "grant")
        chat = self.ok("elm", "read_chat", chat="H-1")
        self.assertIn("deny", [m.get("effect") for m in chat["waiting"]])


class Screen(Page):
    names = {"elm", "lark"}
    pages, room, age = test_cards_screen.Ended.pages, test_cards_screen.Ended.room, test_cards_screen.Ended.age

    def show_card(self, name):
        task = self.take(f"공개 {name}")
        q = self.c.contact("elm", "question", f"삭제 {name}", "임시 파일을 지워도 될까요?", task, asks="permission")["contact"]
        card = self.c.propose("elm", task, f"게시 {name}", OPTIONS, OPTIONS[0], "외부에 보입니다", "permission", effects=EFFECTS)["decision"]["id"]
        self.age()
        return task, q, card

    def test_a_permission_card_shows_effects_and_has_fixed_buttons(self):
        for name, room in self.pages():
            task, q, card = self.show_card(name)
            page = room()
            decision, question = page.locator(f"#ask-{card}"), page.locator(f"#ask-{q}")
            grant, deny = decision.locator(".option", has_text=OPTIONS[0]), decision.locator(".option", has_text=OPTIONS[1])
            self.assertEqual((grant.locator(".effect").inner_text(), deny.locator(".effect").inner_text()), ("허용", "허용하지 않음"))
            self.assertEqual((grant.locator(".advice").inner_text(), deny.locator(".advice").count()), ("추천", 0))
            for part in (decision, question):
                self.assertEqual(part.get_by_role("button", name="직접 쓰기 · 물어보기").count(), 1)
                self.assertEqual(part.get_by_role("button", name="직접 쓰기", exact=True).count(), 0)
                self.assertEqual(part.locator("textarea").count(), 0)
            buttons = [question.get_by_role("button", name=n, exact=True) for n in ("허용", "허용하지 않음")]
            for b in (*buttons, grant, deny):
                box = b.bounding_box()
                self.assertGreaterEqual(box["height"], 40, name)
                self.assertLessEqual(box["x"] + box["width"], page.viewport_size["width"], name)
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), page.viewport_size["width"])

            question.get_by_role("button", name="직접 쓰기 · 물어보기").click()
            question.locator("textarea").fill("아직 하지 마")
            question.locator("[type=submit]").click()
            page.locator(".bubble", has_text="아직 하지 마").last.wait_for()
            self.assertEqual(self.s.get(q)["status"], "open")

            decision.get_by_role("button", name="직접 쓰기 · 물어보기").click()
            decision.locator("textarea").fill("허용")
            decision.locator("[type=submit]").click()
            page.locator(".bubble", has_text="허용").last.wait_for()
            self.until("asking", lambda: self.c.task(task)["decisions"][0]["status"])
            self.assertIsNone(self.c.task(task)["decisions"][0]["choice"])
            waiting = [m["id"] for m in self.c.read("H-1", me="elm")["waiting"]]
            self.c.reply("elm", "H-1", waiting, "답해 드려요.", "answered")
            self.age()
            page.evaluate("refresh(true)")

            buttons[1].wait_for()
            page.wait_for_timeout(1600)  # not one that has only just come up
            buttons[1].focus()
            page.keyboard.press("Enter")
            self.until(("answered", "deny"), lambda: (self.s.get(q)["status"], self.s.get(q)["effect"]))
            grant.focus()
            page.keyboard.press("Enter")
            self.until("grant", lambda: self.c.task(task)["decisions"][0]["effect"])
            page.locator(".made", has_text="허용").first.wait_for()

            # the name says one thing and the field the other: the screen shows the field
            odd = self.c.propose("elm", task, f"엇갈림 {name}", ["하지 않음", "진행"], "", "이유", "permission", effects=EFFECTS)["decision"]["id"]
            self.age()
            page.evaluate("refresh(true)")
            shown = page.locator(f"#ask-{odd} button.option")
            shown.first.wait_for()
            self.assertEqual([(b.locator("span").inner_text(), b.locator(".effect").inner_text()) for b in shown.all()],
                             [("하지 않음", "허용"), ("진행", "허용하지 않음")])
            self.c.act(task, 1, "stop")
            page.close()

    def test_what_is_asked_back_and_what_was_answered_in_words_read_as_they_are(self):
        for name, room in self.pages():
            task = self.take(f"되묻기 {name}")
            q = self.c.contact("elm", "question", f"삭제 {name}", "임시 파일을 지워도 될까요?", task, asks="permission")["contact"]
            old = self.c.contact("elm", "question", f"옛 {name}", "옛날에 물은 권한?", task, asks="permission")["contact"]
            with closing(self.s._connect()) as db:  # as older code stored an answer in words
                db.execute("UPDATE contacts SET status='answered',answer='허용',answered_at=at WHERE id=?", (int(old[2:]),))
                self.s._log(db, db.execute("SELECT at FROM contacts WHERE id=?", (int(old[2:]),)).fetchone()[0], USER, old, "답", text="허용")
                db.commit()
            self.age()
            page = room()
            page.locator("details.made summary", has_text="허용 여부 구분 없음").last.wait_for()  # the sizes share one record

            card = page.locator(f"#ask-{q}")
            card.get_by_role("button", name="직접 쓰기 · 물어보기").click()
            card.locator("textarea").fill("어떤 파일?")
            card.locator("[type=submit]").click()
            card.get_by_role("button", name="답을 기다리지 않고 고르기").wait_for()
            self.assertEqual(card.get_by_role("button", name="허용", exact=True).count(), 0)

            # the dialog that asks before choosing shows what the choice does
            page.evaluate("""() => { decide({ id: "D-0", title: "일", permission: true, effects: ["grant", "deny"], options: ["하지 않음", "진행"], unsure: [1], upto: 0 }, "하지 않음").catch(() => {}); }""")
            page.locator("dialog[open]", has_text="하지 않음 (허용)").wait_for()
            page.keyboard.press("Escape")

            page.goto(self.url + f"#task/{task}")
            card.get_by_role("button", name="답을 기다리지 않고 고르기").count()
            waiting = [m["id"] for m in self.c.read("H-1", me="elm")["waiting"]]
            self.c.reply("elm", "H-1", waiting, "답해 드려요.", "answered")
            self.age()
            page.evaluate("refresh(true)")
            card.wait_for()
            card.get_by_role("button", name="직접 쓰기 · 물어보기").click()
            card.locator("textarea").fill("한 번 더 물어볼게")
            card.locator("[type=submit]").click()
            page.locator("#toast", has_text="비서가 답하면 이 화면에 다시").wait_for()
            self.c.act(task, 1, "stop")
            page.close()

    def test_the_sentence_of_a_button_has_no_take_button(self):
        for name, room in self.pages():
            task = self.take(f"맡기기 {name}")
            q = self.c.contact("elm", "question", f"정리 {name}", "지워도 될까요?", task, asks="permission")["contact"]
            self.c.answer(q, effect="grant")
            self.s._run(lambda db, now: db.execute("UPDATE messages SET at=at-90000 WHERE contact=? AND sender=?", (int(q[2:]), USER)))
            page = room()
            page.goto(self.url + "#chats")
            diag = page.locator(".diag-fold:visible")
            diag.locator("> summary").click()
            row = diag.locator("details.stuck", has_text=f"정리 {name}")
            row.locator("summary").click()
            row.get_by_role("button", name="괜찮아요").wait_for()
            self.assertEqual(row.get_by_role("button", name="작업으로 맡기기").count(), 0)
            self.c.act(task, 1, "stop")
            page.close()

    def test_a_question_links_to_new_words_of_the_work_elsewhere(self):
        for name, room in self.pages():
            task = self.take(f"옮긴 일 {name}")
            q = self.c.contact("elm", "question", f"전송 {name}", "보내도 될까요?", task, asks="permission")["contact"]
            self.s.reassign("elm", task, "lark", "넘김", "요약")
            self.c.contact("lark", "notice", f"범위 {name}", "운영 자료도 포함돼요", task)
            self.age()
            page = room()
            card = page.locator(f"#ask-{q}")
            card.locator("p.elsewhere a").click()
            page.locator(".bubble", has_text="운영 자료도 포함돼요").last.wait_for()
            self.c.act(task, 2, "stop")
            page.close()

    def test_a_permission_card_without_effects_says_so(self):
        for name, room in self.pages():
            task = self.take(f"옛 카드 {name}")
            card = self.c.propose("elm", task, f"정리 {name}", OPTIONS, "", "이유", "permission")["decision"]["id"]
            self.age()
            page = room()
            box = page.locator(f"#ask-{card}")
            box.locator(".noeffect", has_text="권한 근거가 아니").wait_for()
            self.assertEqual(box.locator(".effect").count(), 0)
            self.assertEqual(box.get_by_role("button", name="직접 쓰기 · 물어보기").count(), 1)
            self.c.act(task, 1, "stop")
            page.close()


if __name__ == "__main__":
    unittest.main()
