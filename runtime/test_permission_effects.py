"""A permission is granted only by the user's button that says so. No words grant one or settle one, and a refusal stays until
it is recorded that nothing was done. Synthetic only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
import json
import threading
import unittest

import httpx

import test_server
from store import Refused, USER
from test_cards import CardCase
from test_cards_screen import Ended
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

    def test_work_with_a_refusal_is_not_made_a_standing_role_nor_offered_a_report(self):
        t = self.work()
        self.c.answer(self.question(t), effect="deny")
        self.settle_words()
        with self.assertRaisesRegex(Refused, "미결|허용하지 않은"):
            self.c.standing_convert("elm", t, 1, "살림", "계속 살핌", user_direct=True)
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
        self.assertEqual(self.post(client, f"answer/{q}", {"card": True, "effect": "deny"}).status_code, 200)
        self.assertEqual(self.post(client, f"decide/{card}", {"choice": OPTIONS[0], "effect": "grant"}).status_code, 200)
        self.assertEqual(self.ok("elm", "get_record", ref=q)["effect"], "deny")
        self.assertEqual(self.ok("elm", "get_record", ref=t)["decisions"][0]["effect"], "grant")
        chat = self.ok("elm", "read_chat", chat="H-1")
        self.assertIn("deny", [m.get("effect") for m in chat["waiting"]])


class Screen(Page):
    pages, room, age = Ended.pages, Ended.room, Ended.age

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
