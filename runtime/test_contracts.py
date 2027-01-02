"""Old and v1 clients, one synthetic database. No OAuth, external services or operator files."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import unittest
from unittest.mock import patch

from chat import Chats
from store import Refused
from test_chat import ChatCase
import test_ui

PLAN = dict(v=1, scope="delivery", outside="awaiting_approval", review="report")
ASK = "설계 검토해 줘. 실거래 승인 전 하지 마"
SUMMARY = "설계 검토 완료. 승인 전 별도 연구 미실행"
PROOF = ["검토표 https://example.test/r?q=1"]
NONE = dict(v=1, responsibility="none")


def result(*sources, **changes):
    return dict(v=1, scope="delivery", outside="awaiting_approval", status="completed",
                pending=[], follow_up="none", sources=list(sources)) | changes


class Contract(ChatCase):
    def plan(self, plan=PLAN, chat="H-1"):
        h, m = self.say(ASK, chat=chat)
        t = self.c.reply("elm", h, [m], "I'll check", "taking", "설계 검토", "답 전달", self.at(1),
                         contract=dict(v=1, responsibility="take", plan=plan), report_only=plan["review"] == "report")
        if plan["review"] == "report":
            self.classify(t["task"]["id"])
        return t["task"]["id"], result(m, scope=plan["scope"])

    def report(self, task, contract, **changes):
        opts = dict(me="elm", task=task, turn=1, outcome="completed", summary=SUMMARY, evidence=PROOF, report_only=True, contract=contract)
        return self.c.done(**(opts | changes))

    def test_shadow_and_atomic_delivery(self):
        t, r = self.plan()
        before = self.rows()
        for bad in ({}, r | {"v": True}, r | {"v": 2}, r | {"approved": True}, r | {"sources": [True]},
                    r | {"consent": 1}, r | {"scope": "external"}, r | {"pending": ["미완"]}, r | {"status": "failed"},
                    {k: v for k, v in r.items() if k != "pending"}, r | {"follow_up": "T-1", "follow_turn": 1}):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                self.report(t, bad)
        for args in (dict(me="lark"), dict(turn=3), dict(summary="Bearer " + "x" * 30), dict(evidence=[])):
            with self.assertRaises(Refused):
                self.report(t, r, **args)
        self.assertEqual(before, self.rows())
        with patch.object(self.s, "_close", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.report(t, r)
        self.assertEqual(before, self.rows())
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(lambda _: self.report(t, r), range(2))
        self.assertEqual(a["message"], b["message"])
        self.assertEqual(sum(bool(x.get("already_done")) for x in (a, b)), 1)
        self.assertEqual(self.s.get(t)["result"], "completed")
        with closing(self.s._connect()) as db:
            self.assertEqual(tuple(db.execute("SELECT parent,owner FROM reply_edges WHERE message=?", (a["message"],)).fetchone()), (r["sources"][0], "elm"))
        for args in (dict(summary="다른 결과"), dict(evidence=["다른 근거"])):
            with self.assertRaises(Refused):
                self.report(t, r, **args)
        self.assertTrue(self.report(t, r, report_only=False)["already_done"])  # a plain done says the same: it is told already
        self.assertEqual(self.actions(t).count("끝냄"), 1)

    def test_legacy_does_not_become_typed_or_the_reverse(self):
        old = self.take()["id"]
        self.assertEqual(self.report(old, result(1))["task"]["result"], "completed")  # not saying `late` keeps nothing open
        self.assertNotIn("업무 범위", self.actions(old))  # and makes no plan for work that had none
        t, r = self.plan(PLAN | {"review": "unknown"})
        self.classify(t, "hold")  # what holds is the user's own words, recorded
        with self.assertRaises(Refused):
            self.report(t, r)
        with self.assertRaises(Refused):
            self.report(t, None, report_only=False)
        before = self.rows()
        Chats(self.s)
        self.assertEqual(before, self.rows())
        self.assertEqual(self.report(t, r, report_only=False)["task"]["holder"], "user")
        self.assertTrue(self.report(t, r, report_only=False)["already_done"])
        with self.assertRaises(Refused):
            self.report(t, r, report_only=False, check=["바꿈"])
        self.c.act(t, 2, "return", "보완")
        self.s.ack("elm", t, 3, self.at(2))
        with self.assertRaises(Refused):
            self.report(t, r, turn=3)

    def test_scope_pending_and_unfinished(self):
        t, r = self.plan(PLAN | {"scope": "external", "review": "required"})
        failed = r | dict(status="failed", pending=["검증"], follow_up="review")
        self.report(t, failed, report_only=False, outcome="not_completed", summary="실패")
        self.assertEqual(self.c.task(t)["view"], "failed")
        with self.assertRaises(Refused):
            self.c.act(t, 2, "accept")
        self.c.withdraw_request("elm", t, "재시도", 2, "시험", self.at(2))
        self.assertNotIn("report_consent", self.c.task(t))
        for obstacle in ("question", "child", "message", "decision", "later", "answered", "aside"):
            with self.subTest(obstacle):
                h = self.c.open("elm", obstacle)["id"]
                task, r = self.plan(chat=h)
                if obstacle == "question":
                    self.c.contact("elm", "question", "색", "어떤 색?", task)
                elif obstacle == "child":
                    self.s.create_task("elm", "하위", "목적", "기준", "lark", parent=task)
                elif obstacle == "decision":
                    self.c.propose("elm", task, "색", ["가", "나"], "", "이유")
                elif obstacle == "message":
                    self.c.say_on_task(task, "잠깐")  # put on this work, and waiting
                else:
                    _, m = self.say("결과는 내가 검수할게" if obstacle == "later" else "잠깐", chat=h)
                    if obstacle != "aside":  # words that name no work keep it from nothing, waiting or answered
                        self.c.reply("elm", h, [m], "네", "answered", contract=NONE)
                    if obstacle == "later":
                        self.classify(task, "hold")
                    else:
                        self.assertEqual(self.report(task, r)["task"]["result"], "completed")
                        continue
                with self.assertRaises(Refused):
                    self.report(task, r)
                self.assertEqual(self.s.get(task)["holder"], "elm")

    def test_consent_rejection_and_result_identity(self):
        t, r = self.plan(PLAN | {"review": "required"})
        self.classify(t, "hold")  # the user's own words keep it for them; what the assistant planned would not
        self.report(t, r, report_only=False)
        self.c.withdraw_request("elm", t, "재점검", 2, "점검", self.at(2))
        self.c.ask_report("elm", t, 3, "보고만 받을까요?")
        v = self.c.task(t)["report_consent"]
        self.c.act(t, 3, "decline_report", basis=v["basis"])
        with self.assertRaises(Refused):
            self.c.ask_report("elm", t, 3, "다시?")
        with self.assertRaises(Refused):
            self.report(t, r, turn=3)
        v = self.c.task(t)["report_consent"]
        self.c.act(t, 3, "consent_report", basis=v["basis"], scope="evidence", seen=v["seen"])
        info = self.c.about(t)["work_contract"]
        approved = r | {key: info[key] for key in ("consent", "prior_event")}
        for bad in (r, approved | {"consent": 1}, approved | {"prior_event": 1}, approved | {"outside": "none"}):
            with self.assertRaises(Refused):
                self.report(t, bad, turn=3)
        for bad in (dict(summary="다름"), dict(evidence=["앞에 추가"] + PROOF)):
            with self.assertRaises(Refused):
                self.report(t, approved, turn=3, **bad)
        self.report(t, approved, turn=3, evidence=PROOF + ["추가"])
        self.assertEqual(self.s.get(t)["history"][-1]["authorization"], info["consent"])

    def test_held_is_exact_and_stale(self):
        t, r = self.plan()
        h, m = self.say("진행?")
        held = dict(v=1, responsibility="held", turn=1)
        for task, c in (("", held), (t, NONE), (t, held | {"turn": 2})):
            with self.assertRaises(Refused):
                self.c.reply("elm", h, [m], "네", "answered", task=task, contract=c)
        other = self.c.open("elm", "딴 곳")["id"]
        _, m2 = self.say("여기", chat=other)
        with self.assertRaises(Refused):
            self.c.reply("elm", other, [m2], "네", "answered", task=t, contract=held)
        self.c.reply("elm", h, [m], "I will", "answered", task=t, contract=held)
        self.now += 3601
        with self.assertRaises(Refused):
            self.c.contact("elm", "notice", "늦음", "지금", t, contract=held)

    def test_followup_must_still_be_mine_and_linked(self):
        t, r = self.plan()
        task = self.c.register("elm", r["sources"], "별도 비교", "목표", "근거", "elm", next_check=self.at(1),
                               contract=PLAN | {"review": "required"})["task"]["id"]
        follow = r | dict(follow_up=task, follow_turn=1)
        with self.assertRaises(Refused):
            self.report(t, follow)
        with self.assertRaises(Refused):
            self.report(t, follow | {"follow_turn": 2}, report_only=False)
        self.report(t, follow, report_only=False)
        self.assertEqual(self.s.get(task)["holder"], "elm")

    def test_typed_review_action_and_stale_consent(self):
        t, r = self.plan(PLAN | {"review": "required"})
        self.classify(t, "hold")  # the user's own words keep it for them; what the assistant planned would not
        self.report(t, r, report_only=False)
        self.now += 1
        self.c.say("H-1", "추가 질문", task=t)
        mid = self.c.read("H-1")["waiting"][-1]["id"]
        def explain(turn):
            return self.c.reply("elm", "H-1", [mid], "이후에 검토하겠습니다.", "answered", task=t,
                                review_action="explain", review_turn=turn, contract=NONE)
        with self.assertRaises(Refused):
            explain(1)
        explain(2)
        self.assertEqual(self.c.task(t)["holder"], "user")
        self.c.withdraw_request("elm", t, "확인", 2, "재검토", self.at(1))
        offer = self.c.task(t)["report_consent"]
        self.c.act(t, 3, "consent_report", basis=offer["basis"], scope="same", seen=offer["seen"])
        info = self.c.about(t)["work_contract"]
        self.say("추가 요구")
        with self.assertRaises(Refused):
            self.report(t, r | dict(consent=info["consent"], prior_event=info["prior_event"]), turn=3)

    def test_titles_follow_authorship(self):
        for text in ("굳", "좋네"):
            self.assertEqual(self.c.show(self.c.start("elm", text)["id"])["chat"]["title"], "새 갈래")
            h = self.c.start("elm", text, naming=1)["id"]
            self.assertNotEqual(self.c.read(h)["title"], text)
            self.c.change("elm", h, "AI", contract=dict(v=1, source="assistant"))
            self.c.change("user", h, text)
            self.c.change("elm", h, text)
            with self.assertRaises(Refused):
                self.c.change("elm", h, "덮기", contract=dict(v=1, source="assistant"))
            self.assertEqual(self.c.read(h)["title"], text)


PILOT = "첫 후보를 합성 표본에서 측정하고 기준 충족 여부만 보고해 줘. 실거래 승인 전 하지 마"
FINDING = "측정 완료. 후보 탈락, 다음 실험 보류. 승인 전 별도 연구 미실행"
METRICS = ["합성 표본 20건 중 4건, 기준 10건", "시험 기록 https://example.test/run/1"]
EXTERNAL = PLAN | dict(scope="external", objective="measurement")


def attested(m, event, objective="measurement"):
    return result(m, scope="external", attestation=dict(objective=objective, evidence_event=event))


class ObjectiveReport(ChatCase):
    def take_pilot(self, h="H-1", plan=EXTERNAL):
        _, m = self.say(PILOT, chat=h)
        t = self.c.reply("elm", h, [m], "측정하겠습니다.", "taking", "첫 후보", "측정 결과 보고", self.at(1),
                         report_only=plan["review"] == "report", contract=dict(v=1, responsibility="take", plan=plan))
        if plan["review"] == "report":
            self.classify(t["task"]["id"])
        return t["task"]["id"], m

    def observe(self, t):
        self.s.note("elm", t, "표본과 기준 비교", METRICS, FINDING)
        return self.c.about(t)["work_contract"]["evidence_event"]

    def report(self, t, r, **changes):
        return self.c.done(**(dict(me="elm", task=t, turn=1, outcome="completed", summary=FINDING, evidence=METRICS,
                                   report_only=True, contract=r) | changes))

    def test_negative_finding_is_a_completed_report_without_acceptance(self):
        for kind, outside in (("research", "excluded"), ("measurement", "awaiting_approval"), ("verification", "excluded")):
            h = self.c.open("elm", kind)["id"]
            t, m = self.take_pilot(h, EXTERNAL | dict(objective=kind, outside=outside))
            r = attested(m, self.observe(t), kind) | dict(outside=outside)
            before = self.rows()
            with patch.object(self.s, "_close", side_effect=RuntimeError), self.assertRaises(RuntimeError):
                self.report(t, r)
            self.assertEqual(before, self.rows())
            with ThreadPoolExecutor(2) as pool:
                a, b = pool.map(lambda _: self.report(t, r), range(2))
            self.assertEqual(a["message"], b["message"])
            self.assertEqual(sum(bool(x.get("already_done")) for x in (a, b)), 1)
            record = self.c.task(t)
            self.assertEqual(record["result"], "completed")
            self.assertEqual(record["asked"][0]["text"], PILOT)
            end = record["history"][-1]
            self.assertEqual((end["actor"], end["report_message"], end["contract"]["attestation"]), ("elm", a["message"], r["attestation"]))
            self.assertNotIn("authorization", end)
            self.assertNotIn("보고 동의", self.actions(t))
            chat = self.c.show(h)
            self.assertFalse(chat["results"])
            self.assertEqual([x["text"] for x in chat["messages"] if x.get("attested")], [FINDING])
            with self.assertRaises(Refused):
                self.c.act(t, 1, "accept")
            for change in (dict(summary="수정"), dict(evidence=METRICS[::-1]), dict(me="lark")):
                with self.assertRaises(Refused):
                    self.report(t, r, **change)
            self.assertTrue(self.report(t, r, report_only=False)["already_done"])
            self.c.act(t, 1, "reopen", "더 확인")
            self.assertEqual(self.report(t, r)["task"]["state"], "open")
            with self.assertRaises(Refused):
                self.report(t, r, turn=2)

    def test_provenance_and_retry_conflicts(self):
        t, m = self.take_pilot()
        plan = self.c.about(t)["work_contract"]
        with self.assertRaises(Refused):
            self.report(t, attested(m, plan["event"]))
        other, m2 = self.take_pilot(self.c.open("elm", "비교")["id"])
        foreign = self.observe(other)
        first = self.observe(t)
        event = self.observe(t)
        r = attested(m, event)
        before = self.rows()
        for bad in (attested(m, foreign), attested(m, True),
                    attested(m2, event), attested(m, event, "research"), r | dict(scope="delivery"), r | dict(outside="excluded"),
                    r | dict(pending=["검증"]), r | dict(status="incomplete"), r | dict(status="failed"),
                    r | dict(consent=event), r | dict(prior_event=first), r | dict(follow_up=other, follow_turn=1),
                    r | dict(attestation=r["attestation"] | dict(verified=True))):
            with self.subTest(bad=bad), self.assertRaises(Refused):
                self.report(t, bad)
        for change in (dict(me="lark"), dict(turn=2), dict(summary="다름"),
                       dict(evidence=[]), dict(evidence=METRICS[::-1]), dict(evidence=METRICS + ["추가"]), dict(check=["검수"])):
            with self.assertRaises(Refused):
                self.report(t, r, **change)
        self.assertEqual(before, self.rows())
        self.s.note("lark", t, FINDING, METRICS)
        self.assertNotIn("evidence_event", self.c.about(t)["work_contract"])  # not offered, and the note named before still says it
        self.s.note("elm", t, "계속", METRICS, FINDING, next_action="추가 측정")
        self.assertNotIn("evidence_event", self.c.about(t)["work_contract"])
        self.now += 3601  # a check time gone by does not keep a finished success open either
        self.assertEqual(self.report(t, r)["task"]["result"], "completed")

    def test_live_records_cannot_be_declared_away(self):
        for case in ("unanswered", "changed", "tracking", "decision", "question", "promise", "same source", "removed", "child"):
            with self.subTest(case=case):
                h = self.c.open("elm", case)["id"]
                t, m = self.take_pilot(h)
                if case == "unanswered":
                    self.c.say_on_task(t, "기준 바꿔")
                elif case == "changed":  # measured, and then the user puts new words on the work
                    r = attested(m, self.observe(t))
                    self.now += 1
                    self.c.say_on_task(t, "기준은 다섯 건으로 바꿔")
                    with self.assertRaises(Refused):
                        self.report(t, r)
                    self.c.reply("elm", h, [self.c.read(h)["waiting"][-1]["id"]], "네", "answered", contract=NONE)
                    self.assertEqual(self.report(t, r)["task"]["result"], "completed")
                    continue
                elif case == "tracking":
                    self.c.track(t, 1, True)
                elif case == "decision":
                    self.c.propose("elm", t, "기준", ["가", "나"], "", "이유")
                elif case == "question":
                    self.c.contact("elm", "question", "기준", "몇 건?", t)
                elif case == "promise":
                    self.c.contact("elm", "notice", "예고", "I'll follow up", chat=h, contract=dict(v=1, responsibility="deliver"))
                elif case == "same source":
                    self.c.register("elm", [m], "추가 비교", "목표", "표", "elm", next_check=self.at(1),
                                    contract=EXTERNAL | dict(review="required"))
                elif case == "child":
                    self.s.create_task("elm", "측정 중", "목적", "확인", "lark", parent=t)
                r = attested(m, self.observe(t))
                if case == "removed":
                    self.names.remove("elm")
                try:
                    with self.assertRaises(Refused):
                        self.report(t, r)
                    self.assertEqual(self.s.get(t)["holder"], "elm")
                finally:
                    self.names.add("elm")

    def test_review_successor_and_indirect_answers_do_not_grant_authority(self):
        old = self.take()["id"]
        self.handed_in("elm", old, 1, "completed", "이전 결과", PROOF)
        t, m = self.take_pilot()
        self.c.supersede(old, 2, t, 1)
        with self.assertRaises(Refused):
            self.report(t, attested(m, self.observe(t)))
        self.assertEqual(self.s.get(old)["history"][-1]["replacement"], t)
        for mode in ("relayed", "not_delivered", "tracking", "moved"):
            h = self.c.open("elm", mode)["id"]
            t, m = self.take_pilot(h)
            if mode == "tracking":
                self.c.track(t, 1, True, "elm")
                self.c.track(t, 1, False, "elm")
            elif mode == "moved":
                self.c.shift(t, "H-1", h, 1, 0, "elm")
                self.c.shift(t, h, "H-1", 1, self.c.about(t)["chat_move"], "elm")
            else:
                q = self.c.contact("elm", "question", mode, "진행해도 돼요?", t)["contact"]
                if mode == "relayed":
                    self.s.record_answer("lark", q, "승인했어요")
                else:
                    self.s.record_answer("elm", q, not_delivered=True)
            with self.assertRaises(Refused):
                self.report(t, attested(m, self.observe(t)))
            self.assertEqual(self.s.get(t)["state"], "open")

    def test_a_registered_request_is_answered_before_it_is_told(self):
        h, m = self.say(PILOT)
        t = self.c.register("elm", [m], "측정", "목표", "표", "elm", next_check=self.at(1),
                            report_only=True, contract=EXTERNAL)["task"]["id"]
        r = attested(m, self.observe(t))
        with self.assertRaises(Refused):  # the request itself still waits for an answer
            self.report(t, r)
        self.c.reply("elm", h, [m], "측정할게요.", "answered", task=t, contract=dict(v=1, responsibility="held", turn=1))
        self.assertEqual(self.report(t, r)["task"]["result"], "completed")

    def test_subtree_must_be_finished_before_it_is_told(self):
        t, m = self.take_pilot()
        child = self.s.create_task("elm", "분석", "분석", "기준", "lark", parent=t)["task"]["id"]
        leaf = self.s.create_task("lark", "계산", "계산", "기준", "spruce", parent=child)["task"]["id"]
        self.s.done("lark", child, 1, "completed", "분석")
        r = attested(m, self.observe(t))
        with self.assertRaises(Refused):
            self.report(t, r)
        self.s.done("spruce", leaf, 1, "completed", "계산")
        self.assertEqual(self.report(t, r)["task"]["result"], "completed")  # nothing is left open below

    def test_verified_implementation_is_told_and_goes_on_as_the_same_work(self):
        _, m = self.say("검색 버튼을 고치고 시험해 줘", chat="H-1")
        plan = EXTERNAL | dict(objective="implementation", outside="none")
        t = self.c.reply("elm", "H-1", [m], "고치겠습니다.", "taking", "버튼", "시험 통과", self.at(3), report_only=True,
                         contract=dict(v=1, responsibility="take", plan=plan))["task"]["id"]
        self.classify(t)
        proof = lambda: attested(m, self.observe(t), "implementation") | dict(outside="none")
        with patch.object(self.c, "_tells", return_value=False):  # shown for review first, as records from before have it
            self.report(t, proof(), report_only=False, contract=result(m, scope="external", outside="none"))
        self.c.withdraw_request("elm", t, "판단할 것이 없음", 2, "보고", self.at(3))
        with self.assertRaises(Refused):
            self.report(t, attested(m, 1, "implementation") | dict(outside="none"), turn=3)
        self.assertEqual(self.report(t, proof(), turn=3)["task"]["result"], "completed")
        self.now += 1
        _, more = self.say("모바일에서도 고쳐 줘", chat="H-1")
        self.c.reply("elm", "H-1", [more], "이어서 고칩니다.", "answered", task=t, review_action="revise", review_turn=3,
                     next_action="모바일", next_check=self.at(3), contract=dict(v=1, responsibility="resume"))
        with self.assertRaises(Refused):  # the very same evidence once more
            self.report(t, proof(), turn=4)
        self.classify(t)
        self.s.note("elm", t, "모바일 시험", ["모바일 시험 기록"], FINDING)
        event = self.c.about(t)["work_contract"]["evidence_event"]
        self.assertEqual(self.report(t, attested(m, event, "implementation") | dict(outside="none"), turn=4, evidence=["모바일 시험 기록"])["task"]["result"], "completed")
        self.assertEqual(self.actions(t).count("업무 범위"), 1)

    def test_a_stopped_child_is_no_obstacle_and_a_failed_one_is(self):
        t, m = self.take_pilot()
        child = self.s.create_task("elm", "분석", "분석", "기준", "lark", True, parent=t)["task"]["id"]
        self.s.done("lark", child, 1, "completed", "분석")
        self.s.done("elm", child, 2, "cancelled", "필요 없어짐")
        given_up = self.s.create_task("elm", "둘째", "분석", "기준", "elm", parent=t, next_check=self.at(1))["task"]["id"]
        self.s.done("elm", given_up, 1, "not_completed", "못 함")
        with self.assertRaises(Refused):  # not done is not the same as not wanted
            self.report(t, attested(m, self.observe(t)))
        t, m = self.take_pilot(self.c.open("elm", "둘")["id"])
        child = self.s.create_task("elm", "분석", "분석", "기준", "lark", True, parent=t)["task"]["id"]
        self.s.done("lark", child, 1, "completed", "분석")
        self.s.done("elm", child, 2, "cancelled", "필요 없어짐")
        self.assertEqual(self.report(t, attested(m, self.observe(t)))["task"]["result"], "completed")

    def test_unknown_keeps_to_what_the_user_said(self):
        for ask, told in (("표본만 비교해 줘", True), ("비교해 줘. 내가 검수할게", False)):
            h = self.c.open("elm", ask)["id"]
            _, m = self.say(ask, chat=h)
            t = self.c.reply("elm", h, [m], "네", "taking", "비교", "표", self.at(1), contract=dict(v=1, responsibility="take", plan=EXTERNAL | dict(review="unknown")))["task"]["id"]
            r = attested(m, self.observe(t))
            self.classify(t, "no_effect" if told else "hold")
            if told:
                self.assertEqual(self.report(t, r)["task"]["result"], "completed")
            else:
                with self.assertRaises(Refused):
                    self.report(t, r)

    def test_what_ended_without_an_answer_holds_it(self):
        for ref in ("task", "none"):
            h = self.c.open("elm", ref)["id"]
            t, m = self.take_pilot(h)
            q = self.c.contact("elm", "question", f"공개 {ref}", "해도 돼요?", t if ref == "task" else "", chat=h)["contact"]
            self.now += 1
            self.c.say(h, "잠깐", cards=[q])
            x = self.c.read(h, me="elm")["waiting"][-1]["id"]
            self.c.reply("elm", h, [x], "네", "answered", contract=NONE)
            with self.assertRaises(Refused):
                self.report(t, attested(m, self.observe(t)))
            self.c.withdraw_request("elm", q, "안 함", no_action=True)
            self.classify(t)
            self.assertEqual(self.report(t, attested(m, self.observe(t)))["task"]["result"], "completed")

    def test_review_history_and_old_clients(self):
        for bad in (EXTERNAL | dict(objective=None), EXTERNAL | dict(objective="execute"), PLAN | dict(objective="research")):
            with self.assertRaises(Refused):
                self.take_pilot(plan=bad)
        for mode in ("required", "unknown", "report"):
            h = self.c.open("elm", mode)["id"]
            t, m = self.take_pilot(h, EXTERNAL | dict(review=mode))
            self.s.note("elm", t, "비교", METRICS, FINDING)
            with closing(self.s._connect()) as db:
                event = db.execute("SELECT MAX(id) FROM events WHERE ref=?", (t,)).fetchone()[0]
            # what the assistant wrote as required or unknown holds nothing, and a client that sends no contract is not kept open
            out = self.report(t, None if mode == "unknown" else attested(m, event))
            self.assertEqual(out["task"]["result"], "completed")
        for mode in ("required", "unknown", "report"):  # cards that records from before already hold
            h = self.c.open("elm", f"이전 {mode}")["id"]
            t, m = self.take_pilot(h, EXTERNAL | dict(review=mode))
            r = attested(m, self.observe(t))
            with patch.object(self.c, "_tells", return_value=False):
                self.report(t, result(m, scope="external"), report_only=False)
            with self.assertRaises(Refused):
                self.report(t, r)
            if mode == "required":
                self.c.act(t, 2, "accept")
                self.assertEqual(self.s.get(t)["result"], "accepted")
            else:
                self.c.withdraw_request("elm", t, "재검토", 2, "확인", self.at(1))
                self.assertNotIn("report_consent", self.c.task(t))
                # the assistant's own taking back is no return by the user: the same checked result may be told
                self.assertEqual(self.report(t, r, turn=3)["task"]["result"], "completed")
        old = self.take("기존 작업")["id"]
        with self.assertRaises(Refused):  # a contract naming other words than this task's
            self.report(old, r)
        self.assertEqual(self.report(old, None, report_only=False)["task"]["result"], "completed")


class Warnings(ChatCase):
    def promise(self, kind="deliver", text="I'll send it.", chat=None):
        h, m = self.say("표 부탁", chat=chat)
        if kind == "archive":  # Synthetic historical receipt, predating the current tool contract.
            self.c.reply("elm", h, [m], text, "answered")
            message = self.c.show(h)["messages"][-1]["id"]
            def historical(db, now):
                db.execute("UPDATE messages SET loose=1 WHERE id=?", (message,))
                self.s._log(db, now, "elm", f"message-{message}", "메시지 계약",
                            contract={"v": 1, "responsibility": "archive", "plan": None, "turn": None},
                            chat=int(h[2:]), message=message)
            self.s._run(historical)
            return m, message
        out = self.c.reply("elm", h, [m], text, "answered", contract=dict(v=1, responsibility=kind))
        return m, out["flagged"]["message"]

    def deliver(self, h, w, about="표"):
        return self.c.contact("elm", "notice", about, "표 1 | 2", chat=h, contract=dict(v=1, responsibility="delivered", warning=w))

    def settle(self, w, event, **args):
        warning = next(i for i in self.c.warnings("elm")["warnings"] if i["message"] == w)
        return self.c.settle_warning("elm", w, warning["seen"], args.pop("how", "done"), "근거 확인",
                                     contract=dict(v=1, revision=warning["revision"], event=event), **args)

    def test_shadow_language_cannot_authorize_or_block(self):
        for text in ("I'll send it.", "내일 전달"):
            self.promise(text=text)
        self.assertEqual(self.c.warnings("elm")["total"], 2)
        h, m = self.say("문법")
        out = self.c.reply("elm", h, [m], "저녁에 알려드릴게요.", "answered", contract=NONE)
        self.assertNotIn("hint", out)
        self.assertEqual(self.c.warnings("elm")["total"], 2)

    def test_legacy_warning_cannot_borrow_typed_evidence(self):
        h, original = self.say("설명")
        self.c.reply("elm", h, [original], "저녁에 알려드릴게요.", "answered", nothing_left=True)
        ident = self.c.show(h)["messages"][-1]["id"]
        with closing(self.s._connect()) as db:
            db.execute("UPDATE messages SET loose=1 WHERE id=?", (ident,))
            db.commit()
        self.c.flag(ident)
        w = self.c.warnings("elm")["warnings"][0]["message"]
        _, m = self.say("별도 요청")
        t = self.c.register("elm", [m], "다른 일", "별도", "기준", "elm", next_check=self.at(2),
                            contract=PLAN | {"review": "required"})["task"]["id"]
        reply = self.c.reply("elm", h, [m], "I'll check.", "answered", task=t, contract=dict(v=1, responsibility="held", turn=1))
        with self.assertRaises(Refused):
            self.c.settle_warning("elm", w, m, "tracked", "다른 일", work=t)
        with self.assertRaises(Refused):
            self.c.settle_warning("elm", w, m, "done", "다른 일", said=reply["message"])
        self.assertEqual(self.c.warnings("elm")["total"], 1)

    def test_exact_child_delivery_audit_and_restoration(self):
        m, w = self.promise()
        h = self.c.open("elm", "표", message=m)["id"]
        other = self.c.open("elm", "표")["id"]
        before = self.rows()
        with self.assertRaises(Refused):
            self.deliver(other, w)
        self.assertEqual(before, self.rows())
        out = self.deliver(h, w)
        said, event = out["message"], out["event"]
        for me in ("elm", "lark"):
            with self.assertRaises(Refused):
                self.c.settle_warning(me, w, m, "not_a_promise", "해제")
        with self.assertRaises(Refused):
            self.settle(w, event + 1, said=said)
        self.c.change("elm", h, "이름을 바꾼 뒤")
        self.assertTrue(self.settle(w, event, said=said)["changed"])
        self.assertEqual(self.c.show("H-1")["messages"][-1]["settled"]["event"], event)
        proof = dict(v=1, revision=0, event=event)
        self.assertFalse(self.c.settle_warning("elm", w, m, "done", "근거 확인", said=said, contract=proof)["changed"])
        with closing(self.s._connect()) as db:
            audit = db.execute("SELECT * FROM events WHERE action='경고 근거'").fetchone()
            self.assertEqual(json.loads(audit["data"])["proof"], proof)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM events WHERE id=?", (audit["id"],))
        self.c.flag(w)
        with self.assertRaises(Refused):
            self.settle(w, event, said=said)
        self.assertTrue(self.c.warnings("elm")["warnings"][0]["user_put_it_back"])

    def test_same_chat_requires_own_exact_later_notice(self):
        _, w = self.promise()
        d = self.deliver("H-1", w)
        with self.assertRaises(Refused):
            self.settle(w, d["event"], said=w)
        _, m = self.say("다시 확인")
        self.c.reply("elm", "H-1", [m], "네", "answered", contract=NONE)
        with self.assertRaises(Refused):
            self.settle(w, d["event"], said=d["message"])
        updated = self.deliver("H-1", w, "수정표")
        self.assertTrue(self.settle(w, updated["event"], said=updated["message"])["changed"])

    def test_accepted_task_cannot_be_substituted(self):
        m, w = self.promise()
        t = self.c.register("elm", [m], "요청", "표", "전달", "elm", next_check=self.at(2),
                            contract=PLAN | {"review": "required", "warning": w})["task"]["id"]
        self.c.done("elm", t, 1, "completed", "표", PROOF, contract=result(m))
        with self.assertRaises(Refused):
            self.settle(w, self.c.about(t)["work_contract"]["event"], work=t)
        self.c.act(t, 2, "accept")
        event = self.c.about(t)["work_contract"]["closed_event"]
        self.assertTrue(self.settle(w, event, work=t)["changed"])

    def test_archive_event_and_undo(self):
        h = self.c.open("elm", "보관")["id"]
        m, w = self.promise("archive", "Archive.", h)
        with self.assertRaises(Refused):
            self.settle(w, 1, work=h)
        self.refused("사용자만", self.c.change, "elm", h, archived=True)
        def older_archive(db, now):
            db.execute("UPDATE chats SET archived_at=? WHERE id=?", (now, int(h[2:])))
            through = db.execute("SELECT COALESCE(MAX(id),0) FROM loose_log").fetchone()[0]
            self.s._log(db, now, "elm", h, "갈래 보관", through=through)
        self.s._run(older_archive)  # an event written by an older version
        event = self.c.warnings("elm")["warnings"][0]["archive_event"]
        self.c.change("user", h, archived=False)
        with self.assertRaises(Refused):
            self.settle(w, event, work=h)
        self.c.change("user", h, archived=True)
        with self.assertRaises(Refused):
            self.settle(w, event, work=h)
        event = self.c.warnings("elm")["warnings"][0]["archive_event"]
        self.assertTrue(self.settle(w, event, work=h)["changed"])
        self.c.flag(w)
        with self.assertRaises(Refused):
            self.settle(w, event, work=h)

    def test_explicit_user_completion_is_not_archive_contract_proof(self):
        h = self.c.open("elm", "합성 완료")["id"]
        _, warning = self.promise("archive", "Archive.", h)
        done = self.c.set_completion("user", h, True, 0)
        self.assertTrue(done["completed"])
        self.assertNotIn("archive_event", self.c.warnings("elm")["warnings"][0])
        with self.assertRaises(Refused):
            self.settle(warning, done["version"], work=h)

    def test_related_task_and_exact_event(self):
        m, w = self.promise()
        def task(mid, warning=None):
            t = self.c.register("elm", [mid], f"표 {mid}", "표", "완료", "elm", next_check=self.at(2),
                                contract=PLAN | {"review": "required", "warning": warning})["task"]["id"]
            return t, self.c.about(t)["work_contract"]["event"]
        other, first = task(self.say("별도")[1])
        t, event = task(m, w)
        for ref, e in ((other, first), (t, first)):
            with self.assertRaises(Refused):
                self.settle(w, e, work=ref, how="tracked")
        self.assertTrue(self.settle(w, event, work=t, how="tracked")["changed"])


class Screens(test_ui.Page):
    def test_attested_report_from_user_request(self):
        errors = []
        engines = list(test_ui.AskedAgain.engines(self))
        self.assertEqual([name for name, _ in engines], ["chrome", "webkit"])
        for name, engine in engines:
            for width in (390, 1200):
                with self.subTest(engine=name, width=width):
                    h = self.c.open("elm", f"측정 {name} {width}")["id"]
                    due = datetime.now(timezone.utc) + timedelta(hours=1)
                    page = test_ui.AskedAgain.at(self, engine, width, "#chat/" + h, errors)
                    page.locator(".composer textarea").fill(PILOT)
                    send = page.get_by_role("button", name="보내기")
                    send.tap() if width == 390 else send.click()
                    page.locator(".bubble", has_text=PILOT).wait_for()
                    m = self.c.read(h)["waiting"][-1]["id"]
                    t = self.c.reply("elm", h, [m], "측정할게요.", "taking", "후보", "측정", due,
                                     report_only=True, contract=dict(v=1, responsibility="take", plan=EXTERNAL))["task"]["id"]
                    self.classify(t)
                    self.c.s.note("elm", t, "표본 비교", METRICS, FINDING)
                    self.c.done("elm", t, 1, "completed", FINDING, METRICS, report_only=True,
                                contract=attested(m, self.c.about(t)["work_contract"]["evidence_event"]))
                    page.reload()
                    page.locator(".bubble", has_text=FINDING).wait_for()
                    page.locator(".fate", has_text="사용자가 수락한 기록은 없어요").wait_for()
                    test_ui.AskedAgain.fits(self, page)
                    proof = page.get_by_role("link", name="근거 보기")
                    proof.tap() if width == 390 else proof.click()
                    page.wait_for_url("**/#task/" + t)
                    page.get_by_text("비서가 보고한 결과예요", exact=False).first.wait_for()
                    page.locator(".evidence li", has_text=METRICS[0]).first.wait_for()
                    page.locator(".history b", has_text="검수 없이 보고하고 끝냈어요").first.wait_for()
                    self.assertEqual(page.get_by_role("button", name="수락하고 끝내기").count(), 0)
                    test_ui.AskedAgain.fits(self, page)
                    self.assertEqual(errors, [])
                    page.context.close()

    def test_real_consent_and_unfinished_cards(self):
        errors = []
        engines = list(test_ui.AskedAgain.engines(self))
        self.assertEqual([name for name, _ in engines], ["chrome", "webkit"])
        for name, engine in engines:
            for width in (390, 1200):
                with self.subTest(engine=name, width=width):
                    due = datetime.now(timezone.utc) + timedelta(hours=1)
                    page = test_ui.AskedAgain.at(self, engine, width, "#chats", errors)
                    def press(el):
                        el.tap() if width == 390 else el.click()
                    row = page.locator(".branch-row:visible", has=page.locator("strong", has_text="elm"))
                    press(row.get_by_role("button", name="새 갈래 시작"))
                    press(page.locator("dialog[open]").get_by_role("button", name="새 갈래 시작하기"))
                    page.locator(".composer textarea").fill("좋네")
                    press(page.get_by_role("button", name="보내기"))
                    page.wait_for_url("**/#chat/H-*")
                    h = page.url.rsplit("/", 1)[1]
                    self.assertEqual(self.c.read(h)["title"], "새 갈래")
                    m = self.c.read(h)["waiting"][-1]["id"]
                    t = self.c.reply("elm", h, [m], "검토", "taking", "검토", "요약", due,
                                     contract=dict(v=1, responsibility="take", plan=PLAN | {"review": "required"}))["task"]["id"]
                    r = result(m)
                    self.classify(t, "hold")  # the user wants to look at it, which is what a consent button answers to
                    self.c.done("elm", t, 1, "completed", SUMMARY, PROOF, contract=r)
                    self.c.withdraw_request("elm", t, "재점검", 2, "점검", due)
                    self.c.ask_report("elm", t, 3, "그대로 보고할까요?")
                    page.goto(self.url + "#task/" + t)
                    press(page.get_by_role("button", name="검수 없이 받을 범위 고르기"))
                    press(page.locator("dialog label", has_text="이 결과 그대로"))
                    press(page.get_by_role("button", name="이 범위로 동의하기"))
                    page.get_by_text("검수 없이 보고받기에 동의했어요").first.wait_for()
                    info = self.c.about(t)["work_contract"]
                    r.update(consent=info["consent"], prior_event=info["prior_event"])
                    self.c.done("elm", t, 3, "completed", SUMMARY, PROOF, report_only=True, contract=r)
                    page.goto(self.url + "#chat/" + h)
                    page.locator(".bubble", has_text=SUMMARY).wait_for()
                    page.locator(".composer textarea").fill("다음 검토")
                    press(page.get_by_role("button", name="보내기"))
                    page.locator(".bubble", has_text="다음 검토").wait_for()
                    m = self.c.read(h)["waiting"][-1]["id"]
                    task = self.c.reply("elm", h, [m], "확인", "taking", "추가 검토", "확인", due,
                                        contract=dict(v=1, responsibility="take", plan=PLAN | {"review": "required"}))["task"]["id"]
                    self.c.done("elm", task, 1, "not_completed", "자료 부족", contract=result(m, status="incomplete", pending=["표 다시 확인"], follow_up="review"))
                    page.goto(self.url + "#task/" + task)
                    page.get_by_text("표 다시 확인", exact=True).first.wait_for()
                    self.assertEqual(page.get_by_role("button", name="수락하고 끝내기").count(), 0)
                    test_ui.AskedAgain.fits(self, page)
                    self.assertEqual(errors, [])
                    page.context.close()
