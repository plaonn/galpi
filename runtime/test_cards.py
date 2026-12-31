"""Cards are used once: what ends them, what that leaves alone, and that nothing that ended without the user's own answer permits anything. Synthetic only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import threading
import unittest

from store import Refused, USER
from test_chat import ChatCase

FACTS = ("state", "holder", "worker", "turn", "requester", "result", "goal", "done_when", "summary")
GONE = "끝났습니다"


class CardCase(ChatCase):
    def setUp(self):
        super().setUp()
        self.h = self.home["elm"]

    def work(self, title="배포", chat=None, ask=None, report=False, hold=False):
        self.c.say(chat or self.h, ask or title, cards=[])
        m = self.c.read(chat or self.h, me="elm")["waiting"][-1]["id"]
        t = self.c.reply("elm", chat or self.h, [m], "네", "taking", title, "끝", self.at(200), report_only=report)["task"]["id"]
        if hold:
            self.classify(t, "hold")
        self.now += 60
        return t

    def handed(self, title="보고서", outcome="completed", **more):
        t = self.work(title, **more)
        self.c.done("elm", t, 1, outcome, "결과", ["근거"])
        self.now += 60
        return t

    def cards(self, chat=None):
        return {c["kind"]: c["id"] for c in self.c.show(chat or self.h)["cards"]}

    def words(self, text="그건 왜?", chat=None, **more):
        out = self.c.say(chat or self.h, text, **more)
        m = self.c.show(chat or self.h)["messages"][-1]["id"]
        self.now += 60
        return m, out.get("ended", [])

    def answer(self, *ids, chat=None, **more):
        self.c.read(chat or self.h, me="elm")
        return self.c.reply("elm", chat or self.h, list(ids), "네.", "answered", **more)

    def facts(self, t):
        v = self.s.get(t)
        return {k: v.get(k) for k in FACTS}

    def clear(self):
        """What the buttons and the user said is answered."""
        waiting = [m["id"] for m in self.c.read(self.h, me="elm")["waiting"]]
        if waiting:
            self.c.reply("elm", self.h, waiting, "네.", "answered")
        self.now += 60

    def tell(self, t, turn=1, evidence=("새 시험 기록",), summary="바꾸고 시험까지 마쳤습니다."):
        terms = self.c.about(t)["review_terms"]
        if terms["state"] == "default_report":
            self.classify(t)
        exact = terms["scope"] == "result" or self.c.task(t).get("report_consent")
        return self.c.done("elm", t, turn, "completed", summary, list(evidence), report_only=True,
                           contract=None if exact and not self.c.task(t).get("contract") else self.late(t))

    def look(self, get):
        return self.s._look(lambda db, now: get(db))

    def events(self, ref, *actions):
        with closing(self.s._connect()) as db:
            return [r[0] for r in db.execute("SELECT action FROM events WHERE ref=? ORDER BY id", (ref,)) if not actions or r[0] in actions]


class Ending(CardCase):
    """New words of the user end the card, and only that."""

    def all_five(self):
        """One card of each kind, each in a branch of its own."""
        out = {}
        for kind in ("choice", "permission", "question", "review", "failure", "consent"):
            chat = self.c.open("elm", kind)["id"]
            t = (self.handed(kind, "not_completed" if kind == "failure" else "completed", chat=chat) if kind in ("review", "failure") else
                 self.handed(kind, chat=chat, ask="설계 비교해 줘. 내가 검수할게", hold=True) if kind == "consent" else self.work(kind, chat))
            if kind in ("choice", "permission"):
                self.c.propose("elm", t, "색", ["가", "나"], "", "이유", kind)
            elif kind == "question":
                self.c.contact("elm", "question", "시각", "언제?", t)
            elif kind == "consent":
                self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
                self.c.ask_report("elm", t, 3, "검수 없이 알려도 될까요?")
            self.now += 60
            out[kind] = chat, t, next(iter(self.cards(chat).values()))
        return out

    def press(self, kind, t, card):
        """What a page that still shows the old card sends."""
        turn = self.c.task(t)["turn"]
        if kind in ("choice", "permission"):
            return [lambda: self.c.decide(card, "가"), lambda: self.c.decide(card, "가", 1 << 40, [i for i in range(1, 99)]), lambda: self.c.ask(card, "?")]
        if kind == "question":
            return [lambda: self.c.answer(card, "셋"), lambda: self.c.ask(card, "?"), lambda: self.s.record_answer("elm", card, "셋"), lambda: self.s.record_answer("elm", card, not_delivered=True)]
        if kind in ("review", "failure"):
            return [lambda c=c, a=a: self.c.act(t, turn, a, "고쳐", despite=[i for i in range(1, 99)], card=c) for c in (card, "") for a in ("accept", "return")]
        return [lambda: self.c.act(t, turn, "decline_report", basis=self.basis[t], card=card),
                lambda: self.c.act(t, turn, "consent_report", scope="same", basis=self.basis[t], seen=1 << 40, card=card)]

    def test_each_kind_ends_without_an_answer_and_a_late_click_is_refused(self):
        found = self.all_five()
        self.basis = {t: (self.c.task(t).get("report_consent") or {}).get("basis") for _, t, _ in found.values()}
        gone = set()
        for kind, (chat, t, card) in found.items():
            with self.subTest(kind):
                facts, others = self.facts(t), {k: self.cards(c) for k, (c, _, _) in found.items() if k != kind}
                m, ended = self.words(chat=chat, cards=[card], task=t if kind in ("review", "failure") else "")
                self.assertEqual((ended, self.cards(chat), self.facts(t)), ([card], {}, facts))
                before = self.rows()
                for late in self.press(kind, t, card):
                    with self.assertRaises(Refused):
                        late()
                self.assertEqual(self.rows(), before)
                self.answer(m, chat=chat)  # answering it opens nothing again
                self.assertEqual((self.cards(chat), self.facts(t)), ({}, facts))
                for late in self.press(kind, t, card):
                    with self.assertRaises(Refused):
                        late()
                self.assertEqual({k: self.cards(c) for k, (c, _, _) in found.items() if k in others and k not in gone}, {k: v for k, v in others.items() if k not in gone})
                gone.add(kind)
                history = self.s.get(t)["history"]
                self.assertFalse([e for e in history if e["actor"] == USER and e["action"] not in ("요청",)], history)  # nothing in the user's name

    def test_how_it_ended_is_written_where_each_card_is(self):
        t = self.work()
        self.c.propose("elm", t, "색", ["가", "나"], "", "이유")
        self.c.contact("elm", "question", "시각", "언제?", t)
        self.now += 60
        m, ended = self.words()
        self.assertEqual(ended, ["D-1", "C-1"])
        d = self.c.task(t)["decisions"][0]
        self.assertEqual((d["status"], d["choice"]), ("expired", None))
        self.assertEqual(self.c.show(self.h)["withdrawn_questions"][0]["status"], "expired")
        with closing(self.s._connect()) as db:
            rows = [(r["ref"], r["actor"]) for r in db.execute("SELECT * FROM events WHERE action='응답 만료' AND json_extract(data,'$.message')=?", (m,))]
        self.assertEqual(rows, [("D-1", "system"), ("C-1", "system")])
        self.assertEqual(self.c.task(t)["unresolved"], [{"id": "D-1", "title": "색", "kind": "unknown", "status": "expired"}, {"id": "C-1", "title": "시각", "kind": "unknown", "status": "expired"}])

    def test_which_cards_a_page_that_names_none_ends(self):
        a, b = self.work("하나"), self.work("둘")
        self.c.propose("elm", a, "색", ["가", "나"], "", "이유")
        self.c.contact("elm", "question", "시각", "언제?", a)
        self.now += 60
        self.assertEqual(self.words()[1], ["D-1", "C-1"])  # all of one task
        self.c.propose("elm", b, "맛", ["가", "나"], "", "이유")
        self.now += 60
        self.assertEqual(self.words()[1], [])  # the first one is still being talked about
        self.c.contact("elm", "question", "장소", "어디?", chat=self.h)
        self.now += 60
        self.assertEqual(self.words()[1], [])  # mixed
        asked = next(m["id"] for m in self.c.show(self.h)["messages"] if m.get("contact") == "C-2")
        self.assertEqual(self.words(reply_to=asked)[1], ["C-2"])  # an answer to that very question, typed below
        self.assertEqual(self.words(task=b)[1], ["D-2"])

    def test_same_second_explicit_keep_and_legacy_implicit_end(self):
        t = self.work()
        self.c.propose("elm", t, "색", ["가", "나"], "", "이유")
        self.assertEqual(self.c.say(self.h, "음", cards=[]).get("ended"), None)
        self.assertEqual(self.c.say(self.h, "음")["ended"], ["D-1"])

    def test_only_what_was_named_and_only_here(self):
        a, b = self.work("하나"), self.work("둘")
        there = self.c.open("elm", "딴 데")["id"]
        c = self.work("셋", there)
        for t in (a, b, c):
            self.c.propose("elm", t, "색", ["가", "나"], "", "이유")
        self.now += 60
        self.assertEqual(self.words(cards=["D-1", "D-3", "D-99", "x"])[1], ["D-1"])
        self.assertEqual([self.c.task(t)["to_decide"] for t in (a, b, c)], [0, 1, 1])
        self.c.decide("D-2", "가", 1 << 40)  # not even asked about: those words were about another card
        self.assertEqual(self.words(cards=[])[1], [])
        for bad in ("D-1", [1], {}, ["x"] * 201):
            self.refused("번호", self.c.say, self.h, "음", cards=bad)

    def test_general_words_name_shown_cards_across_works_without_granting_permission(self):
        a, b, late = self.work("하나"), self.work("둘"), self.work("새 요청")
        first = self.c.propose("elm", a, "색", ["가", "나"], "", "이유", "permission", effects=["grant", "deny"])["decision"]["id"]
        second = self.c.propose("elm", b, "맛", ["가", "나"], "", "이유")["decision"]["id"]
        named = [first, second]
        newest = self.c.propose("elm", late, "장소", ["가", "나"], "", "이유")["decision"]["id"]
        before = {t: self.facts(t) for t in (a, b, late)}
        self.assertEqual(self.words(cards=named)[1], named)
        self.assertEqual({t: self.facts(t) for t in (a, b, late)}, before)
        self.assertEqual(self.cards(), {"decision": newest})
        self.assertEqual(self.c.task(a)["decisions"][0]["choice"], None)
        self.assertEqual(self.c.task(b)["decisions"][0]["choice"], None)
        self.assertEqual(self.c.task(a)["unresolved"][0]["kind"], "permission")
        with self.assertRaises(Refused):
            self.c.decide(first, "가")

    def test_a_card_that_came_up_meanwhile_is_left_alone(self):
        t = self.handed()
        named = list(self.cards().values())
        self.c.propose("elm", t, "색", ["가", "나"], "", "이유")
        self.assertEqual(self.words(cards=named, task=t)[1], named)
        self.assertEqual(self.cards(), {"decision": "D-1"})
        self.c.decide("D-1", "가")

    def test_kept_on_purpose_it_still_counts(self):
        t = self.handed()
        m, ended = self.words("다른 얘긴데", cards=[])
        self.assertEqual((ended, "review_talk" in self.c.task(t)), ([], False))
        self.c.act(t, 2, "accept", despite=[], card=self.cards()["review"])
        self.assertEqual(self.s.get(t)["result"], "accepted")

    def test_words_among_several_stay_unsure_and_those_kept_on_purpose_do_not(self):
        a, b = self.work("가"), self.work("나")
        one, two = (self.c.propose("elm", t, "색", ["빨강", "파랑"], "", "r")["decision"]["id"] for t in (a, b))
        self.now += 60
        seen = lambda t: self.c.task(t)["decisions"][0]
        self.assertEqual(self.words("ㅇㅋ", cards=[])[1], [])
        self.assertTrue(seen(a).get("unsure") and seen(b).get("unsure"))  # nothing ended, and choosing asks about these words first
        self.clear()
        self.c.decide(two, "파랑")
        self.clear()
        self.assertEqual(self.words("다른 이야기인데", cards=[])[1], [])
        self.assertEqual((seen(a)["status"], seen(a).get("unsure")), ("open", None))

    def test_what_ends_none(self):
        t = self.work()
        self.c.propose("elm", t, "색", ["가", "나"], "", "이유")
        self.c.contact("elm", "question", "시각", "언제?", t)
        self.now += 60
        self.c.ask("D-1", "가는 뭐야?")  # the card's own way of asking
        self.now += 60
        self.assertEqual(self.c.task(t)["decisions"][0]["status"], "asking")
        self.c.answer("C-1", "세 시")
        self.now += 60
        other = self.work("딴 일")
        self.c.propose("elm", other, "맛", ["가", "나"], "", "이유")
        self.now += 60
        self.c.decide("D-2", "나")
        start = self.c.start("elm", "곁가지", self.c.show(self.h)["messages"][0]["id"])["id"]
        self.words(chat=start)
        self.assertEqual(self.c.task(t)["decisions"][0]["status"], "asking")
        self.answer(self.c.read(self.h)["waiting"][0]["id"])
        self.c.decide("D-1", "가", 1 << 40, [m["id"] for m in self.c.read(self.h)["waiting"]])

    def test_where_the_work_was_asked_for_ends_nothing_where_it_is(self):
        """Work put into a branch: its cards are there, and only words there are said to them."""
        m = self.say("표 만들어 줘")[1]
        branch = self.c.start("elm", "여기서 하자", m)["id"]
        t = self.c.register("elm", [m], "표", "표", "끝", "elm", next_check=self.at(200), destination=branch)["task"]["id"]
        self.c.propose("elm", t, "색", ["가", "나"], "", "이유")
        self.now += 60
        self.assertEqual(self.words()[1], [])
        self.assertEqual(self.cards(branch), {"decision": "D-1"})
        self.assertEqual(self.words(chat=branch)[1], ["D-1"])


class AtOnce(CardCase):
    def race(self, *calls):
        gate, out = threading.Barrier(len(calls)), [None] * len(calls)

        def go(i, call):
            gate.wait()
            try:
                out[i] = call() or True
            except Refused:
                out[i] = False
        threads = [threading.Thread(target=go, args=x) for x in enumerate(calls)]
        [x.start() for x in threads], [x.join() for x in threads]
        return out

    def test_words_and_a_click_at_once_one_of_them_wins(self):
        for i in range(8):
            t = self.work(f"일 {i}")
            d = self.c.propose("elm", t, "색", ["가", "나"], "", "이유")["decision"]["id"]
            q = self.c.contact("elm", "question", f"시각 {i}", "언제?", t)["contact"]
            self.now += 60
            _, chose, told = self.race(lambda: self.c.say(self.h, "잠깐", cards=[d, q]), lambda: self.c.decide(d, "가"), lambda: self.c.answer(q, "셋"))
            v = self.c.task(t)["decisions"][0]
            self.assertEqual((v["status"], v["choice"]), ("made", "가") if chose else ("expired", None))
            c = self.look(lambda db: self.s._contact(db, self.s._row(db, "contacts", q, "C")))
            self.assertEqual((c["status"], c["answer"]), ("answered", "셋") if told else ("expired", None))
            self.c.act(t, 1, "stop")
            self.now += 60

    def test_two_tabs(self):
        t = self.handed()
        old = self.cards()["review"]
        self.assertEqual(sorted(map(bool, self.race(lambda: self.c.act(t, 2, "accept", card=old, despite=[]), lambda: self.c.act(t, 2, "return", "고쳐", card=old)))), [False, True])
        t = self.handed("둘째")
        old = self.cards()["review"]
        self.words(cards=[old], task=t)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: self.c.act(t, 2, "review_again"), range(2)))
        self.assertEqual(self.events(t, "검수 다시 요청"), ["검수 다시 요청"])  # asked for on two screens: one card
        new = self.cards()["review"]
        self.assertNotEqual(new, old)
        self.refused(GONE, self.c.act, t, 2, "accept", card=old, despite=[])
        self.c.act(t, 2, "accept", card=new, despite=[])

    def test_the_assistant_asks_anew_while_the_user_goes_on(self):
        t = self.work()
        d = self.c.propose("elm", t, "색", ["가", "나"], "", "이유", "choice")["decision"]["id"]
        self.now += 60
        self.words()
        self.c.read(self.h, me="elm")
        self.words("아니 그게 아니라")  # said after it was read
        for again in (lambda: self.c.withdraw("elm", d, "다시", options=["가", "나"]), lambda: self.c.propose("elm", t, "색", ["가", "나"], "", "이유")):
            self.refused("read_chat으로 읽고", again)
        self.c.read(self.h, me="elm")
        self.c.withdraw("elm", d, "다시", options=["가", "나"])


class Anew(CardCase):
    """A new card, never the old one again, and it says what it came after."""

    def test_a_decision(self):
        t = self.work()
        for how in ("withdraw", "propose"):
            d = self.c.propose("elm", t, f"색 {how}", ["가", "나"], "", "이유", "permission")["decision"]["id"]
            self.now += 60
            m = self.words()[0]
            self.answer(m)
            new = (self.c.withdraw("elm", d, "아직 필요함", options=["가", "나"])["new"] if how == "withdraw" else
                   self.c.propose("elm", t, f"색 {how}", ["가", "나"], "", "이유", "choice")["decision"])  # the very same options are fine
            self.assertNotEqual(new["id"], d)
            self.assertEqual((new["replaces"], new["came_after"]["replaces"], new["came_after"]["message"]), (d, d, m))
            self.assertTrue(new["came_after"]["why"])
            self.assertEqual(self.look(lambda db: self.c._kind(db, new["id"])), "permission")  # and it cannot be called less than it was
            old = next(x for x in self.c.task(t)["decisions"] if x["id"] == d)
            self.assertEqual((old["status"], old["replaced_by"]), ("replaced", new["id"]))
            self.refused("새 카드", self.c.decide, d, "가", 1 << 40)
            self.refused("이미", self.c.withdraw, "elm", d, "또", options=["다", "라"])
            self.c.decide(new["id"], "가", 1 << 40)
        self.clear()
        self.tell(t)

    def test_a_question(self):
        t = self.work()
        first = self.c.contact("elm", "question", "시각", "언제?", t, asks="answer")["contact"]
        self.now += 60
        m = self.words()[0]
        self.answer(m)
        second = self.c.contact("elm", "question", "시각", "언제?", t)
        self.assertTrue(second["proceed"])  # that it was asked before is no reason to hold it back
        self.refused("같은 ref", self.c.contact, "elm", "question", "딴 말", "언제?", replaces=first)
        self.refused("이미 답했거나", self.c.contact, "elm", "question", "딴 말", "언제?", t, replaces=first)
        self.assertEqual(self.look(lambda db: self.c._came_after(db, "C-2"))["came_after"]["message"], m)
        self.refused(GONE, self.c.answer, first, "셋")
        self.c.answer("C-2", "셋")
        self.clear()
        self.tell(t)

    def test_a_review(self):
        t = self.handed()
        old = self.cards()["review"]
        m = self.words(task=t)[0]
        self.answer(m, task="")
        self.c.reply("elm", self.h, [], "이제 봐 주세요.", "answered", task=t, review_action="request", review_turn=2)
        new = self.cards()["review"]
        shown = [r for r in self.c.show(self.h)["results"]]
        self.assertEqual([(r["verdict"], r.get("expired"), r["live"], r.get("card")) for r in shown], [("withdrawn", True, False, None), (None, None, True, new)])
        self.assertEqual((shown[1]["came_after"]["replaces"], shown[1]["came_after"]["message"], shown[0]["ended_by"]), (old, m, m))
        self.c.act(t, 2, "return", "더", card=new)
        self.assertEqual([(r["verdict"], r.get("expired")) for r in self.c.show(self.h)["results"]], [("withdrawn", True), ("returned", None)])

    def test_taken_back_by_the_assistant_after_it_ended(self):
        """`withdrawn` alone is the assistant's; one that ended says so beside it, and never where the assistant took the result back."""
        t = self.handed(ask="비교해 줘. 내가 검수할게", hold=True)
        self.answer(self.words(task=t)[0], task="")
        last = lambda: self.c.show(self.h)["results"][-1]
        self.assertEqual((last()["verdict"], last()["expired"], self.c.task(t).get("report_consent")), ("withdrawn", True, None))  # nothing to agree to
        self.c.withdraw_request("elm", t, "한 곳 더 확인", 2, "확인", self.at(200))
        self.assertEqual((last()["verdict"], last()["expired"], last()["why"]), ("withdrawn", False, "한 곳 더 확인"))

    def test_the_words_are_found_where_they_were_said(self):
        there = self.c.open("elm", "옮길 곳")["id"]
        t = self.work("여행")
        d = self.c.propose("elm", t, "어디로?", ["가", "나"], "", "r", kind="choice")["decision"]["id"]
        self.now += 60
        m = self.words(cards=[d])[0]
        self.answer(m)
        self.c.shift(t, there, self.h, 1, self.c.task(t)["chat_move"])
        new = self.c.withdraw("elm", d, "아직 필요", options=["가", "나"])["new"]["id"]
        came = next(x for x in self.c.show(there)["decisions"] if x["id"] == new)["came_after"]
        self.assertEqual((came["replaces"], came["message"], came["chat"]), (d, m, self.h))

    def test_a_question_about_reporting(self):
        t = self.handed(ask="비교해 줘. 내가 검수할게", hold=True)
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
        self.c.ask_report("elm", t, 3, "알려도 될까요?")
        self.now += 60
        old = self.cards()["consent"]
        m = self.words()[0]
        self.assertEqual((self.c.state()["consents"], self.c.task(t)["report_consent"]["asked"], self.c.task(t)["report_consent"]["granted"]), ([], None, None))
        self.assertEqual(self.c.task(t)["report_consent"]["asked_over"], {"message": m, "chat": self.h})  # told, and nothing to press
        self.refused("허용 없이는", self.tell, t, 3)
        self.refused("read_chat", self.c.ask_report, "elm", t, 3, "다시 여쭤요")
        self.answer(m)
        self.assertTrue(self.c.ask_report("elm", t, 3, "다시 여쭤요")["requested"])
        asked = self.c.task(t)["report_consent"]["asked"]
        self.assertEqual((asked["came_after"]["replaces"], asked["came_after"]["message"]), (old, m))
        self.assertNotIn("asked_over", self.c.task(t)["report_consent"])
        v = self.c.task(t)["report_consent"]
        self.refused(GONE, self.c.act, t, 3, "consent_report", scope="same", basis=v["basis"], seen=v["seen"], card=old)
        self.c.act(t, 3, "consent_report", scope="same", basis=v["basis"], seen=v["seen"], card=asked["card"])
        self.c.done("elm", t, 3, "completed", "결과", ["근거"], report_only=True)
        self.assertEqual(self.s.get(t)["result"], "completed")


class Permission(CardCase):
    """Nothing but the user's own answer on a card counts, and what never got one is not passed over."""

    def test_no_way_around_a_permission(self):
        ends = {
            "expired": lambda t, d, q: self.words(cards=[d, q]),
            "withdrawn": lambda t, d, q: (self.c.withdraw("elm", d, "됨"), self.c.withdraw_request("elm", q, "됨")),
            "relayed or not delivered": lambda t, d, q: (self.c.withdraw("elm", d, "됨"), self.s.record_answer("elm", q, not_delivered=True)),
        }
        for kind in (None, "permission"):
            for name, end in ends.items():
                with self.subTest(name, kind=kind):
                    t = self.work(f"{name} {kind}")
                    d = self.c.propose("elm", t, "배포할까요?", ["예", "아니요"], "", "이유", kind)["decision"]["id"]
                    q = self.c.contact("elm", "question", f"배포 {t}", "해도 돼요?", t, asks=kind)["contact"]
                    self.now += 60
                    end(t, d, q)
                    self.clear()
                    self.words("응 배포해, 승인", task=t, cards=[])  # free words are none either
                    self.answer(self.c.read(self.h)["waiting"][-1]["id"])
                    self.refused("답하지 않은 요청.*" + d, self.tell, t)
                    self.refused(q, self.tell, t)
                    self.assertEqual({x["id"] for x in self.c.task(t)["unresolved"]}, {d, q})
                    self.c.withdraw("elm", d, "안 하기로", no_action=True)
                    self.refused(q, self.tell, t)
                    out = self.c.withdraw_request("elm", q, "안 하기로", no_action=True)
                    self.assertNotIn("unresolved", out)
                    self.assertEqual(self.events(d, "실행 안 함") + self.events(q, "실행 안 함"), ["실행 안 함"] * 2)
                    self.tell(t)
                    self.assertEqual(self.c.task(t)["decisions"][0]["choice"], None)

    def test_a_relayed_word_is_no_permission(self):
        t = self.work()
        self.c.contact("elm", "question", "배포", "해도 돼요?", t, asks="permission")
        self.refused("직접", self.s.record_answer, "lark", "C-1", "된대")
        self.refused("버튼", self.c.answer, "C-1", "응")  # nor do the user's own words
        self.c.answer("C-1", effect="grant")
        self.clear()
        self.tell(t)
        t = self.work("둘")
        self.c.contact("elm", "question", "공개", "해도 돼요?", t)  # nobody said what kind it is
        self.s.record_answer("lark", "C-2", "된대")
        self.refused("C-2", self.tell, t)
        self.c.answer("C-2", "응")  # the user's own word, later
        self.clear()
        self.tell(t)
        t = self.work("셋")
        self.c.contact("elm", "question", "치수", "몇 cm?", t, asks="answer")
        self.s.record_answer("lark", "C-3", "30")
        self.tell(t)

    def test_what_it_was_cannot_be_talked_down(self):
        t = self.work()
        d = self.c.propose("elm", t, "배포할까요?", ["예", "아니요"], "", "이유", "permission")["decision"]["id"]
        new = self.c.withdraw("elm", d, "말만 바꿈", "색은?", ["가", "나"], kind="choice")["new"]["id"]
        self.assertIn("unresolved", self.c.withdraw("elm", new, "됐음"))
        self.refused(new, self.tell, t)
        self.c.contact("elm", "question", "공개", "해도 돼요?", t, asks="permission")
        self.c.withdraw_request("elm", "C-1", "됨")
        self.c.contact("elm", "question", "색", "무슨 색?", t, asks="answer", replaces="C-1")
        self.refused("직접", self.s.record_answer, "elm", "C-2", "빨강")

    def test_a_plain_choice_is_simply_taken_back(self):
        t = self.work()
        self.c.propose("elm", t, "색", ["가", "나"], "", "이유", "choice")
        self.assertNotIn("unresolved", self.c.withdraw("elm", "D-1", "정해짐"))
        self.tell(t)

    def test_even_with_the_users_word_that_a_report_will_do(self):
        t = self.handed(ask="비교해 줘. 내가 검수할게", hold=True)
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
        v = self.c.task(t)["report_consent"]
        self.c.act(t, 3, "consent_report", scope="evidence", basis=v["basis"], seen=v["seen"])
        self.c.propose("elm", t, "배포할까요?", ["예", "아니요"], "", "이유")
        self.c.withdraw("elm", "D-1", "됨")
        with self.assertRaises(Refused):
            self.c.done("elm", t, 3, "completed", "결과", ["근거"], report_only=True)
        self.refused("물을 수 있는", self.c.ask_report, "elm", t, 3, "될까요?")

    def test_not_through_work_below_nor_for_another_assistant(self):
        t = self.work()
        below = self.s.create_task("elm", "하위", "목적", "끝", "elm", parent=t, next_check=self.at(200))["task"]["id"]
        self.c.propose("elm", below, "배포할까요?", ["예", "아니요"], "", "이유", "permission")
        self.now += 60
        self.words(cards=["D-1"])
        self.answer(self.c.read(self.h)["waiting"][-1]["id"])
        self.refused("D-1", self.c.done, "elm", below, 1, "completed", "배포함")
        self.c.done("elm", below, 1, "not_completed", "그만둠")
        self.refused("D-1", self.tell, t)

    def test_somebody_elses_card_is_not_mine_to_settle(self):
        t = self.work()
        self.c.propose("elm", t, "배포할까요?", ["예", "아니요"], "", "이유")
        self.c.contact("elm", "question", "공개", "해도 돼요?", t)
        self.now += 60
        self.words(cards=["D-1", "C-1"])
        self.refused("내가 맡은", self.c.withdraw, "lark", "D-1", "됨", no_action=True)
        self.refused("내가 사용자에게", self.c.withdraw_request, "lark", "C-1", "됨", no_action=True)
        self.s.reassign("elm", t, "lark", "넘김", "요약")  # whoever has the work now can, and has to
        self.s.ack("lark", t, 2, self.at(200))
        self.c.withdraw("lark", "D-1", "안 함", no_action=True)
        self.c.withdraw_request("lark", "C-1", "안 함", no_action=True)
        self.assertNotIn("unresolved", self.c.task(t))

    def test_the_user_may_accept_and_that_answers_no_card(self):
        t = self.handed()
        self.c.propose("elm", t, "배포할까요?", ["예", "아니요"], "", "이유", "permission")
        self.now += 60
        self.words(cards=["D-1"])
        self.assertEqual(self.c.task(t)["unresolved"][0]["id"], "D-1")  # shown beside the result
        self.c.act(t, 2, "accept", despite=[], card=self.cards()["review"])
        self.assertEqual((self.s.get(t)["result"], self.c.task(t)["decisions"][0]["choice"]), ("accepted", None))
        self.refused(GONE + "|끝난", self.c.decide, "D-1", "예")


class Objective(CardCase):
    """That a result was shown for review once does not make the user wave it through."""

    def test_shown_taken_back_and_told(self):
        t = self.handed("측정")
        self.c.withdraw_request("elm", t, "판단할 것이 없음", 2, "보고", self.at(200))
        self.assertNotIn("report_consent", self.c.task(t))
        self.assertTrue(self.c.ask_report("elm", t, 3, "알려도 될까요?")["not_needed"])
        self.assertEqual(self.c.state()["consents"], [])
        self.tell(t, 3, ["근거"], "결과")
        v = self.s.get(t)
        self.assertEqual((v["result"], [e["actor"] for e in v["history"] if e["action"] == "끝냄"]), ("completed", ["elm", "elm"]))  # the user accepted nothing

    def test_what_the_user_wants_to_judge_stays_theirs(self):
        for ask in ("내가 검수할게", "마음에 드는지 볼게", "승인 받고 배포해"):
            t = self.handed("일", ask=ask, hold=True)
            self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
            self.refused("허용 없이는", self.tell, t, 3)
        t = self.handed("둘")
        self.words("결과는 내가 직접 볼게", task=t)
        self.classify(t, "hold")
        self.answer(self.c.read(self.h)["waiting"][-1]["id"])
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
        self.refused("허용 없이는", self.tell, t, 3)
        t = self.work("셋", hold=True)
        self.c.done("elm", t, 1, "completed", "결과", ["근거"], ["색이 마음에 드는지"])  # it was theirs to judge as it was asked
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
        self.refused("허용 없이는", self.tell, t, 3)


class SameWork(CardCase):
    """A correction of what is over is more of the same work."""

    def over(self, how="accepted", title="보고서", chat=None):
        t = self.work(title, chat=chat)
        waiting = [m["id"] for m in self.c.read(chat or self.h, me="elm")["waiting"]]
        if waiting:
            self.c.reply("elm", chat or self.h, waiting, "네.", "answered")
        self.now += 60
        if how == "accepted":
            self.c.done("elm", t, 1, "completed", "결과", ["근거"])
            self.c.act(t, 2, "accept")
        elif how == "completed":
            self.tell(t)
        else:
            self.c.act(t, 1, "stop")
        self.now += 60
        return t

    def revise(self, t, *ids, me="elm", chat=None, turn=None, **more):
        opts = dict(task=t, review_action="revise", review_turn=turn or self.c.task(t)["turn"], next_action="고침", next_check=self.at(200))
        return self.c.reply(me, chat or self.h, list(ids), "고칠게요.", "answered", **(opts | more))

    def test_it_goes_on_with_all_that_was(self):
        for how in ("accepted", "completed"):
            with self.subTest(how):
                h = self.c.open("elm", f"이어가기 {how}")["id"]
                t = self.over(how, chat=h)
                before, was = self.s.get(t), self.c.task(t)["turn"]
                m = self.words("표가 하나 빠졌어", chat=h)[0]
                offered = self.c.read(h, me="elm")["can_go_on"]["tasks"]
                self.assertIn({"task": t, "turn": was, "title": "보고서", "result": how}, offered)
                out = self.revise(t, m, chat=h)
                now = self.s.get(t)
                self.assertEqual((out["reopened"], now["state"], now["holder"], now["worker"], now["turn"], now["acked"]), (True, "open", "elm", "elm", was + 1, True))
                self.assertEqual(now["history"][:len(before["history"])], before["history"])  # what was accepted was accepted
                again = next(e for e in now["history"][len(before["history"]):] if e["action"] == "다시 엶")
                self.assertEqual((again["actor"], again["messages"], again["text"]), ("elm", [m], "표가 하나 빠졌어"))  # the assistant did it, on these words
                self.assertEqual(self.c.read(h)["waiting"], [])
                self.refused("새 근거", self.tell, t, now["turn"], ("근거",) if how == "accepted" else ("새 시험 기록",))
                self.tell(t, now["turn"], ("표를 채운 뒤의 시험",))
                self.now += 60

    def test_only_on_the_users_own_new_words_about_it(self):
        t = self.over()
        old = self.c.show(self.h)["messages"][0]["id"]
        cancelled, other = self.over("cancelled", "그만둔 일"), self.over(title="다른 것")
        there = self.c.open("elm", "딴 데")["id"]
        far = self.words(chat=there)[0]
        m = self.words("고쳐 줘", task=t)[0]
        self.refused("번호|처리한", self.revise, t, old)
        self.refused("번호", self.revise, t)
        self.refused("고쳐 달라고", self.revise, other, m)  # named for another
        self.refused("이 대화에서", self.revise, t, far, chat=there)
        self.refused("이 대화에서", self.revise, t, m, turn=1)
        self.refused("취소한", self.revise, cancelled, m)
        self.refused("next_action", self.revise, t, m, next_action="")
        self.refused("대화입니다", self.revise, t, m, me="lark")
        self.assertEqual(self.s.get(t)["state"], "closed")
        self.revise(t, m)
        self.refused("처리한", self.revise, t, m, turn=2)  # the same call twice
        self.assertEqual(self.events(t, "다시 엶"), ["다시 엶"])

    def test_what_was_said_before_it_ended_is_no_reason(self):
        t = self.handed()
        m = self.words("음", cards=[])[0]
        self.c.act(t, 2, "accept", despite=[m])
        self.now += 60
        self.refused("끝난 뒤", self.revise, t, m)

    def test_no_second_task_of_the_same(self):
        t = self.over()
        m = self.words("표를 고쳐 줘", task=t)[0]
        take = lambda: self.c.reply("elm", self.h, [m], "네", "taking", "표 고침", "끝", self.at(200))
        self.refused(f"revise.*{t}", take)
        register = lambda **more: self.c.register("elm", [m], "표 고침", "표", "끝", "elm", next_check=self.at(200), **more)
        self.refused(f"revise.*{t}", register)
        self.assertTrue(register(parent=t)["created"])  # another work on purpose, tied to it
        self.over("cancelled", "그만둔 일")
        m = self.words("다시 해 줘", task="T-3")[0]  # what was stopped is never opened again: new work is right
        self.assertTrue(self.c.reply("elm", self.h, [m], "네", "taking", "새로", "끝", self.at(200))["task"]["id"])

    def test_a_card_of_before_stays_ended(self):
        t = self.work()
        self.c.propose("elm", t, "색", ["가", "나"], "", "이유", "permission")
        self.now += 60
        self.words(cards=["D-1"])
        self.answer(self.c.read(self.h)["waiting"][-1]["id"])
        self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.c.act(t, 2, "accept")
        self.now += 60
        self.revise(t, self.words("고쳐")[0])
        self.refused(GONE + "|끝난", self.c.decide, "D-1", "가")
        self.assertEqual(self.cards(), {})


class ReviewAim(CardCase):
    """A review card ends only by words aimed at its work; synthetic cases of ordinary talk and other work's approvals that used to take the button away."""

    def whole(self, t, card):
        """The same card stands, nothing rests and the task is in the user's turn."""
        v = self.c.task(t)
        self.assertEqual((v["review_card"], "review_talk" in v, v["holder"], v["turn"]), (card, False, USER, 2))
        self.assertIn(t, [x["task"]["id"] for x in self.c.state()["mine"] if x["kind"] == "result"])

    def review(self, title="소개 이미지"):
        t = self.handed(title)
        return t, self.c.task(t)["review_card"]

    def test_ordinary_talk_and_its_answer_leave_the_review(self):
        t, card = self.review()
        for screen in ({"cards": []}, {"cards": [card]}, {}):  # this page, one loaded before the change, one that names none
            m, ended = self.words("오늘 일정 알려 줘", **screen)
            self.assertEqual(ended, [])
            self.whole(t, card)
            self.answer(m)
            self.whole(t, card)
        m = self.words("이건 왜?", cards=[])[0]
        self.answer(m, task=t, review_action="explain", review_turn=2)  # explaining unaimed words changes nothing on screen
        self.whole(t, card)
        m = self.words("숙소도 알아봐 줘", cards=[])[0]
        self.c.read(self.h, me="elm")
        self.c.reply("elm", self.h, [m], "네.", "taking", "숙소", "끝", self.at(200))
        self.whole(t, card)
        self.words("그런데 말이야", cards=[])  # unanswered words are no obstacle either
        self.c.act(t, 2, "accept", card=card, despite=[])
        self.assertEqual(self.s.get(t)["result"], "accepted")

    def test_another_works_approval_question_and_cards_leave_the_review(self):
        t, card = self.review()
        other = self.work("다른 작업")
        d = self.c.propose("elm", other, "게시할까요?", ["예", "아니요"], "", "이유", "permission", effects=["grant", "deny"])["decision"]["id"]
        self.now += 60
        self.whole(t, card)
        self.c.contact("elm", "question", "시각", "몇 시?", other)
        self.now += 60
        self.whole(t, card)
        self.c.answer("C-1", "세 시")
        self.now += 60
        self.c.decide(d, "예")
        self.now += 60
        self.whole(t, card)
        for text, more in ((f"{other} 게시 승인해", {}), (f"{other} 게시 승인해", {"task": other}), (f"{other} 승인해", {"task": t, "cards": [card]})):
            self.assertNotIn(card, self.words(text, **more)[1])
            self.whole(t, card)
        self.c.act(t, 2, "accept", card=card, despite=[])

    def test_several_reviews_are_never_guessed(self):
        a, one = self.review("첫 결과")
        b, two = self.review("둘째 결과")
        for text in ("좋아", "고쳐 줘", f"{a} 하고 {b} 둘 다 봐"):
            self.assertEqual(self.words(text, cards=[one, two])[1], [])
            self.whole(a, one), self.whole(b, two)

    def test_only_an_aimed_word_ends_it(self):
        t, card = self.review()
        other, kept = self.review("다른 결과")
        self.assertEqual(self.words("색을 바꿔 줘", task=t)[1], [card])
        self.whole(other, kept)
        self.refused(GONE, self.c.act, t, 2, "accept", card=card, despite=[])
        said = next(m["id"] for m in self.c.show(self.h)["messages"] if m.get("task") == other and m["from"] != USER)
        self.assertEqual(self.words("여기는 다시", reply_to=said, cards=[kept])[1], [kept])

    def test_kept_on_purpose_stays_kept(self):
        t, card = self.review()
        m = self.words("잠깐만", task=t, cards=[])[0]
        self.whole(t, card)
        self.c.read(self.h, me="elm")
        self.refused("분명", self.c.reply, "elm", self.h, [m], "네", "answered", task=t, review_action="revise", review_turn=2, next_action="고침", next_check=self.at(200))
        self.whole(t, card)

    def test_the_assistant_may_still_act_on_a_plain_objection(self):
        """What the program does not guess, its assistant can still say: one result waiting, or one named by its number."""
        for named in (False, True):
            with self.subTest(named=named):
                t, card = self.review(f"표 {named}")
                if named:
                    second = self.review("또 다른 표")[0]
                m = self.words(f"{t} 숫자가 틀렸어" if named else "숫자가 틀렸어", cards=[])[0]
                self.whole(t, card)
                self.c.read(self.h, me="elm")
                self.c.reply("elm", self.h, [m], "고칠게요.", "answered", task=t, review_action="revise", review_turn=2, next_action="고침", next_check=self.at(200))
                self.assertEqual((self.facts(t)["holder"], self.facts(t)["turn"]), ("elm", 3))
                self.c.done("elm", t, 3, "completed", "결과", ["새 근거"])
                self.c.act(t, 4, "accept")
                self.now += 60
                if named:
                    self.assertEqual(self.facts(second)["holder"], USER)


class StepsWithIt(CardCase):
    def test_a_step_that_waits_for_the_user_is_not_next(self):
        h = self.c.open("elm", "순서")["id"]
        t = self.work("첫째", h)
        out = self.c.change_steps("elm", h, self.c.steps("elm", h)["version"], "계획", [dict(do="add", text="첫째", task=t), dict(do="add", text="둘째")])
        self.c.change_steps("elm", h, out["version"], "첫째에 묶음", [dict(do="own", task=t, step=out["steps"][1]["step"])])
        label = lambda: self.c.read(h, me="elm")["steps"]
        self.c.done("elm", t, 1, "completed", "결과", ["근거"])
        self.assertNotIn("next_step", label())  # a later sequence waits for review
        self.assertEqual(label()["awaits_user"], 1)
        self.assertEqual(self.c.show(h)["steps"]["steps"][0]["awaits"], USER)
        self.c.withdraw_request("elm", t, "보고로", 2, "보고", self.at(200))
        self.assertNotIn("awaits_user", label())
        told = self.tell(t, 3, ["근거"], "결과")
        self.assertEqual((told["steps"]["next_step"]["text"], told["steps"]["done"]), ("둘째", 1))
        self.assertEqual(len(self.c.show(h)["own"]), 1)  # nothing was begun by it
        self.now += 60
        m = self.words("첫째 표를 고쳐 줘", chat=h)[0]
        self.c.read(h, me="elm")
        self.c.reply("elm", h, [m], "고칠게요.", "answered", task=t, review_action="revise", review_turn=3, next_action="고침", next_check=self.at(200))
        self.assertEqual([(s["task"], s["status"]) for s in self.c.show(h)["steps"]["steps"][:1]], [(t, "doing")])  # the same step, the same work


if __name__ == "__main__":
    unittest.main()
