"""Words never end or rest the card of a result; the user's buttons and the assistant taking it back do. Synthetic only."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import time
import unittest

from store import USER, Refused
from test_cards import GONE, CardCase
from test_cards_screen import ACCEPT, AGAIN
from test_ui import Page

PENDING = "이 결과에 대해 남긴 말에 아직 답이 없어요"


class Words(CardCase):
    def review(self, title="소개 이미지"):
        t = self.handed(title)
        return t, self.c.task(t)["review_card"]

    def stands(self, t, card, pending=None):
        """The same card, in the user's turn, with its buttons; pending: the unanswered words shown beside it."""
        v = self.c.task(t)
        self.assertEqual((v["review_card"], v.get("review_pending"), "review_talk" in v, v["holder"], v["turn"]), (card, pending, False, USER, 2))
        self.assertIn(t, [x["task"]["id"] for x in self.c.state()["mine"] if x["kind"] == "result"])

    def take_back(self, t, m, action="revise", turn=2):
        self.c.read(self.h, me="elm")
        return self.c.reply("elm", self.h, [m], "다시 볼게요.", "answered", task=t, review_action=action, review_turn=turn, next_action="확인", next_check=self.at(200))

    def test_a_question_about_the_work_keeps_the_card_and_is_confirmed_before_accepting(self):
        t, card = self.review()
        m, ended = self.words("언제 끝나?", task=t, cards=[card])  # a page from before names the card: it stays all the same
        self.assertEqual(ended, [])
        self.stands(t, card, [m])
        for despite in ([], None):  # a page that does not show the words
            self.refused("수락하지 않았습니다", self.c.act, t, 2, "accept", card=card, despite=despite)
        self.answer(m, task=t, review_action="explain", review_turn=2)
        self.stands(t, card)
        self.c.act(t, 2, "accept", card=card, despite=[])

    def test_reply_to_legacy_untagged_answer_to_one_named_work_holds_review(self):
        t, card = self.review("first")
        other, two = self.review("second")
        first = self.words("What is the evidence?", task=t)[0]
        self.answer(first)
        m = self.words("Please check the table again", reply_to=self.last(), cards=[])[0]
        self.stands(t, card, [m])
        self.stands(other, two)
        self.refused("수락하지 않았습니다", self.c.act, t, 2, "accept", card=card, despite=[])
        self.take_back(t, m)
        self.assertEqual(self.facts(t)["holder"], "elm")
        self.stands(other, two)

    def test_untagged_answer_to_two_named_words_of_same_work_holds_review(self):
        t, card = self.review("first")
        other, two = self.review("second")
        first = self.words("Evidence?", task=t)[0]
        second = self.words("Source?", task=t)[0]
        self.answer(first, second)
        m = self.words("Please check again", reply_to=self.last(), cards=[])[0]
        self.stands(t, card, [m])
        self.stands(other, two)
        self.refused("수락하지 않았습니다", self.c.act, t, 2, "accept", card=card, despite=[])
        self.c.act(t, 2, "accept", card=card, despite=[m])

    def test_untagged_answer_to_mixed_work_sources_is_not_a_single_target(self):
        a, one = self.review("first")
        b, two = self.review("second")
        first = self.words("Evidence?", task=a)[0]
        second = self.words("Source?", task=b)[0]
        self.answer(first, second)
        self.words("Please check again", reply_to=self.last(), cards=[])
        self.stands(a, one)
        self.stands(b, two)

    def test_untagged_answer_to_decision_keeps_unrelated_review_unchanged(self):
        t, card = self.review("first")
        other = self.work("second")
        d = self.c.propose("elm", other, "Color", ["Blue", "Green"], "", "Choice", "choice")["decision"]["id"]
        self.c.decide(d, "Blue", 1 << 40)
        self.answer(self.last())
        m = self.words("Please check again", reply_to=self.last(), cards=[])[0]
        self.not_about(t, card, m)

    def test_untagged_answer_to_named_word_and_other_decision_stays_mixed(self):
        t, card = self.review("first")
        other = self.work("second")
        d = self.c.propose("elm", other, "Color", ["Blue", "Green"], "", "Choice", "choice")["decision"]["id"]
        self.c.decide(d, "Blue", 1 << 40)
        button = self.last()
        first = self.words("Evidence?", task=t, cards=[])[0]
        self.answer(first, button)
        self.words("Please check again", reply_to=self.last(), cards=[])
        self.stands(t, card)

    def test_confirmed_acceptance_covers_only_the_words_that_were_shown(self):
        t, card = self.review()
        first = self.words("색은 왜 이래?", task=t)[0]
        second = self.words("하나 더", task=t)[0]
        self.refused("수락하지 않았습니다", self.c.act, t, 2, "accept", card=card, despite=[first])
        self.c.act(t, 2, "accept", card=card, despite=[first, second])
        self.assertEqual(self.s.get(t)["result"], "accepted")

    def test_verify_and_revise_take_the_review_back_and_the_old_card_is_stale(self):
        for action, text, aimed in (("verify", "숫자 다시 확인해", True), ("revise", "색을 바꿔 줘", False)):
            with self.subTest(action):
                t, card = self.review(action)
                m = self.words(text, task=t if aimed else "", cards=[])[0]
                self.stands(t, card, [m] if aimed else None)
                self.take_back(t, m, action)
                self.assertEqual((self.facts(t)["holder"], self.facts(t)["turn"]), ("elm", 3))
                self.refused("", self.c.act, t, 2, "accept", card=card, despite=[m])
                self.c.done("elm", t, 3, "completed", "결과", ["새 근거"])
                new = self.c.task(t)["review_card"]
                self.assertNotEqual(new, card)
                self.refused(GONE, self.c.act, t, 4, "accept", card=card, despite=[])
                self.c.act(t, 4, "accept", card=new, despite=[])
                self.now += 60

    def test_explain_and_request_leave_a_waiting_card(self):
        t, card = self.review()
        m = self.words("이건 뭐야?", task=t)[0]
        self.answer(m, task=t, review_action="request", review_turn=2)
        self.stands(t, card)
        self.assertTrue(self.c.reply("elm", self.h, [], "봐 주세요.", "answered", task=t, review_action="request", review_turn=2)["already_requested"])
        self.stands(t, card)

    def test_several_works_and_another_works_approval(self):
        a, one = self.review("첫 결과")
        b, two = self.review("둘째 결과")
        other = self.work("다른 작업")
        d = self.c.propose("elm", other, "게시할까요?", ["예", "아니요"], "", "이유", "permission", effects=["grant", "deny"])["decision"]["id"]
        self.now += 60
        for text, more in (("좋아", {}), (f"{other} 게시 승인해", {}), ("게시 승인해", {"task": other}), ("오늘 일정 알려 줘", {"cards": [one, two]})):
            self.words(text, **more)
            self.stands(a, one), self.stands(b, two)
        said = next(m["id"] for m in self.c.show(self.h)["messages"] if m.get("task") == b and m["from"] != USER)
        m = self.words("여기는 왜?", reply_to=said)[0]
        self.stands(a, one), self.stands(b, two, [m])
        self.c.act(a, 2, "accept", card=one, despite=[])  # nothing said of the other work holds this one

    def test_a_target_the_user_named_holds_even_where_the_words_write_another_number(self):
        """How it was sent is what counts; the words are not read. It only asks for a confirmation."""
        t, card = self.review()
        m = self.words("T-99처럼 해 줘", task=t)[0]
        self.stands(t, card, [m])
        self.c.act(t, 2, "accept", card=card, despite=[m])

    def test_a_number_written_out_only_says_what_the_assistant_may_take_up(self):
        """The one reading of the words here (test_body_authority lists it). No card ends, nothing is shown as unanswered and accepting is not held."""
        a, one = self.review("첫 결과")
        b, two = self.review("둘째 결과")
        both = self.words(f"{a}이랑 {b} 둘 다 이상해")[0]
        plain = self.words("표가 틀렸어")[0]
        named = self.words(f"{a} 표가 틀렸어")[0]
        self.stands(a, one), self.stands(b, two)
        for t, m in ((a, both), (b, both), (a, plain), (b, plain), (b, named)):
            with self.assertRaises(Refused):
                self.take_back(t, m)
        self.stands(a, one), self.stands(b, two)
        self.take_back(a, named)
        self.assertEqual(self.s.get(a)["holder"], "elm")
        self.stands(b, two)
        self.c.act(b, 2, "accept", card=two, despite=[])

    def test_another_number_alone_keeps_the_words_from_the_only_result_that_waits(self):
        t, card = self.review()
        m = self.words("T-99 표가 틀렸어")[0]
        with self.assertRaises(Refused):
            self.take_back(t, m)
        self.stands(t, card)

    def said_of(self, task):
        """The last thing the assistant said under this work."""
        return next(m["id"] for m in reversed(self.c.show(self.h)["messages"]) if m.get("task") == task and m["from"] != USER)

    def not_about(self, t, card, m):
        with self.assertRaises(Refused):
            self.take_back(t, m, "verify")
        with self.assertRaises(Refused):
            self.take_back(t, m)
        self.stands(t, card)

    def test_a_reply_within_another_works_talk_never_serves_the_result_that_waits(self):
        for how in ("a finished work", "an open work", "further up the thread"):
            with self.subTest(how):
                self.setUp()
                other = self.work("다른 일")
                if how != "an open work":
                    self.tell(other)
                    self.now += 60
                above = self.said_of(other)
                t, card = self.review()
                if how == "further up the thread":
                    first = self.words("그건 어땠어?", reply_to=above)[0]
                    self.answer(first)
                    above = self.c.show(self.h)["messages"][-1]["id"]
                for text in ("그러면 고쳐 줘", f"{t}도 고쳐 줘"):
                    self.not_about(t, card, self.words(text, reply_to=above, cards=[])[0])
                self.c.act(t, 2, "accept", card=card, despite=[])
                self.doCleanups()

    def test_work_named_on_the_box_holds_over_what_the_words_answer(self):
        other = self.work("다른 일")
        above = self.said_of(other)
        t, card = self.review()
        m = self.words("이것처럼 고쳐 줘", task=t, reply_to=above)[0]
        self.stands(t, card, [m])
        self.take_back(t, m)
        self.assertEqual(self.s.get(t)["holder"], "elm")

    def asked(self, t, kind):
        if kind == "decision":
            return self.c.propose("elm", t, "게시할까요?", ["예", "아니요"], "", "이유", "permission", effects=["grant", "deny"])["decision"]["id"]
        return self.c.contact("elm", "question", "방식", "어떻게 할까요?", t, asks="answer")["contact"]

    def test_words_that_ended_the_works_own_question_or_decision_may_still_revise_it(self):
        for kind, how in [(k, h) for k in ("decision", "question") for h in ("named by the screen", "an old page", "a reply to it")]:
            if (kind, how) == ("decision", "a reply to it"):
                continue  # a decision is no message
            with self.subTest(kind, how=how):
                self.setUp()
                b, two = self.review("둘째 결과")
                t, card = self.review("첫 결과")
                ident = self.asked(t, kind)
                more = {"cards": [ident]} if how == "named by the screen" else {}
                if how == "a reply to it":
                    more = {"reply_to": self.c.show(self.h)["messages"][-1]["id"]}
                if how == "an old page":
                    self.c.act(b, 2, "accept", card=two)  # it ends a card without being told which only where one work waits
                m, ended = self.words("그거 말고 다시 해 줘", **more)
                self.assertEqual(ended, [ident])
                if how != "an old page":
                    self.not_about(b, two, m)
                self.stands(t, card)
                self.take_back(t, m)
                self.assertEqual(self.s.get(t)["holder"], "elm")
                with closing(self.s._connect()) as db:  # nothing was chosen, answered or allowed in the user's name
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE action IN ('결정','답','사용자의 답')").fetchone()[0], 0)
                self.assertTrue(self.c.task(t)["unresolved"])
                self.refused("", self.c.act, t, 2, "accept", card=card, despite=[])  # the card of before is past
                self.assertEqual(self.s.get(t)["state"], "open")
                self.doCleanups()

    def test_words_that_ended_only_another_works_card_grant_nothing(self):
        t, card = self.review()
        other = self.work("다른 작업")
        ident = self.asked(other, "decision")
        m, ended = self.words("그거 말고 다시 해 줘", cards=[ident])
        self.assertEqual(ended, [ident])
        self.not_about(t, card, m)

    def test_a_reply_to_a_notice_of_the_work_is_confirmed_before_accepting(self):
        t, card = self.review()
        other, two = self.review("다른 결과")
        self.c.contact("elm", "notice", "알림", "한 곳을 더 봐 주세요.", t)
        m = self.words("이 부분은 아니야", reply_to=self.c.show(self.h)["messages"][-1]["id"], cards=[])[0]
        self.stands(t, card, [m]), self.stands(other, two)
        for despite in ([], None):
            self.refused("새로고침", self.c.act, t, 2, "accept", card=card, despite=despite)
        self.c.act(other, 2, "accept", card=two, despite=[])
        self.c.act(t, 2, "accept", card=card, despite=[m])

    def test_a_plain_reply_to_a_question_neither_answers_it_nor_holds_back_accepting(self):
        t, card = self.review()
        ident = self.asked(t, "question")
        m, ended = self.words("첫 번째로", reply_to=self.c.show(self.h)["messages"][-1]["id"])
        self.assertEqual(ended, [ident])
        self.assertEqual([(x["id"], x["status"]) for x in self.c.task(t)["unresolved"]], [(ident, "expired")])
        with closing(self.s._connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT status,answer FROM contacts").fetchone()), ("open", None))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE action IN ('결정','답','사용자의 답')").fetchone()[0], 0)
        self.stands(t, card)

    # one request, two works

    FILED = ("no work", "the first", "the second", "taking the second")

    def two(self, filed):
        """One request becomes two works, as the tools allow it, and one answer takes it up. Both results then wait. Returns the works and that answer."""
        self.c.say(self.h, "소개 이미지와 안내문 둘 다 해 줘", cards=[])
        m = self.c.read(self.h, me="elm")["waiting"][-1]["id"]
        a = self.c.register("elm", [m], "소개 이미지", "목적", "끝", "elm", next_check=self.at(200))["task"]["id"]
        if filed == "taking the second":
            b = self.c.reply("elm", self.h, [m], "둘 다 맡았어요.", "taking", "안내문", "끝", self.at(200))["task"]["id"]
        else:
            b = self.c.register("elm", [m], "안내문", "목적", "끝", "elm", next_check=self.at(200))["task"]["id"]
            on = {"no work": {}, "the first": {"task": a}, "the second": {"task": b}}[filed]
            self.c.reply("elm", self.h, [m], "둘 다 맡았어요.", "answered", **on)
        answer = self.c.show(self.h)["messages"][-1]["id"]
        self.now += 60
        self.judged(a, b)
        for t in (a, b):
            self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.now += 60
        return (a, self.c.task(a)["review_card"]), (b, self.c.task(b)["review_card"]), answer

    def last(self):
        return self.c.show(self.h)["messages"][-1]["id"]

    def test_a_reply_to_the_answer_that_took_up_two_works_may_revise_the_one_it_writes(self):
        for filed, further in [(f, False) for f in self.FILED] + [("the second", True)]:
            with self.subTest(filed, further_down=further):
                self.setUp()
                (a, one), (b, two), above = self.two(filed)
                if further:  # the talk went on, about neither in particular
                    self.answer(self.words("고마워", reply_to=above, cards=[])[0])
                    above = self.last()
                m = self.words(f"{a} 고쳐 줘", reply_to=above, cards=[])[0]
                self.not_about(b, two, m)
                # what holds back an acceptance is still only how the words were sent, and this answer was filed under that work
                self.stands(a, one, [m] if filed == "the first" and not further else None)
                self.take_back(a, m)
                self.assertEqual((self.facts(a)["holder"], self.facts(a)["turn"]), ("elm", 3))
                self.stands(b, two)
                self.c.act(b, 2, "accept", card=two, despite=[])
                self.doCleanups()

    def test_the_answer_to_both_serves_no_unclear_or_other_work(self):
        for filed in ("no work", "the second"):
            with self.subTest(filed):
                self.setUp()
                c, three = self.review("다른 결과")
                (a, one), (b, two), above = self.two(filed)
                for text in ("고쳐 줘", f"{a}이랑 {b} 고쳐 줘", f"{a} 말고 {c} 고쳐 줘", f"{c} 고쳐 줘", "T-99 고쳐 줘"):
                    m = self.words(text, reply_to=above, cards=[])[0]
                    self.not_about(a, one, m) if filed == "no work" else self.assertRaises(Refused, self.take_back, a, m)
                    self.assertRaises(Refused, self.take_back, c, m)
                    if filed == "no work":
                        self.not_about(b, two, m)
                self.assertEqual([self.s.get(t)["holder"] for t in (a, b, c)], [USER] * 3)
                self.doCleanups()

    def test_talk_of_the_other_work_further_down_still_stands_in_the_way(self):
        (a, one), (b, two), above = self.two("no work")
        self.answer(self.words(f"{b}은 어떻게 했어?", reply_to=above, cards=[])[0], task=b, review_action="explain", review_turn=2)
        self.not_about(a, one, self.words(f"{a} 고쳐 줘", reply_to=self.last(), cards=[])[0])

    def test_an_answer_sent_before_the_second_work_was_made_took_up_only_the_first(self):
        self.c.say(self.h, "소개 이미지 해 줘", cards=[])
        m = self.c.read(self.h, me="elm")["waiting"][-1]["id"]
        a = self.c.reply("elm", self.h, [m], "네.", "taking", "소개 이미지", "끝", self.at(200))["task"]["id"]
        above = self.last()
        b = self.c.register("elm", [m], "안내문", "목적", "끝", "elm", next_check=self.at(200))["task"]["id"]
        self.judged(a, b)
        for t in (a, b):
            self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.now += 60
        two = self.c.task(b)["review_card"]
        self.not_about(b, two, self.words(f"{b} 고쳐 줘", reply_to=above, cards=[])[0])

    def test_a_report_of_one_work_to_the_same_request_is_no_answer_to_both(self):
        for later in (60, 0):  # also a report within the very second the request was answered
            with self.subTest(later=later):
                self.setUp()
                self.report_to_the_same_request(later)
                self.doCleanups()

    def report_to_the_same_request(self, later):
        self.c.say(self.h, "값을 알아보고 안내문도 써 줘", cards=[])
        m = self.c.read(self.h, me="elm")["waiting"][-1]["id"]
        a = self.c.register("elm", [m], "안내문", "목적", "끝", "elm", next_check=self.at(200))["task"]["id"]
        b = self.c.register("elm", [m], "값 알아보기", "목적", "끝", "elm", next_check=self.at(200), report_only=True)["task"]["id"]
        self.c.reply("elm", self.h, [m], "둘 다 맡았어요.", "answered", task=a)
        self.now += later
        report = self.tell(b)["message"]
        self.judged(a)
        self.c.done("elm", a, 1, "completed", "결과", ["근거"])
        with closing(self.s._connect()) as db:  # the report, too, is a reply to the request
            self.assertTrue(db.execute("SELECT 1 FROM reply_edges WHERE message=? AND parent=?", (report, m)).fetchone())
        self.now += 60
        one = self.c.task(a)["review_card"]
        self.not_about(a, one, self.words(f"{a} 고쳐 줘", reply_to=report, cards=[])[0])

    # another work's decision that a message ended in passing

    def passing(self, **more):
        """A result waits, another work asks something, and the user says something that ends that asking."""
        t, card = self.review()
        other = self.work("다른 작업")
        ident = self.asked(other, "decision")
        g, ended = self.words(**({"text": "참고해 둬", "cards": [ident]} | {k: v(other) if callable(v) else v for k, v in more.items()}))
        self.assertEqual(ended, [ident])
        return t, card, other, ident, g

    def test_another_works_decision_ended_in_passing_stands_in_no_way(self):
        for up in ("the message itself", "the answer to it"):
            with self.subTest(up):
                self.setUp()
                t, card, other, ident, g = self.passing()
                if up == "the answer to it":
                    self.answer(g)
                    g = self.last()
                m = self.words(f"{t} 고쳐 줘", reply_to=g, cards=[])[0]
                self.stands(t, card)
                self.take_back(t, m)
                self.assertEqual(self.s.get(t)["holder"], "elm")
                self.assertEqual(self.c.task(other)["decisions"][0]["status"], "expired")  # still nothing chosen or allowed
                with closing(self.s._connect()) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE action IN ('결정','답','사용자의 답')").fetchone()[0], 0)
                self.doCleanups()

    def test_the_request_for_the_work_may_itself_have_ended_one_in_passing(self):
        other = self.work("다른 작업")
        ident = self.asked(other, "decision")
        self.c.say(self.h, "안내문 써 줘", cards=[ident])
        g = self.c.read(self.h, me="elm")["waiting"][-1]["id"]
        t = self.c.reply("elm", self.h, [g], "네.", "taking", "안내문", "끝", self.at(200))["task"]["id"]
        self.judged(t)
        self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.now += 60
        m = self.words(f"{t} 고쳐 줘", reply_to=g, cards=[])[0]
        self.take_back(t, m)
        self.assertEqual(self.s.get(t)["holder"], "elm")

    def test_only_an_ending_in_passing_is_passed_over(self):
        said = lambda other: self.said_of(other)
        cases = (("it writes another number", {"text": lambda other: f"{other} 그건 빼"}, "{t} 고쳐 줘"),
                 ("it was put on that work", {"task": lambda other: other}, "{t} 고쳐 줘"),
                 ("it replied to that work", {"reply_to": said}, "{t} 고쳐 줘"),
                 ("no number is written", {}, "고쳐 줘"),
                 ("it replied to something itself", {"reply_to": lambda other: self.words("잠깐", cards=[])[0]}, "{t} 고쳐 줘"),
                 ("both numbers are written", {}, "{t}이랑 {other} 고쳐 줘"))
        for name, more, text in cases:
            with self.subTest(name):
                self.setUp()
                t, card, other, ident, g = self.passing(**more)
                self.not_about(t, card, self.words(text.format(t=t, other=other), reply_to=g, cards=[])[0])
                self.doCleanups()

    def test_another_works_question_ended_in_passing_is_not_passed_over(self):
        t, card = self.review()
        ident = self.asked(self.work("다른 작업"), "question")
        g, ended = self.words("참고해 둬", cards=[ident])
        self.assertEqual(ended, [ident])
        self.not_about(t, card, self.words(f"{t} 고쳐 줘", reply_to=g, cards=[])[0])

    def test_neither_serves_words_of_before_the_result_nor_opens_ended_work(self):
        t = self.work("안내문")
        other = self.work("다른 작업")
        ident = self.asked(other, "decision")
        g = self.words("참고해 둬", cards=[ident])[0]
        early = self.words(f"{t} 고쳐 줘", reply_to=g, cards=[])[0]
        self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.now += 60
        card = self.c.task(t)["review_card"]
        self.not_about(t, card, early)
        self.clear()
        self.c.act(t, 2, "accept", card=card, despite=[])
        self.now += 60
        m = self.words(f"{t} 고쳐 줘", reply_to=g, cards=[])[0]
        seen = self.c.read(self.h, me="elm")
        self.assertNotIn(t, [x["task"] for x in seen.get("can_go_on", {}).get("tasks", [])])
        self.assertRaises(Refused, self.take_back, t, m)
        self.assertEqual(self.s.get(t)["state"], "closed")


class Screen(Page):
    def pages(self):
        engines = [("chrome", self.browser), ("webkit", self.play.webkit.launch())]
        self.addCleanup(engines[-1][1].close)
        for name, browser in engines:
            for width in (390, 1200):
                page = browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 500, is_mobile=width < 500).new_page()
                page.set_default_timeout(8000)
                page.goto(self.url + "#chat/H-1")
                page.locator(".composer textarea").wait_for()
                yield f"{name} {width}", page

    def write(self, page, text):
        page.locator(".composer textarea").fill(text)
        page.locator(".composer [type=submit]").click()
        page.locator(".bubble", has_text=text).last.wait_for()

    def test_a_question_about_the_work_keeps_the_button_and_accepting_is_confirmed(self):
        for name, page in self.pages():
            task = self.result(f"소개 이미지 {name}", "요약")
            time.sleep(1.1)  # said after the result was handed in
            page.reload()
            card = page.locator(f"#ask-R-{task}")
            card.get_by_role("button", name=ACCEPT).wait_for()
            self.write(page, f"오늘 일정 알려 줘 {name}")
            self.assertEqual((card.get_by_role("button", name=ACCEPT).count(), card.get_by_text(PENDING).count()), (1, 0))
            page.evaluate("(id) => { talkingOf.set(current.chat.id, { id }); draw(true); }", task)
            page.locator(".tag", has_text="작업에 대해").wait_for()
            self.assertEqual(page.locator(".tag.ends").count(), 0)  # nothing says it ends, and it does not
            self.write(page, f"언제 끝나 {name}")
            card.get_by_text(PENDING).wait_for()
            self.assertEqual((card.get_by_role("button", name=AGAIN).count(), card.get_by_role("button", name=ACCEPT).count()), (0, 1))
            card.get_by_role("button", name=ACCEPT).click()
            box = page.locator("dialog[open]")
            box.get_by_role("button", name="돌아가기").click()
            self.assertEqual(self.c.task(task)["state"], "open")
            page.wait_for_timeout(700)
            card.get_by_role("button", name=ACCEPT).click()
            box.get_by_role("button", name="그래도 수락하기").click()
            page.locator("#toast", has_text="수락했어요").wait_for()
            self.assertEqual(self.c.task(task)["view"], "done")
            page.close()

    def reply(self, page, width, to, text):
        """The reply button of the message that says `to`, as the user presses it."""
        source = page.locator("[data-message]", has_text=to).last
        button = source.get_by_role("button", name="답장 ·")
        if width < 500:
            source.locator(".bubble").tap()
            button.tap()
        else:
            button.press("Enter")
        page.locator(".replying").wait_for()
        self.write(page, text)

    def revise(self, task, m):
        self.c.read("H-1", me="elm")
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        return self.c.reply("elm", "H-1", [m], "다시 볼게요.", "answered", task=task, review_action="revise", review_turn=2, next_action="수정", next_check=soon)

    def said(self):
        return self.c.show("H-1")["messages"][-1]["id"]

    def two_works(self, name):
        """Two results of one request, taken up by one answer that was filed under the second."""
        soon = datetime.now(timezone.utc) + timedelta(hours=3)
        self.c.say("H-1", f"소개 이미지와 안내문 {name}", cards=[])
        m = self.c.read("H-1", me="elm")["waiting"][-1]["id"]
        a, b = (self.c.register("elm", [m], f"{title} {name}", "목적", "끝", "elm", next_check=soon)["task"]["id"] for title in ("소개 이미지", "안내문"))
        self.c.reply("elm", "H-1", [m], f"둘 다 맡았어요 {name}", "answered", task=b)
        for t in (a, b):
            self.s.done("elm", t, 1, "completed", "요약", ["근거"])
        return a, b

    def test_a_written_number_in_a_reply_to_the_answer_for_both_and_after_an_ending_in_passing(self):
        for name, page in self.pages():
            with self.subTest(name):
                width = int(name.split()[1])
                a, b = self.two_works(name)
                time.sleep(1.1)
                page.reload()
                one, two = page.locator(f"#ask-R-{a}"), page.locator(f"#ask-R-{b}")
                one.get_by_role("button", name=ACCEPT).wait_for()
                self.reply(page, width, f"둘 다 맡았어요 {name}", f"{a} 고쳐 줘 {name}")
                m = self.said()
                with self.assertRaises(Refused):
                    self.revise(b, m)
                self.assertEqual((two.get_by_role("button", name=ACCEPT).count(), two.get_by_text(PENDING).count()), (1, 0))
                self.revise(a, m)
                one.get_by_role("button", name=ACCEPT).wait_for(state="detached")
                self.assertEqual((self.s.get(a)["holder"], self.s.get(b)["holder"]), ("elm", USER))
                # a plain message ends the decision of some other work that the screen shows waiting
                task = self.result(f"게시 글 {name}", "요약")
                other = self.take(f"다른 작업 {name}")
                decision = self.c.propose("elm", other, f"게시할까요 {name}", ["예", "아니요"], "", "이유", "permission", effects=["grant", "deny"])["decision"]["id"]
                time.sleep(1.1)
                page.reload()
                page.locator(f"#ask-{decision}").wait_for()
                page.wait_for_timeout(1700)  # a card that only just came up is not what words are about
                self.write(page, f"참고해 둬 {name}")
                page.wait_for_function("id => !document.querySelector(`#ask-${id} .choices button:not([disabled])`)", arg=decision)
                self.assertEqual(self.c.task(other)["decisions"][0]["status"], "expired")
                first = self.said()
                self.c.read("H-1", me="elm")
                self.c.reply("elm", "H-1", [first], f"알겠어요 {name}", "answered")
                page.locator(".bubble", has_text=f"알겠어요 {name}").wait_for()
                self.reply(page, width, f"알겠어요 {name}", f"{task} 고쳐 줘 {name}")
                card = page.locator(f"#ask-R-{task}")
                self.assertEqual(card.get_by_role("button", name=ACCEPT).count(), 1)
                self.revise(task, self.said())
                card.get_by_role("button", name=ACCEPT).wait_for(state="detached")
                self.assertEqual((self.s.get(task)["holder"], self.c.task(other)["decisions"][0]["status"]), ("elm", "expired"))
                page.close()

    def test_replies_the_works_own_decision_and_words_that_arrive_under_the_dialog(self):
        for name, page in self.pages():
            with self.subTest(name):
                width = int(name.split()[1])
                other = self.take(f"다른 작업 {name}")
                self.c.contact("elm", "notice", f"남 {name}", f"다른 작업 소식 {name}", other)
                task = self.result(f"소개 이미지 {name}", "요약")
                time.sleep(1.1)
                page.reload()
                card = page.locator(f"#ask-R-{task}")
                card.get_by_role("button", name=ACCEPT).wait_for()
                # a reply within other work's talk is not about this result
                self.reply(page, width, f"다른 작업 소식 {name}", f"그러면 고쳐 줘 {name}")
                with self.assertRaises(Refused):
                    self.revise(task, self.said())
                self.assertEqual((card.get_by_role("button", name=ACCEPT).count(), card.get_by_text(PENDING).count()), (1, 0))
                # a reply to a notice of this work is shown and confirmed; words that come while the dialog is open are not covered by it
                self.c.contact("elm", "notice", f"이 {name}", f"한 곳 더 봐 주세요 {name}", task)
                page.locator(".bubble", has_text=f"한 곳 더 봐 주세요 {name}").wait_for()
                self.reply(page, width, f"한 곳 더 봐 주세요 {name}", f"이 부분은 아니야 {name}")
                card.get_by_text(PENDING).wait_for()
                card.get_by_role("button", name=ACCEPT).click()
                box = page.locator("dialog[open]")
                box.get_by_role("button", name="그래도 수락하기").wait_for()
                self.c.say("H-1", f"하나 더 {name}", task=task, cards=[])
                box.get_by_role("button", name="그래도 수락하기").click()
                page.get_by_text("새로고침해 주세요").first.wait_for()
                self.assertEqual(self.c.task(task)["state"], "open")
                page.reload()
                card.get_by_role("button", name=ACCEPT).click()
                box.get_by_role("button", name="그래도 수락하기").click()
                page.locator("#toast", has_text="수락했어요").wait_for()
                # words that end the work's own decision can still take its review back
                task = self.result(f"게시 글 {name}", "요약")
                time.sleep(1.1)
                decision = self.c.propose("elm", task, f"게시할까요 {name}", ["예", "아니요"], "", "이유", "permission", effects=["grant", "deny"])["decision"]["id"]
                page.reload()
                page.locator(f"#ask-{decision}").wait_for()
                page.wait_for_timeout(1700)  # a card that only just came up is not what words are about
                card = page.locator(f"#ask-R-{task}")
                self.write(page, f"그거 말고 다시 해 줘 {name}")
                m = self.said()
                page.wait_for_function("id => !document.querySelector(`#ask-${id} .choices button:not([disabled])`)", arg=decision)
                self.assertEqual((card.get_by_role("button", name=ACCEPT).count(), self.c.task(task)["decisions"][0]["status"]), (1, "expired"))
                stale = self.c.task(task)["review_card"]
                self.revise(task, m)
                card.get_by_role("button", name=ACCEPT).wait_for(state="detached")
                with self.assertRaises(Refused):
                    self.c.act(task, 2, "accept", card=stale, despite=[])
                self.assertEqual(self.s.get(task)["holder"], "elm")
                page.close()


if __name__ == "__main__":
    unittest.main()
