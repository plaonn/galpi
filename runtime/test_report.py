from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from unittest.mock import patch

from hooks import Hooks
from test_chat import ChatCase, ended_as_before
from store import Refused


class Reports(ChatCase):
    def plan(self, text="설계 검토해 줘", report=True, chat=None, hold=False):
        h, m = self.say(text, chat=chat)
        t = self.c.reply("elm", h, [m], "네", "taking", "설계 검토", "결론", self.at(2), report_only=report)["task"]["id"]
        self.classify(t, "hold" if hold else "no_effect")
        return t

    def report(self, t, turn=1, summary="두 항목입니다.", evidence=("표",), me="elm"):
        contract = None if self.offer(t) or not self.c.about(t)["asked"] else self.late(t)
        return self.c.done(me, t, turn, "completed", summary, evidence, report_only=True, contract=contract)

    def offer(self, t):
        return self.c.task(t).get("report_consent")

    def consent(self, t, scope="same", **over):
        """The user's button, with what their screen showed."""
        v = self.offer(t)
        sent = {"scope": scope, "basis": v["basis"], "seen": v["seen"]} | over
        return self.c.act(t, sent.pop("turn", self.c.task(t)["turn"]), "consent_report", **sent)

    def test_review_is_default_both_ways(self):
        for flag in (False, True):
            t = self.plan(report=flag)
            self.assertEqual(self.c.done("elm", t, 1, "completed", "결과")["task"]["holder"], "user")
            self.refused("다른 결과", self.report, t)

    def test_checked_work_of_any_kind_is_told_without_review(self):
        asks = ("버튼 색 바꿔서 배포해 줘", "설명하고 배포", "조회하고 메일 보내", "알려주고 삭제", "진행해", "검수 없이 끝내", "검수받을 필요 없어, 고쳐 줘", "내가 확인 안 해도 돼",
                "직접 확인까지 하고 알려 줘", "내가 확인한 오류 고쳐 줘", "로딩 화면을 보여준 뒤 넘어가게 해 줘", "결과 보고 정리해 줘")
        for ask in asks:
            with self.subTest(ask):
                h, m = self.say(ask)  # taken as any other work: nothing was said then about how it ends
                t = self.c.reply("elm", h, [m], "네", "taking", ask, "끝", self.at(2))["task"]["id"]
                self.classify(t)
                self.report(t, summary="바꾸고 배포까지 끝냈습니다.", evidence=("시험 12개 통과", "https://example.test/a?v=1"))
                v = self.s.get(t)
                self.assertEqual((v["state"], v["result"]), ("closed", "completed"))
                self.assertEqual([e["actor"] for e in v["history"] if e["action"] == "끝냄"], ["elm"])  # nobody accepted anything
                self.assertEqual(self.c.show(h)["results"], [])

    def test_the_user_keeps_the_judging(self):
        for ask in ("설명 후 내가 검수", "설계 설명은 내가 리뷰할게", "고치고 검수 받아", "배포는 승인 받고 해", "시안 두 개 만들어 보여주고 진행해", "let me review it first", "마음에 드는지 볼 수 있게"):
            with self.subTest(ask):
                h, m = self.say(ask)
                t = self.c.reply("elm", h, [m], "네", "taking", ask, "끝", self.at(2), report_only=True)["task"]["id"]
                self.classify(t, "hold")  # their own words, quoted: this is what holds, not their wording
                self.refused("허용 없이는", self.report, t)
                self.assertEqual(self.c.done("elm", t, 1, "completed", "결과", ["근거"])["task"]["holder"], "user")

    def test_what_is_not_verified_failed_or_still_to_judge_is_reviewed(self):
        t = self.plan()
        for args in (dict(me="lark"), dict(turn=2), dict(evidence=[])):
            with self.subTest(args), self.assertRaises(Refused):
                self.report(t, **args)
        self.refused("completed", self.c.done, "elm", t, 1, "not_completed", "중단", report_only=True)
        self.refused("completed", self.c.done, "elm", t, 1, "completed", "결과", ["근거"], check=["볼 것"], report_only=True)
        self.s.note("elm", t, "시험이 실패해 고치는 중")  # a note on the way does not speak for the result
        self.c.done("elm", t, 1, "completed", "실패하던 시험이 통과합니다. 미해결 문제 없음.", ["표"], report_only=True)  # no contract needed
        self.assertEqual(self.s.get(t)["result"], "completed")

    def test_work_the_user_chose_to_check(self):
        t = self.s.create_task("elm", "스스로", "목적", "끝", "elm", next_check=self.at(2))["task"]["id"]
        self.c.adopt([{"id": t, "turn": 1}])
        self.refused("허용", self.report, t)

    JUDGED = "설계 검토해 줘. 내가 검수할게"  # the user said to look at it themselves

    def test_following_up_after_review_needs_the_users_word(self):
        t = self.plan(self.JUDGED, report=False, hold=True)
        self.c.done("elm", t, 1, "completed", "첫 결과.", ["표"])
        self.now += 1
        self.assertIsNone(self.offer(t))  # not taken back
        h, m = self.say("표를 한 번 더 확인해 줘")
        self.c.reply("elm", h, [m], "볼게요.", "answered", task=t, review_action="verify", review_turn=2, next_action="표 확인", next_check=self.at(2))
        more = dict(turn=3, summary="첫 결과.", evidence=("표", "다시 센 표"))
        self.refused("허용 없이는", self.report, t, **more)
        self.consent(t, "evidence")
        self.assertEqual(self.c.about(t)["report_consent"]["scope"], "evidence")
        h, m = self.say("잠깐만")
        self.c.reply("elm", h, [m], "네", "answered")
        self.assertEqual((self.offer(t)["granted"], self.offer(t)["lapsed"]["why"]), (None, "그 뒤에 남긴 말이 있어요."))
        self.refused("사용자 메시지", self.report, t, **more)
        self.consent(t, "evidence")  # given anew
        self.report(t, **more)
        self.assertEqual(self.s.get(t)["result"], "completed")
        self.assertEqual([r["verdict"] for r in self.c.show(h)["results"]], ["withdrawn"])
        self.assertIsNone(self.offer(t))

    def test_returned_work_needs_new_evidence_and_is_reviewed_where_the_user_said_so(self):
        t = self.plan(self.JUDGED, report=False, hold=True)
        self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.c.act(t, 2, "return", "다시")
        self.classify(t)
        self.s.ack("elm", t, 3, self.at(3))
        self.refused("허용 없이는", self.report, t, 3)
        self.assertIsNone(self.offer(t))
        t = self.plan(report=False)  # nothing held it, so its success was told; the user opens it again and says they will judge
        self.assertEqual(self.c.done("elm", t, 1, "completed", "결과", ["근거"])["task"]["state"], "closed")
        self.c.act(t, 1, "reopen", "고치고 다시 내가 검수할게")
        self.classify(t, "hold")
        self.s.ack("elm", t, 2, self.at(3))
        self.refused("허용 없이는", self.report, t, 2)
        self.assertIsNone(self.offer(t))
        t = self.plan(self.JUDGED, report=False, hold=True)
        self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.c.act(t, 2, "return", "다시")
        self.s.ack("elm", t, 3, self.at(3))
        self.classify(t)
        seen = self.c.task(t)["review_terms"]
        # their button lets it be told; that it was sent back still asks for something new
        self.c.act(t, 3, "review_term", term="release", scope="task", seen=seen["seen"], basis=seen["basis"])
        self.refused("새 근거", self.report, t, 3, evidence=("근거",))
        self.report(t, 3, evidence=("근거", "고친 뒤 다시 센 표"))
        self.assertEqual((self.s.get(t)["result"], [r["verdict"] for r in self.c.show("H-1")["results"]][-1]), ("completed", "returned"))  # the user's own word on it stays

    def test_real_result_once_and_reopen(self):
        h = self.c.open("elm", "설계")["id"]
        t = self.plan(chat=h)
        self.c.seen(h, self.c.read(h)["recent"][-1]["id"])
        self.c.change("user", h, archived=True, anyway=True)
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(self.report, [t, t])
        self.assertEqual(a["message"], b["message"])
        self.assertEqual(bool(a.get("already_done")) + bool(b.get("already_done")), 1)
        view = self.c.show(h)
        self.assertFalse(view["chat"]["archived"])
        self.assertEqual(view["chat"]["unread"], 1)
        self.assertEqual(view["results"], [])
        self.assertEqual(self.c.task(t)["result"], "completed")
        self.assertEqual(self.c._run(lambda db, now: self.c._waited(db, int(h[2:]))), [])
        self.c.change("user", h, archived=True, anyway=True)
        self.report(t)
        self.assertTrue(self.c.show(h)["chat"]["archived"])
        for _ in range(2):
            self.c.act(t, 1, "reopen", "다시 비교")
        self.assertEqual(self.c.task(t)["turn"], 2)
        self.assertTrue(self.report(t)["already_done"])
        self.s.ack("elm", t, 2, self.at(3))
        self.refused("새 근거", self.report, t, 2)
        self.assertEqual(self.c.done("elm", t, 2, "completed", "새 결과", ["새 근거"], contract=self.late(t))["task"]["result"], "completed")
        self.assertEqual(self.c.show(h)["results"], [])

    def test_pending(self):
        t = self.plan()
        self.c.say_on_task(t, "무슨 뜻?")
        self.refused("미답", self.report, t)
        self.c.reply("elm", "H-1", [self.c.read("H-1")["waiting"][0]["id"]], "뜻", "answered")
        self.c.contact("elm", "question", "시각", "언제?", t)
        self.refused("미답", self.report, t)
        self.c.withdraw_request("elm", "C-1", "불필요", no_action=True)
        self.c.propose("elm", t, "색", ["가", "나"], "가", "이유", "choice")
        self.refused("미답", self.report, t)
        self.c.withdraw("elm", "D-1", "불필요")
        self.classify(t)
        self.report(t)

    def test_handled_followup_changes_scope(self):
        t = self.plan("설계 검토하고 알려 줘")
        h, m = self.say("내가 확인할게")
        self.c.reply("elm", h, [m], "네", "answered")
        self.classify(t, "hold")
        self.refused("검수", self.report, t)

    def test_grant_does_not_outlive_more_user_words(self):
        t = self.plan(self.JUDGED, report=False, hold=True)
        self.c.done("elm", t, 1, "completed", "두 항목입니다.", ["표"])
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(2))
        self.consent(t)
        h, m = self.say("잠깐만")
        self.c.reply("elm", h, [m], "네", "answered")
        self.refused("사용자 메시지", self.report, t, 3)

    def test_atomic(self):
        t = self.plan()
        before = self.rows()
        with patch.object(self.s, "_close", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.report(t)
        self.assertEqual(before, self.rows())

    def test_exact_user_grant(self):
        t = self.plan(self.JUDGED, report=False, hold=True)
        self.c.done("elm", t, 1, "completed", "두 항목입니다.", ["표"])
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(2))
        self.refused("허용 없이는", self.report, t, 3)
        self.refused("바뀌어", self.consent, t, turn=2)
        self.consent(t)
        self.refused("다릅니다", self.report, t, 3, evidence=["다른 표"])
        self.refused("다릅니다", self.report, t, 3, evidence=["표", "덧붙인 표"])
        self.refused("다릅니다", self.report, t, 3, "다른 결과")
        self.report(t, 3)
        self.c.act(t, 3, "reopen", "검토")
        self.assertEqual([r["verdict"] for r in self.c.show("H-1")["results"]], ["withdrawn"])

    def test_failed_and_return(self):
        for outcome in ("completed", "not_completed"):
            t = self.plan(self.JUDGED, report=False, hold=True)
            self.c.done("elm", t, 1, outcome, "결과", ["근거"])
            if outcome == "completed":
                self.c.act(t, 2, "return", "다시")
                self.s.ack("elm", t, 3, self.at(3))
            else:
                self.c.withdraw_request("elm", t, "보류", 2, "확인", self.at(3))
            self.assertIsNone(self.offer(t))
            self.refused("허용 없이는", self.report, t, 3)
        t = self.plan()
        self.c.done("elm", t, 1, "not_completed", "막힘", ["근거"])
        self.c.withdraw_request("elm", t, "다시 해 봄", 2, "확인", self.at(3))
        self.refused("새 근거", self.report, t, 3, evidence=("근거",))
        self.report(t, 3, evidence=("다시 돌린 시험",))

    def test_register_needs_answer(self):
        h, m = self.say("조회해 줘")
        t = self.c.register("elm", [m], "조회", "목록", "건수", "elm", next_check=self.at(1), report_only=True)["task"]["id"]
        self.refused("미답", self.report, t)
        self.c.reply("elm", h, [m], "네", "answered", task=t)
        self.classify(t)
        self.report(t)


class ReviewConversation(ChatCase):
    def ready(self, title="설계 설명", outcome="completed"):
        t = self.take(title)["id"]
        self.c.act(t, 1, "review_term", term="hold")  # the user's button: they judge this one, so its result waits as a card
        self.c.done("elm", t, 1, outcome, "결과", ["근거"])
        self.now += 1
        return t

    def words(self, t="", text="근거가 뭐야?"):
        self.c.say("H-1", text, t)
        return self.c.read("H-1")["waiting"][-1]["id"]

    def over(self, t, text="근거가 뭐야?"):
        """Words after which the card of the result is over, as records from before have it."""
        m = self.words(text=text)
        ended_as_before(self.c, t, m)
        return m

    def reply(self, t, m, action="explain", turn=2, **overrides):
        opts = dict(task=t, review_action=action, review_turn=turn)
        if action != "explain":
            opts.update(next_check=self.at(1), next_action="표 확인")
        return self.c.reply("elm", "H-1", [m], "표를 기준으로 합니다.", "answered", **(opts | overrides))

    def test_plain_and_revision(self):
        t = self.ready()
        m = self.over(t)
        other = self.words(t, "표를 고쳐")
        history = self.s.get(t)["history"]
        self.assertEqual(self.c.read("H-1", me="elm")["tasks"][0]["review_messages"], [m, other])
        self.reply(t, m)
        self.assertEqual(self.s.get(t)["history"], history)  # what the user said ended the card, and answering adds nothing
        self.assertEqual(self.c.task(t)["review_talk"], [other])
        last = self.words(t)
        self.reply(t, other, "revise")
        v = self.c.task(t)
        self.assertEqual((v["holder"], v["turn"], v["view"], v["acked"]), ("elm", 3, "doing", True))
        self.assertEqual(v["history"][-2]["messages"], [other])
        self.assertEqual(self.c.read("H-1")["waiting"][0]["id"], last)
        self.assertEqual(self.c.show("H-1")["results"][0]["verdict"], "withdrawn")
        self.c.reply("elm", "H-1", [last], "답", "answered")
        self.assertEqual(self.c.task(t)["holder"], "elm")
        self.refused("이미 처리", self.reply, t, other, "revise")
        self.assertNotIn("report_consent", self.c.task(t))  # asked to change it, what comes is another result

    def test_multiple_and_stale(self):
        a, b = self.ready(), self.ready("둘")
        m = self.words()
        self.refused("분명", self.reply, a, m, "verify")
        n = self.words(a)
        before = self.rows()
        self.refused("분명", self.reply, b, n, "verify")
        self.refused("분명", self.reply, a, n, "verify", 1)
        self.refused("next_action", self.reply, a, n, "verify", next_check=None)
        self.refused("뒤", self.reply, a, n, "verify", next_check=self.at(-1))
        self.assertEqual(before, self.rows())
        self.reply(a, n, "verify")
        self.assertEqual(self.c.task(b)["holder"], "user")
        self.assertEqual(self.c.read("H-1")["waiting"][0]["id"], m)

    def test_accept_race(self):
        t = self.ready()
        m = self.words(t)
        def attempt(fn):
            try:
                fn()
                return True
            except Refused:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(attempt, [lambda: self.c.act(t, 2, "accept", despite=[m]), lambda: self.reply(t, m, "verify")])), 1)
        self.assertEqual(bool(self.c.read("H-1")["waiting"]), self.c.task(t)["state"] == "closed")

    def test_explicit_link(self):
        a, b = self.ready(), self.take("다른 일")["id"]
        before = self.s.get(b)
        for args in [(a, 1, b, 1), (a, 2, b, 2), (a, 2, a, 2), (b, 1, a, 2)]:
            self.refused("다시", self.c.supersede, *args)
        for _ in range(2):
            self.c.supersede(a, 2, b, 1)
        self.assertEqual(self.s.get(a)["result"], "cancelled")
        self.assertEqual(self.s.get(a)["history"][-1]["replacement"], b)
        self.assertEqual(self.s.get(b)["history"], before["history"] + [self.s.get(b)["history"][-1]])
        self.assertEqual(self.s.get(b)["history"][-1]["replaces"], a)
        self.assertEqual(self.c.show("H-1")["results"][0]["verdict"], "superseded")
        self.refused("끝난", self.c.act, a, 2, "accept")

    def test_only_eligible_successor(self):
        a = self.ready()
        b = self.take("다른 비서", who="lark")["id"]
        failed = self.ready("실패", "not_completed")
        target = self.take("새 일")["id"]
        self.refused("다시", self.c.supersede, a, 2, b, 1)
        self.refused("다시", self.c.supersede, failed, 2, target, 1)
        self.refused("다시", self.c.supersede, a, 2, failed, 2)
        self.words(a)
        self.refused("다시", self.c.supersede, a, 2, target, 1)
        self.assertEqual(self.c.task(a)["holder"], "user")

    def ask(self, t, ids=(), turn=2, text="이제 검수해 주세요.", **more):
        return self.c.reply("elm", "H-1", list(ids), text, "answered", task=t, review_action="request", review_turn=turn, **more)

    def resting(self, t):
        state = self.c.state()
        out = "review_talk" in self.c.task(t)
        self.assertEqual((t in [x["id"] for x in state["moving"]], t in [x["task"]["id"] for x in state["mine"] if x["kind"] == "result"]), (out, not out))
        return out

    def test_talk_rests_until_the_assistant_asks_again(self):
        t = self.ready()
        m = self.over(t)
        history = self.s.get(t)["history"]
        self.assertEqual(self.reply(t, m)["resting_review"]["tasks"], [{"task": t, "turn": 2}])
        self.assertEqual((self.c.task(t)["review_talk"], self.c.task(t)["view"], self.resting(t)), ([], "review", True))
        self.assertIn("review_resting", self.c.read("H-1", me="elm")["tasks"][0])
        for text, result in (("오늘 저녁 뭐 먹지", "answered"), ("그렇구나", "noted")):  # plain answers, several, whatever was said
            n = self.words(text=text)
            self.c.reply("elm", "H-1", [n], "네." if result == "answered" else "", result)
            self.assertTrue(self.resting(t))
        last = self.words(t, "아직 궁금해")
        self.refused("아직 답하지", self.ask, t)
        for wrong in (dict(turn=1), dict(turn=3)):
            self.refused("분명", self.ask, t, [last], **wrong)
        self.refused("설명만", self.ask, t, [last], next_check=self.at(1))
        card = history[-1]["card"]
        self.ask(t, [last])
        self.assertFalse(self.resting(t))
        self.assertEqual(self.s.get(t)["history"][:-1], history)  # the task is what it was, and only the new card is written down
        again = self.s.get(t)["history"][-1]
        self.assertEqual((again["action"], again["after_card"], again["message"]), ("검수 다시 요청", card, m))
        self.assertNotIn(self.c.task(t)["review_card"], (None, card))
        before = self.rows()
        self.assertTrue(self.ask(t)["already_requested"])
        self.assertEqual(self.rows(), before)

    def test_asked_again_with_nothing_left_to_answer_and_put_away(self):
        t = self.ready()
        h = self.c.open("elm", "곁")["id"]
        self.reply(t, self.over(t))
        self.c.seen("H-1", self.c.read("H-1")["recent"][-1]["id"])
        said = self.ask(t)["message"]
        self.assertFalse(self.resting(t))
        self.assertEqual(self.c.show("H-1")["messages"][-1]["id"], said)
        other = self.take("곁의 일")["id"]
        self.c.shift(other, h, "H-1", 1, 0, "elm")
        self.c.done("elm", other, 1, "completed", "결과")
        self.c.say(h, "이건?", other)
        m = self.c.read(h)["waiting"][-1]["id"]
        ended_as_before(self.c, other, m)
        self.c.reply("elm", h, [m], "설명", "answered", task=other, review_action="explain", review_turn=2)
        self.c.seen(h, self.c.read(h)["recent"][-1]["id"])
        self.c.change("user", h, archived=True, anyway=True)
        self.c.reply("elm", h, [], "이제 검수해 주세요.", "answered", task=other, review_action="request", review_turn=2)
        self.assertFalse(self.c.show(h)["chat"]["archived"])

    def test_the_user_takes_a_new_card_and_accepts_and_nothing_is_asked_after(self):
        t = self.ready()
        self.reply(t, self.over(t))
        self.refused("끝났습니다", self.c.act, t, 2, "accept", despite=[])
        self.c.act(t, 2, "review_again")
        self.c.act(t, 2, "accept", despite=[], card=self.c.task(t)["review_card"])
        self.assertEqual(self.s.get(t)["result"], "accepted")
        self.refused("분명", self.ask, t)

    def test_taken_back_and_handed_in_again_is_a_fresh_review(self):
        t = self.ready()
        self.reply(t, self.words(t))
        self.c.withdraw_request("elm", t, "다시 확인", 2, "확인", self.at(3))
        self.assertNotIn("review_talk", self.c.task(t))
        self.refused("분명", self.ask, t)
        self.c.done("elm", t, 3, "completed", "새 결과", ["근거"])
        self.assertTrue(self.resting(t) is False)
        self.refused("분명", self.ask, t)  # the old turn

    def test_other_work_said_meanwhile(self):
        t = self.ready()
        card = self.c.task(t)["review_card"]
        for text, named in (("숙소도 알아봐 줘", ()), ("식당도", ([],))):  # a page that names no cards, and one that does: other work either way
            self.c.say("H-1", text, cards=named[0] if named else None)
            self.c.reply("elm", "H-1", [self.c.read("H-1")["waiting"][-1]["id"]], "네", "taking", text, "끝", self.at(4))
            self.assertFalse(self.resting(t))
            self.assertEqual(self.c.task(t)["review_card"], card)

    def test_what_has_to_be_chosen_shows_apart(self):
        t = self.ready()
        self.reply(t, self.over(t))
        self.c.propose("elm", t, "색", ["가", "나"], "", "이유")
        mine = self.c.state()["mine"]
        self.assertEqual([(x["kind"], x["task"]["id"]) for x in mine], [("decision", t)])
        self.assertIn(t, [x["id"] for x in self.c.state()["moving"]])

    def test_asking_again_and_accepting_at_once(self):
        t = self.ready()
        m = self.words(t)
        ended_as_before(self.c, t, m)
        def attempt(fn):
            try:
                fn()
                return True
            except Refused:
                return False
        with ThreadPoolExecutor(2) as pool:
            done = list(pool.map(attempt, [lambda: self.c.act(t, 2, "accept", despite=[m]), lambda: self.ask(t, [m])]))
        self.assertEqual(done, [False, True])  # the card the button was on is over, whichever came first, and the new one is another
        self.assertEqual(self.c.task(t)["state"], "open")
        self.c.act(t, 2, "accept", despite=[], card=self.c.task(t)["review_card"])
        self.assertEqual(self.s.get(t)["result"], "accepted")


class ReportConsent(ChatCase):
    """What only the user's button on their own screen gives: one result taken back, one turn, as far as they picked."""

    plan, report, offer, consent = Reports.plan, Reports.report, Reports.offer, Reports.consent

    def withdrawn(self, summary="두 항목입니다.", evidence=("표",), outcome="completed", **more):
        t = self.plan(Reports.JUDGED, report=False, hold=True)
        self.c.done("elm", t, 1, outcome, summary, list(evidence))
        self.now += 1
        self.c.withdraw_request("elm", t, "한 번 더 봄", 2, "확인", self.at(3))
        return t

    def said(self):
        return [(m["from"], m["text"]) for m in self.c.show("H-1")["messages"]]

    def news(self):
        return [n["id"] for n in Hooks(self.s, "https://x.example")._news("elm") if n["reason"] == "message"]

    def words(self, text, task=""):
        self.c.say("H-1", text, task)
        return self.c.read("H-1")["waiting"][-1]["id"]

    def test_no_words_give_it(self):
        t = self.withdrawn()
        m = self.words("검수 없이 보고해도 돼, 내가 동의해", t)
        self.c.reply("elm", "H-1", [m], "네.", "answered", task=t)
        self.c.contact("elm", "question", "보고 방식", "검수 없이 보고해도 돼요?", t, asks="answer")
        self.refused("미답|허용", self.report, t, 3)
        self.s.record_answer("elm", "C-1", "응, 검수 없이 보고해")  # quoted by an assistant
        self.refused("허용 없이는.*record_answer", self.report, t, 3)
        self.assertIsNone(self.offer(t)["granted"])
        self.consent(t)
        self.report(t, 3)
        self.assertEqual(self.s.get(t)["result"], "completed")

    def test_a_question_is_not_consent_and_is_found_where_the_user_looks(self):
        t = self.withdrawn()
        out = self.c.ask_report("elm", t, 3, "이 결과 그대로 검수 없이 알려도 될까요?")
        self.assertTrue(out["requested"])
        state = self.c.state()
        self.assertEqual([(x["task"]["id"], x["task"]["holder"], x["task"]["view"]) for x in state["consents"]], [(t, "elm", "doing")])  # no new state of the task
        self.assertEqual(next(c["turns"] for c in state["chats"] if c["id"] == "H-1"), 1)
        self.assertEqual(self.said()[-1], ("elm", "이 결과 그대로 검수 없이 알려도 될까요?"))
        self.assertEqual(self.offer(t)["asked"]["text"], "이 결과 그대로 검수 없이 알려도 될까요?")
        self.assertIsNone(self.offer(t)["granted"])
        self.refused("허용 없이는", self.report, t, 3)
        before = self.rows()
        self.assertTrue(self.c.ask_report("elm", t, 3, "다시 물어요")["already_requested"])
        self.refused("lark|차례", self.c.ask_report, "lark", t, 3, "제가 물어요")
        self.refused("차례가 바뀌었", self.c.ask_report, "elm", t, 2, "옛 차례")
        self.assertEqual(before, self.rows())
        v = self.offer(t)
        self.refused("바뀌어", self.c.act, t, 3, "decline_report", basis="0" * 32)
        self.c.act(t, 3, "decline_report", basis=v["basis"])
        self.assertEqual(self.c.state()["consents"], [])
        self.assertEqual(self.said()[-1], ("user", "‘설계 검토’ 결과는 검수 없이 보고하지 말고 검수로 줘."))
        self.assertEqual(len(self.news()), 1)
        before = self.rows()
        self.c.act(t, 3, "decline_report", basis=v["basis"])
        self.assertEqual(before, self.rows())
        self.refused("검수로 받겠다고", self.c.ask_report, "elm", t, 3, "한 번만 더")

    def test_what_the_screen_showed_has_to_hold(self):
        t, other = self.withdrawn(), self.take("다른 일")["id"]
        v = self.offer(t)
        before = self.rows()
        self.refused("바뀌어", self.consent, t, basis="0" * 32)
        self.refused("바뀌어", self.consent, t, turn=2)
        self.refused("골라", self.consent, t, "any")
        self.refused("골라", self.consent, t, "")
        self.refused("골라", self.consent, t, seen=None)
        self.assertEqual(before, self.rows())
        for text, task in (("잠깐", ""), ("이 작업 말인데", t)):
            with self.subTest(task=task):
                self.words(text, task)
                self.refused("남긴 말", self.consent, t, seen=v["seen"])
                v = self.offer(t)
        self.c.reply("elm", "H-1", [m["id"] for m in self.c.read("H-1")["waiting"]], "잠깐, 하나 더 볼 게 있어요.", "answered", nothing_left=True)
        self.refused("비서가 한 말", self.consent, t, seen=v["seen"])
        v = self.offer(t)
        self.words("다른 일 얘기", other)  # named by the user as another task's
        self.consent(t, seen=v["seen"])
        self.assertEqual(self.offer(t)["granted"]["scope"], "same")

    def test_only_a_task_the_user_named_sets_words_apart(self):
        t, other = self.withdrawn(), self.take("다른 일")["id"]
        self.consent(t)
        self.words("다른 일 얘기", other)
        self.assertEqual(self.offer(t)["granted"]["scope"], "same")
        m = self.words("잠깐 멈춰")  # names no task, and the assistant files it as new work of its own
        new = self.c.reply("elm", "H-1", [m], "네.", "taking", "멈춤", "끝", self.at(2))["task"]["id"]
        self.assertEqual(next(x for x in self.c.show("H-1")["messages"] if x["id"] == m)["task"], new)
        self.assertIsNone(self.offer(t)["granted"])
        self.refused("사용자 메시지", self.report, t, 3)

    def test_what_changes_the_situation_ends_it(self):
        def decision(t):
            self.c.propose("elm", t, "색", ["가", "나"], "가", "이유")
            self.c.withdraw("elm", "D-1", "불필요")

        def question(t):
            self.c.contact("elm", "question", "시각", "언제?", t)

        def below(t):
            self.s.create_task("elm", "하위", "g", "d", "lark", parent=t)

        for change in (decision, question, below):
            with self.subTest(change.__name__):
                t = self.withdrawn()
                self.consent(t)
                change(t)
                self.assertIsNone((self.offer(t) or {}).get("granted"))
                with self.assertRaises(Refused):
                    self.report(t, 3)
        t = self.withdrawn()
        self.consent(t)
        self.c.done("elm", t, 3, "completed", "새 결과", ["새 근거"])  # handed in for review again
        self.assertIsNone(self.offer(t))
        t = self.withdrawn()
        self.consent(t)
        self.s.reassign("elm", t, "lark", "넘김", "요약")
        self.assertIsNone(self.offer(t))
        self.s.ack("lark", t, 4, self.at(2))
        self.refused("허용 없이는", self.report, t, 4, me="lark")

    def test_nothing_to_agree_to(self):
        cases = {"failed": dict(outcome="not_completed"), "no evidence": dict(evidence=())}
        for name, how in cases.items():
            with self.subTest(name):
                t = self.withdrawn(**how)
                self.assertIsNone(self.offer(t))
                self.refused("물을 수 있는", self.c.ask_report, "elm", t, 3, "될까요?")
                self.refused("바뀌어", self.c.act, t, 3, "consent_report", scope="same", basis="0" * 32, seen=1)
        t = self.plan()  # never handed in for review: it needs no consent, and has none
        self.assertIsNone(self.offer(t))

    def test_the_two_scopes(self):
        t = self.withdrawn(evidence=("표", "시험"))
        self.consent(t, "evidence")
        for summary, evidence in (("두 항목입니다!", ("표", "시험")), ("두 항목입니다.", ("시험", "표")), ("두 항목입니다.", ("표",)), ("두 항목입니다.", ("표", "바꾼 시험")),
                                  ("두 항목입니다.", ("새 근거", "표", "시험"))):
            with self.subTest(summary=summary, evidence=evidence):
                self.refused("다릅니다", self.report, t, 3, summary, evidence)
        self.report(t, 3, evidence=("표", "시험", "다시 센 결과"))
        t = self.withdrawn()
        self.consent(t, "same")
        self.refused("다릅니다", self.report, t, 3, evidence=("표", "덧붙임"))
        self.report(t, 3)

    def test_one_tap_one_word(self):
        t = self.withdrawn()
        v = self.offer(t)
        press = lambda: self.c.act(t, 3, "consent_report", scope="same", basis=v["basis"], seen=v["seen"])
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: press(), range(2)))
        press()
        told = lambda: [x for x in self.said() if x[0] == "user" and "보고" in x[1]]
        self.assertEqual((len(told()), len(self.news()), sum(e["action"] == "보고 동의" for e in self.s.get(t)["history"])), (1, 1, 1))
        self.assertTrue(self.c.show("H-1")["messages"][-1]["auto"])
        grant = self.offer(t)["granted"]["id"]
        self.refused("바뀌었", self.c.act, t, 3, "cancel_report", consent=grant + 1)
        self.refused("다시 확인", self.c.act, t, 3, "cancel_report")
        self.c.act(t, 3, "cancel_report", consent=grant)
        self.c.act(t, 3, "cancel_report", consent=grant)
        self.assertEqual((len(told()), len(self.news()), self.offer(t)["granted"]), (2, 1, None))  # only the latest waits
        self.refused("취소하거나 거절", self.report, t, 3)
        self.consent(t)
        self.assertEqual((len(self.news()), len(self.c.read("H-1")["waiting"])), (1, 1))
        grant = self.offer(t)["granted"]["id"]
        self.report(t, 3)  # the report answers it
        self.assertEqual((self.news(), self.c.read("H-1")["waiting"]), ([], []))
        self.refused("끝난", self.c.act, t, 3, "cancel_report", consent=grant)

    def old_grant(self, t, **data):
        """What an earlier version wrote for its buttons."""
        def work(db, now):
            self.s._log(db, now, "user", t, "보고 허용", 3, seen=db.execute("SELECT MAX(id) FROM messages").fetchone()[0], **data)
        self.s._run(work)

    def test_a_broad_one_given_before_stays_until_taken_back_and_is_given_no_more(self):
        t = self.withdrawn()
        for action in ("allow_followup", "allow_report"):
            self.refused("새로고침", self.c.act, t, 3, action)
        self.old_grant(t, follow=True)
        self.assertEqual((self.offer(t)["granted"]["scope"], self.c.about(t)["report_any_result"]), ("any", True))
        self.c.act(t, 3, "cancel_report", consent=self.offer(t)["granted"]["id"])
        self.assertIsNone(self.offer(t)["granted"])
        self.assertEqual([e["action"] for e in self.s.get(t)["history"] if e["action"].startswith("보고")], ["보고 허용", "보고 동의 취소"])
        self.refused("취소", self.report, t, 3, "다른 결과입니다.")
        # An earlier version knows nothing of the cancel: the words written with it end the old grant there too.
        old = self.s.get(t)["history"][-2]
        with closing(self.s._connect()) as db:
            seen = json.loads(db.execute("SELECT data FROM events WHERE ref=? AND action='보고 허용'", (t,)).fetchone()[0])["seen"]
            self.assertTrue(db.execute("SELECT 1 FROM messages WHERE sender='user' AND (task=? OR (chat=1 AND task IS NULL)) AND id>?", (int(t[2:]), seen)).fetchone())
        other = self.withdrawn()
        self.old_grant(other, follow=True)
        self.report(other, 3, "이어서 고친 결과입니다.", ("새 표",))  # a broad one still in force is honoured
