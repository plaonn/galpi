"""Adversarial interleavings. Frozen clock, disposable stores only."""

from store import Refused
from test_cards import CardCase
import test_contracts as ct
from test_chat import ended_as_before


class Boundaries(CardCase):
    def decision(self, t, kind=None):
        return self.c.propose("elm", t, "게시", ["yes", "no"], "", "범위", kind)["decision"]["id"]

    def test_h1_legacy_same_second(self):
        """A page that names no card, pressed in the second of the words. A result's card is in the two tests below: words no longer end it."""
        for kind in ("decision", "question"):
            with self.subTest(kind):
                h = self.c.open("elm", kind)["id"]
                t = self.work(kind, h)
                if kind == "decision":
                    d = self.decision(t, "permission")
                    press = lambda: self.c.decide(d, "yes")
                else:
                    q = self.c.contact("elm", "question", "방식", "어떻게?", t)["contact"]
                    press = lambda: self.c.answer(q, "이렇게")
                before = self.facts(t)
                self.c.say(h, "잠깐")
                with self.assertRaises(Refused):
                    press()
                self.assertEqual(self.facts(t), before)

    def reviewed(self, title):
        h = self.c.open("elm", title)["id"]
        t = self.work(title, h)
        self.c.done("elm", t, 1, "completed", "결과")
        return h, t

    def test_h1_legacy_same_second_words_put_on_a_result_are_confirmed_first(self):
        for how in ("on the box", "a reply to the report", "ended as before"):
            with self.subTest(how):
                h, t = self.reviewed(how)
                if how == "on the box":
                    self.c.say(h, "잠깐", task=t)
                elif how == "a reply to the report":
                    self.c.say(h, "잠깐", reply_to=self.c.show(h)["messages"][-1]["id"])
                else:
                    self.c.say(h, "잠깐")
                    ended_as_before(self.c, t)
                before = self.facts(t)
                with self.assertRaises(Refused):
                    self.c.act(t, 2, "accept")
                self.assertEqual(self.facts(t), before)

    def test_h1_legacy_same_second_general_words_leave_the_result(self):
        """Before, any words with one thing waiting ended its card, so this press was refused. Now only what the user put on the work is confirmed
        first; other words are not judged by what they say, and the button works. A turn or a card that is past is still refused."""
        h, t = self.reviewed("일반")
        first = self.c.task(t)["review_card"]
        self.c.say(h, "잠깐")
        with self.assertRaises(Refused):
            self.c.act(t, 1, "accept")  # the turn before the result
        with self.assertRaises(Refused):
            self.c.act(t, 2, "accept", card="R-1.0")
        self.assertEqual((self.s.get(t)["state"], self.c.task(t)["review_card"]), ("open", first))
        self.c.act(t, 2, "accept")
        self.assertEqual(self.s.get(t)["result"], "accepted")

    def test_h2_unknown_decision(self):
        t = self.work()
        d = self.decision(t)
        new = self.c.withdraw("elm", d, "변경", "색", ["A", "B"], kind="choice")["new"]["id"]
        self.c.withdraw("elm", new, "회수")
        self.refused(new, self.tell, t)
        self.c.withdraw("elm", new, "안 함", no_action=True)
        self.tell(t)

    def test_h2_unknown_question(self):
        t = self.work()
        self.c.contact("elm", "question", "게시", "게시?", t)
        self.c.withdraw_request("elm", "C-1", "변경")
        self.c.contact("elm", "question", "색", "색?", t, asks="answer", replaces="C-1")
        self.s.record_answer("elm", "C-2", "빨강")
        self.refused("C-2", self.tell, t)
        self.c.answer("C-2", "아니")
        self.clear()
        self.tell(t)


    def test_h4_original(self):
        h, m = self.say("정리해 줘. 내가 검수할게")
        t = self.c.reply("elm", h, [m], "네", "taking", "정리", "결과", self.at(1),
                         report_only=True, contract=dict(v=1, responsibility="take", plan=ct.PLAN))["task"]["id"]
        self.classify(t, "hold")  # their own words, recorded as what holds it
        with self.assertRaises(Refused):
            ct.Contract.report(self, t, ct.result(m))

    def test_h5_transfer(self):
        t = self.work()
        self.c.contact("elm", "question", "게시", "게시?", t, asks="permission")
        self.words(cards=["C-1"])
        self.clear()
        self.s.reassign("elm", t, "lark", "넘김", "진행")
        self.s.ack("lark", t, 2, self.at(200))
        with self.assertRaises(Refused):
            self.c.withdraw_request("elm", "C-1", "안 함", no_action=True)
        self.assertIn("unresolved", self.c.task(t))
        self.c.withdraw_request("lark", "C-1", "안 함", no_action=True)

    def test_h6_note_boundary(self):
        """Words put on the work after its note hold the report while they wait. Answered, they do not ask for the note to be written again."""
        t, m = ct.ObjectiveReport.take_pilot(self)
        old = ct.ObjectiveReport.observe(self, t)
        self.c.say_on_task(t, "조건 추가")
        with self.assertRaises(Refused):
            ct.ObjectiveReport.report(self, t, ct.attested(m, old))
        self.clear()
        ct.ObjectiveReport.report(self, t, ct.attested(m, old))
        self.assertEqual(self.s.get(t)["result"], "completed")

    def revise(self, t, m):
        self.c.read(self.h, me="elm")
        self.c.reply("elm", self.h, [m], "네", "answered", task=t, review_action="revise",
                     review_turn=1, next_action="수정", next_check=self.at(1))

    def foreign_message(self, reply):
        t = self.work()
        self.tell(t)
        self.handed("다른 일")
        parent = self.c.show(self.h)["messages"][-1]["id"]
        args = dict(reply_to=parent, cards=[]) if reply else dict(cards=[self.cards()["review"]])
        m, _ = self.words(**args)
        with self.assertRaises(Refused):
            self.revise(t, m)
        self.assertEqual(self.c.task(t)["state"], "closed")
        self.assertNotIn("can_go_on", self.c.read(self.h, me="elm"))

    def test_h7_foreign_card(self):
        self.foreign_message(False)

    def test_h7_foreign_reply(self):
        self.foreign_message(True)

    def test_h8_same_second_reopen(self):
        t = self.work()
        self.tell(t)
        self.c.say(self.h, "수정", task=t)
        self.revise(t, self.c.read(self.h)["waiting"][-1]["id"])
        d = self.decision(t, "permission")
        self.assertEqual(self.cards().get("decision"), d)
        self.c.say(self.h, "잠깐", cards=[d])
        self.clear()
        self.refused(d, self.tell, t, 2, summary="수정 완료", evidence=["새 근거"])

    def test_h8_question_on_each_side_of_acceptance(self):
        t = self.handed()
        old = self.c.contact("elm", "question", "이전", "이전?", t)["contact"]
        self.c.act(t, 2, "accept")
        new = self.c.contact("elm", "question", "이후", "이후?", t)["contact"]
        self.c.say(self.h, "고쳐 줘", task=t, cards=[])
        m = self.c.read(self.h, me="elm")["waiting"][-1]["id"]
        self.c.reply("elm", self.h, [m], "네", "answered", task=t, review_action="revise",
                     review_turn=2, next_action="수정", next_check=self.at(1))
        self.assertEqual(self.cards(), {"question": new})
        with self.assertRaises(Refused):
            self.c.answer(old, "옛 답")
        self.c.answer(new, "새 답")

    def test_m1_settled(self):
        for i in (1, 2):
            with self.subTest(i):
                q = self.c.contact("elm", "question", str(i), f"{i}?")["contact"]
                self.s.record_answer("elm", q, not_delivered=True)
                if i == 1:
                    self.c.contact("elm", "question", "다시", "다시?", replaces=q)
                else:
                    self.c.withdraw_request("elm", q, "안 함", no_action=True)
                for answer in (lambda: self.c.answer(q, "예"), lambda: self.s.record_answer("elm", q, "예")):
                    with self.assertRaises(Refused):
                        answer()

    def test_m2_decline(self):
        t = self.handed(ask="내가 검수할게", hold=True)
        self.c.withdraw_request("elm", t, "보고", 2, "확인", self.at(200))
        self.c.ask_report("elm", t, 3, "보고?")
        basis = self.c.task(t)["report_consent"]["basis"]
        self.answer(self.words(cards=[self.cards()["consent"]])[0])
        self.c.ask_report("elm", t, 3, "다시?")
        with self.assertRaises(Refused):
            self.c.decline_report(t, 3, basis)
        self.c.decline_report(t, 3, basis, self.cards()["consent"])

    def test_m3_branch(self):
        a, b = (self.c.open("elm", title)["id"] for title in ("가", "나"))
        q = self.c.contact("elm", "question", "색", "색?", chat=a)["contact"]
        self.answer(self.words(chat=a, cards=[q])[0], chat=a)
        with self.assertRaises(Refused):
            self.c.contact("elm", "question", "다시", "다시?", chat=b, replaces=q)
        self.assertIn("ended_requests", self.c.read(a, me="elm"))


class Narrowed(CardCase):
    """What the user reserved for exactly this work holds; a card that is over, other work and excluded actions do not."""

    def typed(self, ask, h=None, **plan):
        h = h or self.c.open("elm", ask[:20])["id"]
        _, m = self.say(ask, chat=h)
        t = self.c.reply("elm", h, [m], "네", "taking", "정리", "결과", self.at(200), report_only=True,
                         contract=dict(v=1, responsibility="take", plan=ct.PLAN | plan))["task"]["id"]
        return h, m, t

    def told(self, t, m, **more):
        return ct.Contract.report(self, t, ct.result(m), **more)

    def test_h4_closing_kept_for_the_users_approval(self):
        for ask in ("자료 정리해 줘. 내 승인 후에 완료로 해 줘", "자료 정리해 줘. 내가 승인한 뒤 끝내", "자료 정리해 줘. 승인 전에는 닫지 마", "자료 정리해 줘. 내가 확인한 다음에 완료 처리해 줘",
                    "자료 정리해 줘. 완료는 내 승인 후에 해 줘", "자료 정리해 줘. 내가 승인하기 전에는 이 작업을 끝내지 마"):
            with self.subTest(ask):
                h, m, t = self.typed(ask)
                self.classify(t, "hold")
                self.refused("허용 없이는", self.told, t, m)
                self.assertEqual(self.s.get(t)["state"], "open")
                self.told(t, m, report_only=False)  # shown to the user instead, and theirs to accept
                self.c.act(t, 2, "accept", card=self.cards(h)["review"])
                self.assertEqual(self.s.get(t)["result"], "accepted")

    def test_h4_other_approvals_are_left_to_what_they_are_about(self):
        for ask in ("자료 정리해 줘. 실거래 승인 전 하지 마", "자료 정리해 줘. 승인 후 배포를 끝내는 건 다음 일이야", "자료 정리해 줘. 확인 후 완료해 줘", "팀장 승인 전에 완료해 줘",
                    "자료 정리해 줘. 승인 없이 끝내도 돼", "승인 전에 완료해도 돼", "승인 후 완료된 건을 정리해 줘", "자료 정리해 줘"):
            with self.subTest(ask):
                _, m, t = self.typed(ask)
                self.classify(t)
                self.told(t, m)
                self.assertEqual(self.s.get(t)["result"], "completed")

    def test_h4_the_users_button_lifts_it_and_words_do_not(self):
        h, m, t = self.typed("자료 정리해 줘. 내 승인 후에 완료로 해 줘")
        self.classify(t, "hold")
        self.told(t, m, report_only=False)
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
        self.refused("허용 없이는", self.told, t, m, turn=3)
        v = self.c.task(t)["report_consent"]
        self.c.act(t, 3, "consent_report", scope="same", basis=v["basis"], seen=v["seen"])
        info = self.c.about(t)["work_contract"]
        ct.Contract.report(self, t, ct.result(m) | {k: info[k] for k in ("consent", "prior_event")}, turn=3)
        self.assertEqual(self.s.get(t)["result"], "completed")

    def test_h4_words_of_other_work_do_not_hold_this_one(self):
        self.now += 60
        old, _, _ = self.typed("옛 자료. 내 승인 후에 완료로 해 줘")
        h, m, t = self.typed("자료 정리해 줘", old)  # after an old request in the same place
        _, other = self.say("표도 만들어 줘. 내가 검수할게", chat=h)
        self.c.register("elm", [other], "표", "표", "표", "elm", next_check=self.at(200), contract=ct.PLAN | {"review": "required"})
        self.c.reply("elm", h, [other], "네", "answered", contract=ct.NONE)
        self.classify(t)
        self.told(t, m)
        self.assertEqual(self.s.get(t)["result"], "completed")

    def test_h7_a_reply_to_the_answer_about_another_result(self):
        """Talk about the result that waits never reopens the one before it. The card of that result stays (words no longer end it); in records from
        before it had ended, and the thread must lead no further there either."""
        for ended_before in (False, True):
            for deep in (0, 1, 3):
                with self.subTest(deep, ended_before=ended_before):
                    h = self.c.open("elm", f"갈래 {deep} {ended_before}")["id"]
                    a = self.work("가", h)
                    self.tell(a, summary="결과", evidence=["근거"])
                    b = self.work("나", h, hold=True)
                    self.c.done("elm", b, 1, "completed", "결과", ["근거"])
                    self.now += 60
                    card = self.cards(h)["review"]
                    m, ended = self.words("이건 왜?", h, cards=[card])
                    self.assertEqual((ended, self.cards(h).get("review")), ([], card))
                    if ended_before:
                        ended_as_before(self.c, b, m)
                    for i in range(deep + 1):
                        self.answer(m, chat=h)
                        said = self.c.show(h)["messages"][-1]["id"]
                        m = self.words("그러면 고쳐 줘" if i == deep else "그래서?", h, reply_to=said, cards=[])[0]
                    self.assertNotIn(a, [x["task"] for x in self.c.read(h, me="elm").get("can_go_on", {}).get("tasks", [])])
                    with self.assertRaises(Refused):
                        self.revised(a, m, h)
                    self.assertEqual(self.s.get(a)["state"], "closed")
                    self.revised(b, m, h)  # the same words are about the result that waits, for its assistant to take up
                    self.assertEqual((self.s.get(b)["holder"], self.s.get(a)["state"]), ("elm", "closed"))

    def test_h7_an_objection_put_on_the_older_result_is_not_taken_for_the_one_that_waits(self):
        h = self.c.open("elm", "명시한 이의")["id"]
        a = self.work("가", h)
        self.tell(a, summary="결과", evidence=["근거"])
        b = self.work("나", h, hold=True)
        self.c.done("elm", b, 1, "completed", "결과", ["근거"])
        self.now += 60
        card = self.cards(h)["review"]
        m = self.words("그러면 고쳐 줘", h, task=a, cards=[])[0]
        with self.assertRaises(Refused):
            self.revised(b, m, h)
        self.assertEqual((self.cards(h)["review"], self.s.get(b)["turn"]), (card, 2))
        self.assertTrue(self.revised(a, m, h)["reopened"])
        self.assertEqual(self.cards(h)["review"], card)

    def test_a_page_that_names_no_cards_ends_them_as_before_and_one_that_names_none_ends_none(self):
        for cards, status in ((None, "expired"), ([], "open")):
            t = self.s.create_task("elm", f"스스로 {cards}", "목적", "끝", "elm", next_check=self.at(200))["task"]["id"]
            self.assertIsNone(self.c.task(t).get("chat"))
            d = self.decision(t, "permission")
            self.c.say_on_task(t, "잠깐", cards=cards)
            self.assertEqual(self.c.task(t)["decisions"][0]["status"], status)

    def revised(self, t, m, h):
        self.c.read(h, me="elm")
        return self.c.reply("elm", h, [m], "네", "answered", task=t, review_action="revise", review_turn=self.c.task(t)["turn"], next_action="수정", next_check=self.at(200))

    def test_h7_its_own_line_of_replies_still_leads_back(self):
        for how in ("the report", "an answer about it", "nothing", "named"):
            with self.subTest(how):
                h = self.c.open("elm", how)["id"]
                a = self.work("가", h)
                self.tell(a, summary="결과", evidence=["근거"])
                told = self.c.show(h)["messages"][-1]["id"]
                if how == "an answer about it":
                    self.now += 60
                    self.answer(self.words("어떻게 했어?", h, reply_to=told)[0], chat=h)
                    told = self.c.show(h)["messages"][-1]["id"]
                self.now += 60
                m = self.words("고쳐 줘", h, **{} if how == "nothing" else {"task": a} if how == "named" else {"reply_to": told})[0]
                self.revised(a, m, h)
                self.assertEqual(self.s.get(a)["state"], "open")

    def test_the_permission_of_closed_work_below_is_settled_by_its_worker_only(self):
        t = self.work()
        below = self.s.create_task("elm", "하위", "목적", "끝", "elm", parent=t, next_check=self.at(200))["task"]["id"]
        d = self.decision(below, "permission")
        self.now += 60
        self.words(cards=[d])
        self.clear()
        self.c.done("elm", below, 1, "not_completed", "그만둠")
        self.refused(d, self.tell, t)
        before = self.facts(below)
        for me, more in (("lark", dict(no_action=True)), ("elm", {}), ("elm", dict(options=["예", "아니요"]))):
            with self.assertRaises(Refused):
                self.c.withdraw(me, d, "안 함", **more)
        self.refused(d, self.tell, t)
        self.c.withdraw("elm", d, "안 함", no_action=True)
        self.c.withdraw("elm", d, "안 함", no_action=True)  # said once
        self.assertEqual((self.events(d, "실행 안 함"), self.facts(below), self.c.task(below)["decisions"][0]["choice"]), (["실행 안 함"], before, None))
        with self.assertRaises(Refused):
            self.c.decide(d, "yes")
        self.refused("하위 작업", self.tell, t)  # the failed child still blocks completion

    def decision(self, t, kind=None):
        return self.c.propose("elm", t, "게시", ["yes", "no"], "", "범위", kind)["decision"]["id"]

    def test_a_permission_outlives_acceptance_and_reopening(self):
        for what in ("decision", "question", "question never touched"):
            for by in ("user", "assistant"):
                with self.subTest(what, by=by):
                    h = self.c.open("elm", f"{what} {by}")["id"]
                    t = self.work(f"{what} {by}", h)
                    self.c.done("elm", t, 1, "completed", "결과")  # nothing to show for it: theirs to look at, and no hold stays with the task
                    ref = self.decision(t, "permission") if what == "decision" else self.c.contact("elm", "question", f"게시 {t}", "게시?", t, asks="permission")["contact"]
                    self.now += 60
                    if what != "question never touched":
                        self.answer(self.words("잠깐", h, cards=[ref])[0], chat=h)
                    self.c.act(t, 2, "accept", card=self.cards(h)["review"])
                    self.now += 60
                    if by == "user":
                        self.c.act(t, 2, "reopen", "고쳐 줘")
                        self.s.ack("elm", t, 3, self.at(200))
                    else:
                        self.revised(t, self.words("고쳐 줘", h, task=t, cards=[])[0], h)
                    self.answer(*[m["id"] for m in self.c.read(h, me="elm")["waiting"]], chat=h) if self.c.read(h, me="elm")["waiting"] else None
                    self.assertEqual([x["id"] for x in self.c.task(t)["unresolved"]], [ref])
                    self.refused(ref, self.tell, t, 3, ("새 근거",))
                    self.assertNotIn("question", self.cards(h))  # what was asked is not live again
                    if what == "decision":
                        self.c.withdraw("elm", ref, "안 함", no_action=True)
                    else:
                        self.c.withdraw_request("elm", ref, "안 함", no_action=True)
                    self.assertNotIn("unresolved", self.c.task(t))
                    self.tell(t, 3, ("새 근거",))

    def test_after_reopening_it_can_be_asked_anew_and_answered(self):
        t = self.handed(hold=False, evidence=())
        d = self.decision(t, "permission")
        self.now += 60
        self.answer(self.words(cards=[d])[0])
        self.c.act(t, 2, "accept", card=self.cards()["review"])
        self.c.act(t, 2, "reopen", "고쳐 줘")
        self.s.ack("elm", t, 3, self.at(200))
        new = self.c.withdraw("elm", d, "아직 필요", options=["yes", "no"])["new"]["id"]
        self.c.decide(new, "yes")
        self.clear()
        self.assertNotIn("unresolved", self.c.task(t))
        self.tell(t, 3, ("새 근거",))

    def test_what_does_not_come_back_with_reopening(self):
        """A plain choice, one settled before, and a review whose card ended."""
        t = self.handed(hold=False, evidence=())
        choice, settled = self.decision(t, "choice"), self.c.propose("elm", t, "공개", ["yes", "no"], "", "r", "permission")["decision"]["id"]
        self.now += 60
        self.answer(self.words(cards=[choice, settled, self.cards()["review"]])[0])
        self.c.withdraw("elm", settled, "안 함", no_action=True)
        self.c.reply("elm", self.h, [], "이제 봐 주세요.", "answered", task=t, review_action="request", review_turn=2)
        self.c.act(t, 2, "accept", card=self.cards()["review"])
        self.c.act(t, 2, "reopen", "고쳐 줘")
        self.s.ack("elm", t, 3, self.at(200))
        self.assertNotIn("unresolved", self.c.task(t))
        self.tell(t, 3, ("새 근거",))
